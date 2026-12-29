"""Tests for ytcue-live CLI argument parsing, script packaging, and install-mpv."""

from pathlib import Path

from ytcue.cli.live import (
    default_mpv_scripts_dir,
    install_mpv_script,
    load_packaged_lua_script,
    parse_cli_args,
)


def test_parse_cli_args_modes():
    args, extra = parse_cli_args(["--ipc", "/tmp/mpv.sock", "--sink", "jsonl", "--no-comments"])
    assert args.ipc == "/tmp/mpv.sock"
    assert args.sink == "jsonl"
    assert args.no_comments is True
    assert extra == []

    args, extra = parse_cli_args(
        [
            "https://www.youtube.com/watch?v=abc123",
            "--sink",
            "jsonl",
            "--",
            "--no-video",
            "--volume=60",
        ]
    )
    assert args.target == "https://www.youtube.com/watch?v=abc123"
    assert args.sink == "jsonl"
    assert extra == ["--no-video", "--volume=60"]

    args, extra = parse_cli_args(["install-mpv", "--uninstall", "--dir", "/tmp/scripts"])
    assert args.target == "install-mpv"
    assert args.uninstall is True
    assert args.dir == Path("/tmp/scripts")
    assert extra == []

    args, extra = parse_cli_args(["--ipc", "/tmp/mpv.sock", "-v"])
    assert args.verbose is True
    assert args.quiet is False

    args, extra = parse_cli_args(["--ipc", "/tmp/mpv.sock", "-q"])
    assert args.quiet is True
    assert args.verbose is False


def test_default_mpv_scripts_dir():
    linux_xdg = default_mpv_scripts_dir(
        platform="linux",
        env={"XDG_CONFIG_HOME": "/custom/config"},
        home=Path("/home/alice"),
    )
    assert linux_xdg == Path("/custom/config/mpv/scripts")

    linux_default = default_mpv_scripts_dir(
        platform="linux",
        env={},
        home=Path("/home/alice"),
    )
    assert linux_default == Path("/home/alice/.config/mpv/scripts")

    win_appdata = default_mpv_scripts_dir(
        platform="win32",
        env={"APPDATA": r"C:\Users\Alice\AppData\Roaming"},
        home=Path("/ignored"),
    )
    assert win_appdata == Path(r"C:\Users\Alice\AppData\Roaming") / "mpv" / "scripts"


def test_install_and_uninstall_mpv_script(tmp_path: Path):
    script_text = load_packaged_lua_script()
    assert "ytcue-live" in script_text
    assert "file-loaded" in script_text

    scripts_dir = tmp_path / "mpv" / "scripts"
    installed = install_mpv_script(target_dir=scripts_dir)
    assert installed == scripts_dir / "ytcue.lua"
    assert installed.exists()
    assert installed.read_text(encoding="utf-8") == script_text

    removed = install_mpv_script(target_dir=scripts_dir, uninstall=True)
    assert removed == installed
    assert not installed.exists()

    # Uninstalling when absent is a safe no-op
    install_mpv_script(target_dir=scripts_dir, uninstall=True)
