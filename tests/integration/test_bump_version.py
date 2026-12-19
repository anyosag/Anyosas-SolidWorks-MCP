"""``src/utils/bump_version.py`` sets a release version everywhere the release checks."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
_SCRIPT = REPO / "src" / "utils" / "bump_version.py"


@pytest.fixture(scope="module")
def bump_version() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bump_version", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name in ("pyproject.toml", "server.json"):
        shutil.copy(REPO / name, tmp_path / name)
    return tmp_path


def _versions(repo: Path) -> tuple[str, str, str]:
    with open(repo / "pyproject.toml", "rb") as file:
        project = tomllib.load(file)["project"]["version"]
    entry = json.loads((repo / "server.json").read_text(encoding="utf-8"))
    return project, entry["version"], entry["packages"][0]["version"]


def test_the_checked_in_versions_agree() -> None:
    project, entry, package = _versions(REPO)
    assert project == entry == package


def test_the_current_version_changes_nothing(bump_version, repo) -> None:
    bump_version.bump(_versions(REPO)[0], repo)

    for name in ("pyproject.toml", "server.json"):
        assert (repo / name).read_bytes() == (REPO / name).read_bytes()


def test_a_release_sets_every_version(bump_version, repo, monkeypatch, capsys) -> None:
    monkeypatch.setattr(bump_version, "REPO", repo)

    assert bump_version.main(["1.8.0"]) == 0

    assert _versions(repo) == ("1.8.0", "1.8.0", "1.8.0")
    assert "Set version 1.8.0" in capsys.readouterr().out


def test_crlf_files_keep_their_line_endings(bump_version, repo) -> None:
    server_json = repo / "server.json"
    server_json.write_bytes(server_json.read_bytes().replace(b"\n", b"\r\n"))

    bump_version.bump("1.8.0", repo)

    assert b"\r\n" in server_json.read_bytes()
    assert b"\n" not in server_json.read_bytes().replace(b"\r\n", b"")


def test_bad_input_is_refused(bump_version, repo, monkeypatch, capsys) -> None:
    monkeypatch.setattr(bump_version, "REPO", repo)
    with pytest.raises(ValueError, match="not a release version"):
        bump_version.bump("1.8", repo)
    assert bump_version.main([]) == 2
    assert bump_version.main(["v1.8.0"]) == 2
    assert "not a release version" in capsys.readouterr().out

    (repo / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no version line"):
        bump_version.bump("1.8.0", repo)
