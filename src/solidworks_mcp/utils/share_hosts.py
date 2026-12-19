"""Whether the network host a file path lives on answers, without touching the file.

A file call on a share whose server doesn't answer waits for Windows' SMB
timeouts. In the GlauCO session (2026-12-19) references saved on an
unreachable UNC share made ``list_references`` and ``open_model`` stall about
220 s per call, and an assembly with two such parts took 870 s to open while
SolidWorks searched for them. This module asks the host itself, briefly:

* :func:`share_host` names the host a path is on: ``\\\\host\\share\\...``
  (also ``//host/...`` and ``\\\\?\\UNC\\host\\...``), or a drive letter
  mapped to a share (``WNetGetConnectionW``, Windows only); a local path, or
  a WebDAV one (``host@SSL``), has none;
* :func:`check_hosts` opens a TCP connection to each host's SMB port (445),
  every host in its own daemon thread and all within one timeout
  (``SOLIDWORKS_MCP_SHARE_TIMEOUT_SECONDS``, default 2; ``0`` turns the test
  off, every host then answering). A connection, or a refusal, is an answer;
  a timeout or a name that doesn't resolve is not. Results are kept for a
  minute, so a ``list_references`` and the ``open_model`` after it ask once.

Pure Python: no SolidWorks call, no file on the share is touched.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from collections.abc import Iterable

#: The environment variable with the seconds a host has to answer.
TIMEOUT_ENV = "SOLIDWORKS_MCP_SHARE_TIMEOUT_SECONDS"
DEFAULT_TIMEOUT = 2.0
#: SMB over TCP.
SMB_PORT = 445
#: How long an answer is trusted, in seconds.
CACHE_SECONDS = 60.0

_cache: dict[str, tuple[bool, float]] = {}
_mapped: dict[str, str | None] = {}

#: ``ERROR_CONNECTION_UNAVAIL``: a remembered mapping not connected now,
#: whose share ``WNetGetConnectionW`` still names.
_CONNECTION_UNAVAILABLE = 1201


def timeout() -> float:
    """The seconds a host has to answer; 0 when the test is off."""
    raw = os.getenv(TIMEOUT_ENV, "").strip()
    try:
        value = float(raw) if raw else DEFAULT_TIMEOUT
    except ValueError:
        return DEFAULT_TIMEOUT
    return max(0.0, value)


def _mapped_share(drive: str) -> str | None:
    """The ``\\\\host\\share`` a drive letter is mapped to, or None (cached)."""
    key = drive.upper()
    if key not in _mapped:
        _mapped[key] = _connection(key)
    return _mapped[key]


def _connection(drive: str) -> str | None:
    """``WNetGetConnectionW`` for ``drive`` ("Z:"); None off Windows or unmapped."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    size = wintypes.DWORD(1024)
    buffer = ctypes.create_unicode_buffer(size.value)
    code = ctypes.WinDLL("mpr").WNetGetConnectionW(
        ctypes.c_wchar_p(drive), buffer, ctypes.byref(size)
    )
    if code not in (0, _CONNECTION_UNAVAILABLE) or not buffer.value:
        return None
    return str(buffer.value)


def share_host(path: str | os.PathLike[str]) -> str | None:
    """The network host ``path`` is on, lower case, or None for a local path.

    Args:
        path: A file or folder path.

    Returns:
        str | None: ``host`` of ``\\\\host\\share\\...``, of ``//host/...``,
        of ``\\\\?\\UNC\\host\\...``, or of the share a drive letter is mapped
        to; None for a local or WebDAV path.
    """
    text = os.fspath(path).replace("/", "\\")
    if text[:8].upper() == "\\\\?\\UNC\\":
        text = "\\\\" + text[8:]
    elif text.startswith(("\\\\?\\", "\\\\.\\")):
        text = text[4:]
    if text.startswith("\\\\"):
        host = text[2:].split("\\", 1)[0]
        return host.lower() if host and "@" not in host else None
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        share = _mapped_share(text[:2])
        return share_host(share) if share and share.startswith("\\\\") else None
    return None


def _answers(host: str, seconds: float) -> bool:
    """Whether ``host`` answers on its SMB port within ``seconds``."""
    try:
        with socket.create_connection((host, SMB_PORT), timeout=seconds):
            return True
    except ConnectionRefusedError:
        return True  # it is there; it just doesn't share files
    except OSError:
        return False  # a timeout, no route, or a name that doesn't resolve


def check_hosts(hosts: Iterable[str], seconds: float | None = None) -> dict[str, bool]:
    """Whether each host answers, asked all at once.

    Args:
        hosts: Host names (from :func:`share_host`).
        seconds: The time they have; :func:`timeout` when None.

    Returns:
        dict[str, bool]: Each host and whether it answered. With the test
        off (0 seconds) every host answers.
    """
    wanted = list(dict.fromkeys(hosts))
    limit = timeout() if seconds is None else seconds
    if limit <= 0:
        return dict.fromkeys(wanted, True)
    now = time.monotonic()
    found = {
        host: _cache[host][0]
        for host in wanted
        if host in _cache and now - _cache[host][1] < CACHE_SECONDS
    }
    asked: dict[str, bool] = {}

    def ask(host: str) -> None:
        asked[host] = _answers(host, limit)

    # Daemon threads: a name lookup that hangs past the limit is left behind.
    threads = [
        threading.Thread(target=ask, args=(host,), daemon=True)
        for host in wanted
        if host not in found
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + limit + 0.5
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    for host in wanted:
        if host not in found:
            found[host] = asked.get(host, False)
            _cache[host] = (found[host], time.monotonic())
    return {host: found[host] for host in wanted}


def unreachable(paths: Iterable[str], seconds: float | None = None) -> dict[str, str]:
    """The paths on hosts that don't answer, each with its host.

    Args:
        paths: File or folder paths, local ones among them.
        seconds: As :func:`check_hosts`.

    Returns:
        dict[str, str]: Path -> host, for each path whose host didn't answer.
    """
    hosts = {path: share_host(path) for path in paths}
    answers = check_hosts([h for h in hosts.values() if h], seconds)
    return {path: host for path, host in hosts.items() if host and not answers[host]}


def forget() -> None:
    """Drop every remembered answer and drive mapping (tests, a new network)."""
    _cache.clear()
    _mapped.clear()
