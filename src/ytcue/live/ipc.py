"""Cross-platform async JSON IPC client for mpv."""

import asyncio
import contextlib
import ctypes
import inspect
import json
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

EventHandler = Callable[[dict[str, Any]], Awaitable[None] | None]


class MpvIpcError(Exception):
    """Raised when an mpv IPC command fails."""


class MpvDisconnectedError(MpvIpcError):
    """Raised when the mpv IPC connection closes unexpectedly."""


class MpvClientProtocol(Protocol):
    """Protocol implemented by MpvIpcClient and test fakes."""

    async def connect(self, timeout: float = 5.0, retry_interval: float = 0.1) -> None: ...

    async def close(self) -> None: ...

    async def command(self, *args: Any) -> Any: ...

    async def get_property(self, name: str) -> Any: ...

    async def set_property(self, name: str, value: Any) -> None: ...

    async def observe_property(self, observer_id: int, name: str) -> None: ...

    def on_event(self, handler: EventHandler) -> None: ...

    async def wait_closed(self) -> None: ...


class _Win32OverlappedPipe:
    """Overlapped Win32 named-pipe transport to avoid duplex read/write deadlocks."""

    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _OPEN_EXISTING = 3
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _ERROR_IO_PENDING = 997
    _ERROR_BROKEN_PIPE = 109
    _ERROR_PIPE_ENDED = 232
    _ERROR_OPERATION_ABORTED = 995
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _INFINITE = 0xFFFFFFFF

    def __init__(self, pipe_path: str) -> None:
        self._pipe_path: str = pipe_path
        self._handle: int | None = None
        self._closed: bool = False
        self._read_buf: bytes = b""
        self._read_event: int | None = None
        self._write_event: int | None = None
        if sys.platform != "win32":
            raise RuntimeError("_Win32OverlappedPipe is only supported on Windows.")

        self._kernel32: Any = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        self._configure_prototypes()

    def _configure_prototypes(self) -> None:
        k32 = self._kernel32
        k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_wchar_p,
        ]
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.ResetEvent.argtypes = [ctypes.c_void_p]
        k32.ResetEvent.restype = ctypes.c_int
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.ReadFile.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        k32.ReadFile.restype = ctypes.c_int
        k32.WriteFile.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        k32.WriteFile.restype = ctypes.c_int
        k32.GetOverlappedResult.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_int,
        ]
        k32.GetOverlappedResult.restype = ctypes.c_int
        k32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.CancelIoEx.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int

    def _make_overlapped(self, event_handle: int) -> ctypes.Structure:
        class _Overlapped(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", ctypes.c_uint32),
                ("OffsetHigh", ctypes.c_uint32),
                ("hEvent", ctypes.c_void_p),
            ]

        return _Overlapped(0, 0, 0, 0, event_handle)

    def _get_last_error(self) -> int:
        get_last_err: Callable[[], int] = getattr(ctypes, "get_last_error")
        return get_last_err()

    def connect(self) -> None:
        handle = self._kernel32.CreateFileW(
            self._pipe_path,
            self._GENERIC_READ | self._GENERIC_WRITE,
            0,
            None,
            self._OPEN_EXISTING,
            self._FILE_FLAG_OVERLAPPED,
            None,
        )
        if handle is None or handle == self._INVALID_HANDLE_VALUE:
            raise OSError(f"Could not open named pipe {self._pipe_path!r}")
        self._handle = int(handle)
        self._read_event = int(self._kernel32.CreateEventW(None, 1, 0, None))
        self._write_event = int(self._kernel32.CreateEventW(None, 1, 0, None))

    def readline(self) -> bytes:
        while b"\n" not in self._read_buf:
            chunk = self._read_some()
            if not chunk:
                data = self._read_buf
                self._read_buf = b""
                return data
            self._read_buf += chunk

        idx = self._read_buf.index(b"\n") + 1
        line = self._read_buf[:idx]
        self._read_buf = self._read_buf[idx:]
        return line

    def _read_some(self) -> bytes:
        if self._closed or self._handle is None or self._read_event is None:
            return b""

        buf = ctypes.create_string_buffer(4096)
        transferred = ctypes.c_uint32(0)
        overlapped = self._make_overlapped(self._read_event)
        self._kernel32.ResetEvent(self._read_event)

        ok = self._kernel32.ReadFile(
            self._handle,
            buf,
            len(buf),
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
        if not ok:
            err = self._get_last_error()
            if err == self._ERROR_IO_PENDING:
                self._kernel32.WaitForSingleObject(self._read_event, self._INFINITE)
                if not self._kernel32.GetOverlappedResult(
                    self._handle, ctypes.byref(overlapped), ctypes.byref(transferred), 0
                ):
                    result_err = self._get_last_error()
                    if result_err in (
                        self._ERROR_BROKEN_PIPE,
                        self._ERROR_PIPE_ENDED,
                        self._ERROR_OPERATION_ABORTED,
                    ):
                        return b""
                    raise OSError(f"Named pipe read failed with Win32 error {result_err}")
            elif err in (
                self._ERROR_BROKEN_PIPE,
                self._ERROR_PIPE_ENDED,
                self._ERROR_OPERATION_ABORTED,
            ):
                return b""
            else:
                raise OSError(f"Named pipe read failed with Win32 error {err}")

        if transferred.value == 0:
            return b""
        return buf.raw[: transferred.value]

    def write(self, data: bytes) -> None:
        if self._closed or self._handle is None or self._write_event is None:
            raise MpvDisconnectedError("mpv IPC pipe is closed.")

        transferred = ctypes.c_uint32(0)
        overlapped = self._make_overlapped(self._write_event)
        self._kernel32.ResetEvent(self._write_event)

        ok = self._kernel32.WriteFile(
            self._handle,
            data,
            len(data),
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
        if not ok:
            err = self._get_last_error()
            if err == self._ERROR_IO_PENDING:
                self._kernel32.WaitForSingleObject(self._write_event, self._INFINITE)
                if not self._kernel32.GetOverlappedResult(
                    self._handle, ctypes.byref(overlapped), ctypes.byref(transferred), 0
                ):
                    result_err = self._get_last_error()
                    raise MpvDisconnectedError(
                        f"Named pipe write failed with Win32 error {result_err}"
                    )
            else:
                raise MpvDisconnectedError(f"Named pipe write failed with Win32 error {err}")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._handle is not None:
            self._kernel32.CancelIoEx(self._handle, None)
            self._kernel32.CloseHandle(self._handle)
            self._handle = None
        if self._read_event is not None:
            self._kernel32.CloseHandle(self._read_event)
            self._read_event = None
        if self._write_event is not None:
            self._kernel32.CloseHandle(self._write_event)
            self._write_event = None


class MpvIpcClient:
    """Async newline-delimited JSON IPC client for mpv."""

    def __init__(self, ipc_path: str) -> None:
        self.ipc_path = ipc_path
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pipe: _Win32OverlappedPipe | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._dispatch_task: asyncio.Task[None] | None = None
        self._event_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._write_lock = asyncio.Lock()
        self._next_request_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._event_handlers: list[EventHandler] = []
        self._closed_event = asyncio.Event()
        self._connected = False

    def on_event(self, handler: EventHandler) -> None:
        """Registers a callback invoked for incoming mpv IPC events."""
        self._event_handlers.append(handler)

    async def connect(self, timeout: float = 5.0, retry_interval: float = 0.1) -> None:
        """Connects to the mpv IPC socket or named pipe, retrying until timeout."""
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None

        while True:
            try:
                if sys.platform == "win32":
                    pipe = _Win32OverlappedPipe(self.ipc_path)
                    await asyncio.to_thread(pipe.connect)
                    self._pipe = pipe
                else:
                    reader, writer = await asyncio.open_unix_connection(
                        self.ipc_path, limit=1024 * 1024
                    )
                    self._reader = reader
                    self._writer = writer
                self._connected = True
                self._closed_event.clear()
                self._event_queue = asyncio.Queue()
                self._read_task = asyncio.create_task(self._read_loop())
                self._dispatch_task = asyncio.create_task(self._dispatch_loop())
                return
            except OSError as exc:
                last_error = exc
                if time.monotonic() >= deadline:
                    raise MpvDisconnectedError(
                        f"Could not connect to mpv IPC at {self.ipc_path!r}: {last_error}"
                    ) from last_error
                await asyncio.sleep(retry_interval)

    async def _readline(self) -> bytes:
        if self._pipe is not None:
            return await asyncio.to_thread(self._pipe.readline)
        if self._reader is not None:
            return await self._reader.readline()
        return b""

    async def _read_loop(self) -> None:
        try:
            while True:
                raw_line = await self._readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict):
                    self._handle_message(message)
        except (OSError, ValueError, asyncio.CancelledError):
            pass
        finally:
            self._connected = False
            self._fail_pending(MpvDisconnectedError("mpv IPC connection closed."))
            self._event_queue.put_nowait(None)
            self._closed_event.set()

    async def _dispatch_loop(self) -> None:
        while True:
            message = await self._event_queue.get()
            if message is None:
                break
            for handler in list(self._event_handlers):
                try:
                    result = handler(message)
                    if inspect.isawaitable(result):
                        await result
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue

    def _handle_message(self, message: dict[str, Any]) -> None:
        if "request_id" in message:
            request_id = message["request_id"]
            future = self._pending.pop(request_id, None)
            if future is not None and not future.done():
                error = message.get("error")
                if error == "success":
                    future.set_result(message.get("data"))
                else:
                    future.set_exception(MpvIpcError(f"mpv IPC error: {error}"))
            return

        if "event" in message:
            self._event_queue.put_nowait(message)

    def _fail_pending(self, exc: Exception) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    async def command(self, *args: Any) -> Any:
        """Sends an IPC command to mpv and awaits its response payload."""
        if not self._connected:
            raise MpvDisconnectedError("mpv IPC client is not connected.")

        loop = asyncio.get_running_loop()
        request_id = self._next_request_id
        self._next_request_id += 1

        future: asyncio.Future[Any] = loop.create_future()
        self._pending[request_id] = future

        payload = (json.dumps({"command": list(args), "request_id": request_id}) + "\n").encode(
            "utf-8"
        )
        try:
            async with self._write_lock:
                if self._pipe is not None:
                    await asyncio.to_thread(self._pipe.write, payload)
                elif self._writer is not None:
                    self._writer.write(payload)
                    await self._writer.drain()
                else:
                    raise MpvDisconnectedError("mpv IPC client is not connected.")
        except Exception as exc:
            self._pending.pop(request_id, None)
            if isinstance(exc, MpvIpcError):
                raise
            raise MpvDisconnectedError(f"Failed to send mpv IPC command: {exc}") from exc

        return await future

    async def get_property(self, name: str) -> Any:
        return await self.command("get_property", name)

    async def set_property(self, name: str, value: Any) -> None:
        await self.command("set_property", name, value)

    async def observe_property(self, observer_id: int, name: str) -> None:
        await self.command("observe_property", observer_id, name)

    async def wait_closed(self) -> None:
        """Blocks until the IPC connection closes."""
        await self._closed_event.wait()

    async def close(self) -> None:
        """Closes the IPC transport and cancels the background reader."""
        self._connected = False
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = None
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(OSError):
                await self._writer.wait_closed()
            self._writer = None
        current = asyncio.current_task()
        if self._read_task is not None:
            if self._read_task is not current:
                self._read_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._read_task
            self._read_task = None
        if self._dispatch_task is not None:
            if self._dispatch_task is not current:
                self._dispatch_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._dispatch_task
            self._dispatch_task = None
        self._reader = None
        self._fail_pending(MpvDisconnectedError("mpv IPC client closed."))
        self._closed_event.set()
