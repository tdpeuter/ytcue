"""Tests for release version, artifact, and workflow checks."""

import configparser
import sys
import tarfile
import zipfile
from io import StringIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.verify_release import (
    LUA_SCRIPT,
    SCRIPTS,
    check_artifacts,
    read_package_version,
    validate_tag_matches_version,
)


def _create_artifacts(
    dist: Path,
    *,
    include_sdist: bool = True,
    include_lua: bool = True,
    missing_script: str | None = None,
) -> None:
    dist.mkdir()
    wheel = dist / "ytcue-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        if include_lua:
            archive.writestr(LUA_SCRIPT, "-- hook")
        parser = configparser.ConfigParser()
        parser["console_scripts"] = {
            script: "ytcue.cli:main" for script in SCRIPTS if script != missing_script
        }
        output = StringIO()
        parser.write(output)
        archive.writestr("ytcue-0.1.0.dist-info/entry_points.txt", output.getvalue())

    if include_sdist:
        with tarfile.open(dist / "ytcue-0.1.0.tar.gz", "w:gz"):
            pass


def test_read_package_version(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "ytcue"\nversion = "1.2.3"\n', encoding="utf-8")
    assert read_package_version(pyproject) == "1.2.3"


def test_validate_tag_matches_version():
    validate_tag_matches_version("v0.1.0", "0.1.0")
    with pytest.raises(ValueError, match="does not match"):
        validate_tag_matches_version("v0.1.1", "0.1.0")


def test_check_artifacts_valid(tmp_path: Path):
    dist = tmp_path / "dist"
    _create_artifacts(dist)
    check_artifacts(dist, "v0.1.0")


def test_check_artifacts_fails_when_sdist_missing(tmp_path: Path):
    dist = tmp_path / "dist"
    _create_artifacts(dist, include_sdist=False)
    with pytest.raises(FileNotFoundError, match="ytcue-0.1.0.tar.gz"):
        check_artifacts(dist, "v0.1.0")


def test_check_artifacts_fails_when_lua_missing(tmp_path: Path):
    dist = tmp_path / "dist"
    _create_artifacts(dist, include_lua=False)
    with pytest.raises(ValueError, match="ytcue.lua"):
        check_artifacts(dist, "v0.1.0")


def test_check_artifacts_fails_when_script_entry_point_missing(tmp_path: Path):
    dist = tmp_path / "dist"
    _create_artifacts(dist, missing_script="ytcue-live")
    with pytest.raises(ValueError, match="ytcue-live"):
        check_artifacts(dist, "v0.1.0")


def test_release_workflow_publishes_and_verifies_release():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    lower = workflow.lower()
    assert 'tags: ["v*"]' in workflow
    assert "gh release create" in workflow
    assert "--generate-notes" in workflow
    assert "ubuntu-latest" in workflow and "windows-latest" in workflow
    assert "verify-install" in workflow
    assert "pypi" not in lower
    assert "pyinstaller" not in lower
