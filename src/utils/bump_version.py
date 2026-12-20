"""Set the release version for a release: ``python src/utils/bump_version.py 1.8.0``.

Between releases nothing needs bumping. The server reports the release version
plus the commit it runs (``1.7.0+737.gb4d6d1f``; see
``src/solidworks_mcp/build_info.py``), and that changes with every merge.

For a release, the version is in ``pyproject.toml`` (``version.py`` reads it
from there) and twice in ``server.json``, the MCP Registry entry. The release
workflow refuses a tag that differs from any of them; this script sets all
three. Add the CHANGELOG heading and push the tag ``v<version>`` yourself.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DISTRIBUTION = "solidworks-mcp-python"

_RELEASE = re.compile(r"\d+\.\d+\.\d+")
_PYPROJECT_VERSION = re.compile(rb'^version = "[^"\r\n]*"', re.MULTILINE)


def bump(version: str, repo: Path = REPO) -> None:
    """Set ``version`` in ``pyproject.toml`` and ``server.json``.

    Args:
        version: A release version, e.g. ``1.8.0``.
        repo: The checkout to change.

    Raises:
        ValueError: For a version that isn't ``major.minor.patch``, or a
            ``pyproject.toml`` without a version line.
    """
    if not _RELEASE.fullmatch(version):
        raise ValueError(f"{version!r} is not a release version like 1.8.0")
    pyproject = repo / "pyproject.toml"
    text, found = _PYPROJECT_VERSION.subn(
        f'version = "{version}"'.encode(), pyproject.read_bytes(), count=1
    )
    if not found:
        raise ValueError("pyproject.toml has no version line")
    pyproject.write_bytes(text)

    server_json = repo / "server.json"
    raw = server_json.read_bytes()
    entry = json.loads(raw)
    entry["version"] = version
    for package in entry.get("packages", []):
        if package.get("identifier") == DISTRIBUTION:
            package["version"] = version
    newline = "\r\n" if b"\r\n" in raw else "\n"
    dumped = json.dumps(entry, indent=2, ensure_ascii=False) + "\n"
    server_json.write_bytes(dumped.replace("\n", newline).encode("utf-8"))


def main(argv: list[str]) -> int:
    """Run the script; returns the exit code."""
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[0])
        return 2
    try:
        bump(argv[0], REPO)
    except ValueError as exc:
        print(f"error: {exc}")
        return 2
    print(f"Set version {argv[0]} in pyproject.toml and server.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
