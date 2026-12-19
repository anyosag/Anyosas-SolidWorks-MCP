"""Version information for SolidWorks MCP Server.

``__version__`` is the release version, kept in one place: ``pyproject.toml``.
A source checkout (this package at ``<checkout>/src/solidworks_mcp``) reads
that file itself, because an editable install's metadata keeps the version it
was installed with until it is reinstalled. An installed copy reads its
distribution metadata.

The commit the server runs from is added by :mod:`solidworks_mcp.build_info`,
which gives the full version the server reports (``1.7.0+737.gb4d6d1f``).
"""

from __future__ import annotations

import tomllib
from importlib import metadata
from pathlib import Path

#: The distribution name on PyPI and in ``pyproject.toml``.
DISTRIBUTION = "solidworks-mcp-python"

#: The checkout this package sits in when run from source.
CHECKOUT = Path(__file__).resolve().parents[2]

__author__ = "Andrew Bartels"
__email__ = "andrewbartels1@gmail.com"
__description__ = "SolidWorks MCP Server with FastMCP and PydanticAI"
__original_author__ = "Vinnie Esposito"
__license__ = "MIT"


def package_version(checkout: Path = CHECKOUT) -> str:
    """The release version: the checkout's ``pyproject.toml``, else the installed metadata.

    Args:
        checkout: The folder that holds ``pyproject.toml`` in a source checkout.

    Returns:
        str: The version, e.g. ``"1.7.0"``; ``"0.0.0"`` for a copy of the
        files that is neither a checkout nor installed.
    """
    try:
        with open(checkout / "pyproject.toml", "rb") as file:
            project = tomllib.load(file).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        project = {}
    if project.get("name") == DISTRIBUTION and project.get("version"):
        return str(project["version"])
    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return "0.0.0"


__version__ = package_version()
