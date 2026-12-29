"""CLI entry point for ytcue-live: attach to mpv, launch mpv, or install the Lua hook."""

import argparse
import asyncio
import contextlib
import importlib.resources
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ytcue.core.diagnostics import Diagnostic, Severity, emit_diagnostic
from ytcue.live.ipc import MpvIpcClient
from ytcue.live.reporters import create_reporter
from ytcue.live.session import LiveSession

_LUA_SCRIPT_NAME = "ytcue.lua"


def default_mpv_scripts_dir(
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Returns the platform default mpv scripts directory."""
    target_platform = platform if platform is not None else sys.platform
    target_env = env if env is not None else dict(os.environ)
    target_home = home if home is not None else Path.home()

    if target_platform == "win32":
        appdata = target_env.get("APPDATA")
        if appdata:
            return Path(appdata) / "mpv" / "scripts"
        return target_home / "AppData" / "Roaming" / "mpv" / "scripts"

    xdg_config = target_env.get("XDG_CONFIG_HOME")
    if xdg_config:
        return Path(xdg_config) / "mpv" / "scripts"
    return target_home / ".config" / "mpv" / "scripts"


def load_packaged_lua_script() -> str:
    """Reads the packaged ytcue.lua script content via importlib.resources."""
    resource = importlib.resources.files("ytcue.live.scripts").joinpath(_LUA_SCRIPT_NAME)
    return resource.read_text(encoding="utf-8")


def install_mpv_script(target_dir: Path | None = None, *, uninstall: bool = False) -> Path:
    """Installs or removes ytcue.lua in the mpv scripts directory."""
    scripts_dir = target_dir if target_dir is not None else default_mpv_scripts_dir()
    dest = scripts_dir / _LUA_SCRIPT_NAME

    if uninstall:
        if dest.exists():
            dest.unlink()
        return dest

    scripts_dir.mkdir(parents=True, exist_ok=True)
    dest.write_text(load_packaged_lua_script(), encoding="utf-8")
    return dest


def _make_ipc_path() -> tuple[str, Path | None]:
    """Generates a unique IPC socket/pipe path and optional Unix socket file to clean up."""
    pid = os.getpid()
    if sys.platform == "win32":
        return rf"\\.\pipe\ytcue-live-{pid}", None
    sock_path = Path(tempfile.gettempdir()) / f"ytcue-live-{pid}.sock"
    return str(sock_path), sock_path


def _split_mpv_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """Splits CLI argv around '--' into ytcue-live args and extra mpv args."""
    if "--" in argv:
        idx = argv.index("--")
        return argv[:idx], argv[idx + 1 :]
    return argv, []


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytcue-live",
        description=(
            "Report live track metadata from YouTube mixes playing in mpv to MPRIS, SMTC, or JSONL."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="YouTube URL to launch in mpv, or 'install-mpv' to install the mpv Lua script.",
    )
    parser.add_argument(
        "--ipc",
        type=str,
        help="Attach to an existing mpv instance via its JSON IPC socket or named pipe.",
    )
    parser.add_argument(
        "--sink",
        choices=["auto", "mpris", "smtc", "jsonl"],
        default="auto",
        help="Output reporter backend. Default: 'auto'.",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["auto", "artist-title", "title-artist"],
        default="auto",
        help="Heuristic format for track splitting. Default: 'auto'.",
    )
    parser.add_argument(
        "--extract-feat",
        action="store_true",
        help="Extract (feat.) artists into the artist field.",
    )
    parser.add_argument(
        "--no-comments",
        action="store_true",
        help="Disable background comment fallback when chapters/description have no tracklist.",
    )
    parser.add_argument(
        "--max-comments",
        type=int,
        default=100,
        help="Maximum top-sorted comments to scan during fallback. Default: 100.",
    )
    parser.add_argument(
        "--no-osd",
        action="store_true",
        help="Disable mpv OSD status messages when a mix is detected.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show informational resolution diagnostics on stderr "
        "(warnings and errors are always shown).",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress diagnostic messages on stderr.",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="(install-mpv) Remove ytcue.lua from the mpv scripts directory.",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        help="(install-mpv) Override the target mpv scripts directory.",
    )
    return parser


def parse_cli_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    """Parses ytcue-live arguments and returns (args, extra_mpv_args)."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    ytcue_argv, mpv_args = _split_mpv_args(raw_argv)
    parser = _build_parser()
    args = parser.parse_args(ytcue_argv)
    return args, mpv_args


async def _run_session_on_ipc(
    ipc_path: str,
    args: argparse.Namespace,
    *,
    connect_timeout: float = 10.0,
) -> int:
    ipc = MpvIpcClient(ipc_path)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            with contextlib.suppress(NotImplementedError, ValueError):
                loop.add_signal_handler(sig, stop_event.set)

    # Defer reporter creation until session callbacks are wired
    session_ref: list[LiveSession] = []

    async def _call_cb(name: str, *cb_args: Any) -> None:
        if session_ref:
            callbacks = session_ref[0].build_control_callbacks()
            fn = getattr(callbacks, name)
            await fn(*cb_args)

    from ytcue.live.reporters.base import ControlCallbacks

    callbacks = ControlCallbacks(
        play=lambda: _call_cb("play"),
        pause=lambda: _call_cb("pause"),
        play_pause=lambda: _call_cb("play_pause"),
        next_track=lambda: _call_cb("next_track"),
        previous_track=lambda: _call_cb("previous_track"),
        seek_relative=lambda delta: _call_cb("seek_relative", delta),
        set_position=lambda pos: _call_cb("set_position", pos),
    )

    def _on_diagnostic(diag: Diagnostic) -> None:
        if getattr(args, "quiet", False):
            return
        if diag.severity == Severity.INFO and not getattr(args, "verbose", False):
            return
        emit_diagnostic(diag, stream=sys.stderr)

    reporter = create_reporter(args.sink, callbacks)
    session = LiveSession(
        ipc,
        reporter,
        format_guess=args.format,
        extract_feat=args.extract_feat,
        allow_comments=not args.no_comments,
        max_comments=args.max_comments,
        show_osd=not args.no_osd,
        on_diagnostic=_on_diagnostic,
    )
    session_ref.append(session)

    try:
        await ipc.connect(timeout=connect_timeout)
        await reporter.start()
        await session.start()

        wait_closed = asyncio.create_task(ipc.wait_closed())
        wait_stop = asyncio.create_task(stop_event.wait())
        _done, pending = await asyncio.wait(
            {wait_closed, wait_stop},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return 0
    finally:
        await session.close()
        await reporter.close()
        await ipc.close()


async def _launch_mpv_and_attach(
    url: str,
    args: argparse.Namespace,
    mpv_args: list[str],
) -> int:
    ipc_path, sock_file = _make_ipc_path()
    cmd = ["mpv", f"--input-ipc-server={ipc_path}", *mpv_args, url]
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(cmd)
        exit_code = await _run_session_on_ipc(ipc_path, args, connect_timeout=10.0)
        return exit_code
    except FileNotFoundError:
        print("Error: 'mpv' executable was not found in PATH.", file=sys.stderr)
        return 1
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        if sock_file is not None and sock_file.exists():
            with contextlib.suppress(OSError):
                sock_file.unlink()


def main(argv: list[str] | None = None) -> None:
    """Entry point for the ytcue-live CLI."""
    args, mpv_args = parse_cli_args(argv)

    if args.target == "install-mpv":
        path = install_mpv_script(target_dir=args.dir, uninstall=args.uninstall)
        if args.uninstall:
            print(f"Removed {path}")
        else:
            print(f"Installed {path}")
        return

    if args.ipc and args.target:
        print("Error: specify either --ipc or a YouTube URL, not both.", file=sys.stderr)
        sys.exit(2)

    if not args.ipc and not args.target:
        _build_parser().print_help(sys.stderr)
        sys.exit(2)

    try:
        if args.ipc:
            exit_code = asyncio.run(_run_session_on_ipc(args.ipc, args))
        else:
            exit_code = asyncio.run(_launch_mpv_and_attach(args.target, args, mpv_args))
    except KeyboardInterrupt:
        exit_code = 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        exit_code = 1

    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
