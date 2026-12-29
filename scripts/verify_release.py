"""Verify release tags, distribution artifacts, and installed packages."""

from __future__ import annotations

import argparse
import configparser
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SCRIPTS = (
    "ytcue",
    "ytcue-live",
    "ytcue-batch",
    "ytcue-auto",
    "ytcue-parse",
    "ytdesc",
    "ytcomments",
    "ytaudio-query",
)
LUA_SCRIPT = "ytcue/live/scripts/ytcue.lua"


def read_package_version(pyproject: Path) -> str:
    """Read project.version with tomllib, or a small Python 3.10 fallback."""
    try:
        import tomllib
    except ImportError:
        content = pyproject.read_text(encoding="utf-8")
        project_section = re.search(r"(?ms)^\[project\]\s*\n(.*?)(?=^\[|\Z)", content)
        if project_section is None:
            raise ValueError(f"{pyproject} has no [project] section")
        version_match = re.search(
            r"""(?m)^\s*version\s*=\s*(['"])([^'"]+)\1\s*(?:#.*)?$""",
            project_section.group(1),
        )
        if version_match is None:
            raise ValueError(f"{pyproject} has no static project.version")
        return version_match.group(2)

    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    try:
        version = data["project"]["version"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"{pyproject} has no project.version") from exc
    if not isinstance(version, str):
        raise ValueError(f"{pyproject} project.version must be a string")
    return version


def validate_tag_matches_version(tag: str, version: str) -> None:
    """Require the release tag to exactly match the version prefixed with v."""
    expected = f"v{version}"
    if tag != expected:
        raise ValueError(f"release tag {tag!r} does not match project version {expected!r}")


def check_artifacts(dist: Path, tag: str) -> None:
    """Verify expected wheel and sdist artifacts and their wheel contents."""
    if not tag.startswith("v") or not tag[1:]:
        raise ValueError(f"release tag must start with 'v': {tag!r}")
    version = tag[1:]
    wheel = dist / f"ytcue-{version}-py3-none-any.whl"
    sdist = dist / f"ytcue-{version}.tar.gz"
    missing = [str(path) for path in (wheel, sdist) if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing release artifact(s): {', '.join(missing)}")

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        if LUA_SCRIPT not in names:
            raise ValueError(f"{wheel} does not contain {LUA_SCRIPT}")
        entry_point_files = [name for name in names if name.endswith(".dist-info/entry_points.txt")]
        if len(entry_point_files) != 1:
            raise ValueError(f"{wheel} must contain one entry_points.txt file")
        parser = configparser.ConfigParser()
        parser.read_string(archive.read(entry_point_files[0]).decode("utf-8"))
        actual = set(parser["console_scripts"]) if parser.has_section("console_scripts") else set()
        missing_scripts = sorted(set(SCRIPTS) - actual)
        if missing_scripts:
            raise ValueError(f"{wheel} is missing console script(s): {', '.join(missing_scripts)}")


def run(command: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
    """Run a command and report its failure without hiding diagnostics."""
    subprocess.run(command, cwd=cwd, env=env, check=True)


def verify_install(dist: Path) -> None:
    """Install the release wheel into a clean venv and exercise its commands."""
    wheels = sorted(dist.glob("ytcue-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise ValueError(
            f"expected exactly one ytcue universal wheel in {dist}, found {len(wheels)}"
        )
    uv = shutil.which("uv")
    if uv is None:
        raise FileNotFoundError("uv was not found on PATH")

    with tempfile.TemporaryDirectory(prefix="ytcue-release-verify-") as temp_dir:
        root = Path(temp_dir)
        venv = root / ".venv"
        empty_workdir = root / "empty"
        mpv_dir = root / "mpv-scripts"
        empty_workdir.mkdir()
        mpv_dir.mkdir()
        run([uv, "venv", "--python", sys.executable, str(venv)], cwd=empty_workdir)
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        wheel_uri = wheels[0].resolve().as_uri()
        run(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(python),
                f"ytcue[live] @ {wheel_uri}",
            ],
            cwd=empty_workdir,
        )

        validation = "\n".join(
            (
                "from pathlib import Path",
                "import sys",
                "import ytcue",
                "from ytcue.cli.live import load_packaged_lua_script",
                "assert Path(ytcue.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())",
                "script = load_packaged_lua_script()",
                "assert 'ytcue-live' in script and 'file-loaded' in script",
                "if sys.platform == 'linux':",
                "    from ytcue.live.reporters.mpris import MprisReporter",
                "elif sys.platform == 'win32':",
                "    from ytcue.live.reporters.smtc import _load_winrt_backend",
                "    _load_winrt_backend()",
            )
        )
        run([str(python), "-c", validation, str(venv)], cwd=empty_workdir)

        scripts_dir = venv / ("Scripts" if os.name == "nt" else "bin")
        for script in SCRIPTS:
            executable = scripts_dir / f"{script}.exe" if os.name == "nt" else scripts_dir / script
            if not executable.is_file():
                raise FileNotFoundError(f"installed console script not found: {executable}")
            run([str(executable), "--help"], cwd=empty_workdir)

        live_command = scripts_dir / ("ytcue-live.exe" if os.name == "nt" else "ytcue-live")
        run(
            [str(live_command), "install-mpv", "--dir", str(mpv_dir)],
            cwd=empty_workdir,
        )
        installed_script = mpv_dir / "ytcue.lua"
        if not installed_script.is_file():
            raise FileNotFoundError(f"ytcue-live did not write {installed_script}")
        content = installed_script.read_text(encoding="utf-8")
        if "ytcue-live" not in content:
            raise ValueError(f"{installed_script} does not contain the ytcue-live hook")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    version_parser = commands.add_parser("check-version")
    version_parser.add_argument("--tag", required=True)
    version_parser.add_argument("--pyproject", type=Path, default=Path("pyproject.toml"))

    artifacts_parser = commands.add_parser("check-artifacts")
    artifacts_parser.add_argument("--dist", type=Path, required=True)
    artifacts_parser.add_argument("--tag", required=True)

    install_parser = commands.add_parser("verify-install")
    install_parser.add_argument("--dist", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "check-version":
        validate_tag_matches_version(args.tag, read_package_version(args.pyproject))
    elif args.command == "check-artifacts":
        check_artifacts(args.dist, args.tag)
    else:
        verify_install(args.dist)


if __name__ == "__main__":
    main()
