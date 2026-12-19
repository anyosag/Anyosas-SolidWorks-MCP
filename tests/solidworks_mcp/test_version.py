"""Tests for the release version (solidworks_mcp.version)."""

from __future__ import annotations

import tomllib
from importlib import metadata

from solidworks_mcp import version as version_module
from solidworks_mcp.version import CHECKOUT, DISTRIBUTION, __version__, package_version


def _pyproject(folder, name: str = DISTRIBUTION, version: str = "9.8.7") -> None:
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8"
    )


def test_the_version_is_pyprojects():
    with open(CHECKOUT / "pyproject.toml", "rb") as file:
        assert __version__ == tomllib.load(file)["project"]["version"]


def test_a_checkout_reads_its_own_pyproject(tmp_path):
    _pyproject(tmp_path)
    assert package_version(tmp_path) == "9.8.7"


def test_another_projects_pyproject_is_ignored(tmp_path, monkeypatch):
    _pyproject(tmp_path, name="something-else")
    monkeypatch.setattr(version_module.metadata, "version", lambda name: "1.2.3")
    assert package_version(tmp_path) == "1.2.3"


def test_an_unreadable_pyproject_falls_back_to_the_metadata(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    monkeypatch.setattr(version_module.metadata, "version", lambda name: "1.2.3")
    assert package_version(tmp_path) == "1.2.3"


def test_no_checkout_and_not_installed(tmp_path, monkeypatch):
    def not_installed(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(version_module.metadata, "version", not_installed)
    assert package_version(tmp_path) == "0.0.0"
