"""Tests for the async mpv JSON IPC client over a Unix domain socket."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from ytcue.live.ipc import MpvDisconnectedError, MpvIpcClient, MpvIpcError


def test_mpv_ipc_roundtrip_and_events(tmp_path: Path):
    async def run() -> None:
        sock_path = str(tmp_path / "mpv.sock")
        received_commands: list[list[Any]] = []
        server_writer_ref: list[asyncio.StreamWriter] = []

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            server_writer_ref.append(writer)
            try:
                while True:
                    raw = await reader.readline()
                    if not raw:
                        break
                    req = json.loads(raw.decode("utf-8"))
                    cmd = req["command"]
                    rid = req["request_id"]
                    received_commands.append(cmd)

                    if cmd == ["get_property", "path"]:
                        # Emit an interleaved event before replying to verify multiplexing
                        event = {"event": "property-change", "name": "pause", "data": False}
                        writer.write((json.dumps(event) + "\n").encode("utf-8"))
                        resp = {
                            "request_id": rid,
                            "error": "success",
                            "data": "https://www.youtube.com/watch?v=abc123",
                        }
                    elif cmd == ["get_property", "missing"]:
                        resp = {"request_id": rid, "error": "property unavailable"}
                    else:
                        resp = {"request_id": rid, "error": "success", "data": None}
                    writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_unix_server(handle_client, path=sock_path)
        events: list[dict[str, Any]] = []
        client = MpvIpcClient(sock_path)
        client.on_event(lambda evt: events.append(evt))

        async with server:
            await client.connect(timeout=2.0)
            await client.observe_property(1, "pause")
            path = await client.get_property("path")
            assert path == "https://www.youtube.com/watch?v=abc123"
            await client.set_property("pause", True)

            with pytest.raises(MpvIpcError):
                await client.get_property("missing")

            # Wait briefly for interleaved event delivery
            for _ in range(10):
                if events:
                    break
                await asyncio.sleep(0.01)
            assert events == [{"event": "property-change", "name": "pause", "data": False}]
            assert received_commands == [
                ["observe_property", 1, "pause"],
                ["get_property", "path"],
                ["set_property", "pause", True],
                ["get_property", "missing"],
            ]

            await client.close()

    asyncio.run(run())


def test_mpv_ipc_disconnect_and_timeout(tmp_path: Path):
    async def run() -> None:
        missing_sock = str(tmp_path / "does-not-exist.sock")
        client = MpvIpcClient(missing_sock)
        with pytest.raises(MpvDisconnectedError):
            await client.connect(timeout=0.15, retry_interval=0.05)

        sock_path = str(tmp_path / "close.sock")

        async def close_immediately(
            _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_unix_server(close_immediately, path=sock_path)
        async with server:
            client2 = MpvIpcClient(sock_path)
            await client2.connect(timeout=2.0)
            await asyncio.wait_for(client2.wait_closed(), timeout=2.0)
            await client2.close()

    asyncio.run(run())
