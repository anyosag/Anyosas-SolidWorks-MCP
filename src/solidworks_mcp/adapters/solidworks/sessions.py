"""Which document each MCP server on this machine is working on.

Two MCP clients driving one SolidWorks take turns: each one that activates
its document makes the other's next call fail with ``active_document_changed``
(runbook #16). When both work on the *same* document neither sees that, and
their edits interleave in it. So each server writes the document it works on,
and the SolidWorks process it drives, to its own file
(``%LOCALAPPDATA%\\solidworks_mcp\\sessions\\<pid>.json``, or
``SOLIDWORKS_MCP_SESSION_DIR``). When a server starts on a document, it reads
the other files: another live server on the same SolidWorks and the same
document gets a warning in the reply. Files of servers that have exited are
deleted by whoever reads them next.

The same files say which SolidWorks each server is bound to, written as soon
as it connects: a server with ``SOLIDWORKS_MCP_SOLIDWORKS_PID=auto`` takes a
SolidWorks none of the others has (``instances.py``). It picks one under a
lock file, ``choosing.lock``, so two servers starting together don't take
the same one. A server the hot-reload relay starts carries the relay's
process id (``SOLIDWORKS_MCP_RELAY_PID``): the servers of one relay are one
session, so they don't count as each other's "others".
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from loguru import logger

#: OpenProcess access, GetExitCodeProcess' "still running", and OpenProcess'
#: error for a process that exists but may not be opened.
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5

#: Set by the hot-reload relay in the environment of each server it starts.
RELAY_ENV = "SOLIDWORKS_MCP_RELAY_PID"
#: The lock a server holds while it picks a SolidWorks.
CHOOSING_LOCK = "choosing.lock"

DocumentKey = tuple[str, str]


def relay_pid(env: Mapping[str, str] | None = None) -> int:
    """The hot-reload relay this server runs under (0: none)."""
    value = (os.environ if env is None else env).get(RELAY_ENV, "").strip()
    return int(value) if value.isascii() and value.isdigit() else 0


def session_directory(env: dict[str, str] | None = None) -> Path:
    """Where the session files live (``SOLIDWORKS_MCP_SESSION_DIR`` overrides)."""
    env = dict(os.environ) if env is None else env
    explicit = env.get("SOLIDWORKS_MCP_SESSION_DIR", "").strip()
    if explicit:
        return Path(explicit)
    base = env.get("LOCALAPPDATA", "").strip() or str(Path.home())
    return Path(base) / "solidworks_mcp" / "sessions"


def process_alive(pid: int, kernel32: Any = None, platform: str | None = None) -> bool:
    """Whether process ``pid`` is running (Windows: ``OpenProcess``; never signals it).

    ``os.kill(pid, 0)`` would terminate the process on Windows, so it is
    only used elsewhere.
    """
    if pid <= 0:
        return False
    if (platform or sys.platform) != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    dll = kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
    handle = dll.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_ulong(0)
        if not dll.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _STILL_ACTIVE
    finally:
        dll.CloseHandle(handle)


def process_started(
    pid: int, kernel32: Any = None, platform: str | None = None
) -> int | None:
    """When process ``pid`` started (``GetProcessTimes``, 100 ns ticks), or None.

    With the process id it tells one SolidWorks from a later one that got
    the same id. None off Windows, for a process that can't be opened, or
    when the times don't read.
    """
    if pid <= 0 or (platform or sys.platform) != "win32":
        return None
    dll = kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
    handle = dll.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = (ctypes.c_ulonglong(0) for _ in range(4))
        if not dll.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        return int(created.value) or None
    finally:
        dll.CloseHandle(handle)


def _delete(file: Path) -> None:
    """Delete ``file``; one another process holds open is left for later."""
    with contextlib.suppress(OSError):
        file.unlink(missing_ok=True)


def same_document(a: dict[str, Any], key: DocumentKey) -> bool:
    """Whether a session entry names the document ``key`` (path, else title)."""
    path, title = key
    other_path = str(a.get("path") or "")
    if path and other_path:
        return os.path.normcase(other_path) == os.path.normcase(path)
    return bool(title) and str(a.get("title") or "") == title


class SessionRegister:
    """This server's session file, and the other servers' files.

    Args:
        directory: Where the files live.
        pid: This server's process id.
        alive: Whether a process id is running.
        clock: ``time.time`` (tests pass a fake).
        relay: The hot-reload relay's process id (0: none); read from
            ``SOLIDWORKS_MCP_RELAY_PID`` when omitted.
    """

    def __init__(
        self,
        directory: Path,
        pid: int | None = None,
        alive: Callable[[int], bool] = process_alive,
        clock: Callable[[], float] = time.time,
        relay: int | None = None,
    ) -> None:
        self.directory = directory
        self.pid = os.getpid() if pid is None else pid
        self._alive = alive
        self._clock = clock
        self.relay = relay_pid() if relay is None else relay

    @property
    def path(self) -> Path:
        """This server's own file."""
        return self.directory / f"{self.pid}.json"

    def record(self, solidworks_pid: int, key: DocumentKey | None) -> None:
        """Write the SolidWorks this server is bound to and its document (``None``: none)."""
        path, title = key or ("", "")
        entry = {
            "pid": self.pid,
            "solidworks_pid": solidworks_pid,
            "path": path,
            "title": title,
            "updated": self._clock(),
            "relay": self.relay,
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            partial = self.path.with_suffix(".tmp")
            partial.write_text(json.dumps(entry), encoding="utf-8")
            partial.replace(self.path)
        except OSError as exc:
            logger.debug("Could not write session file {}: {}", self.path, exc)

    def forget(self) -> None:
        """Delete this server's file (on disconnect)."""
        _delete(self.path)

    def _entries(self) -> list[dict[str, Any]]:
        """The other servers' entries; files of exited servers are deleted."""
        entries = []
        for file in sorted(self.directory.glob("*.json")):
            if file == self.path:
                continue
            try:
                entry = json.loads(file.read_text(encoding="utf-8"))
                pid = int(entry["pid"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if not self._alive(pid):
                _delete(file)
                continue
            entries.append(entry)
        return entries

    def _same_line(self, entry: Mapping[str, Any]) -> bool:
        """Whether ``entry`` is a server of this server's own relay (this session)."""
        return bool(self.relay) and entry.get("relay") == self.relay

    def others_on(
        self, solidworks_pid: int, key: DocumentKey | None
    ) -> list[dict[str, Any]]:
        """Other live servers driving the same SolidWorks on the same document.

        Without a SolidWorks process id (its window was never found) nothing
        can be told apart, so nothing is reported. The server a hot reload is
        replacing is this session, not another.
        """
        if key is None or not any(key) or not solidworks_pid:
            return []
        return [
            entry
            for entry in self._entries()
            if entry.get("solidworks_pid") == solidworks_pid
            and same_document(entry, key)
            and not self._same_line(entry)
        ]

    def claims(self) -> dict[int, list[int]]:
        """The SolidWorks other live servers are bound to: its process id -> their pids.

        Servers of this server's own relay don't count: the old server a hot
        reload replaces still holds the SolidWorks the new one is to keep.
        """
        claimed: dict[int, list[int]] = {}
        for entry in self._entries():
            solidworks = entry.get("solidworks_pid")
            if isinstance(solidworks, int) and solidworks > 0:
                if not self._same_line(entry):
                    claimed.setdefault(solidworks, []).append(int(entry["pid"]))
        return claimed

    def inherited(self) -> int:
        """The SolidWorks the latest other server of this relay was bound to (0: none).

        The relay starts a new server before stopping the old one, and starts
        another when one dies; either way the new one keeps the SolidWorks
        its predecessor had. The file of one that has exited counts too, so
        read this before :meth:`claims` deletes it.
        """
        if not self.relay:
            return 0
        latest, solidworks = float("-inf"), 0
        for file in self.directory.glob("*.json"):
            if file == self.path:
                continue
            try:
                entry = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(entry, dict) or not self._same_line(entry):
                continue
            pid, updated = entry.get("solidworks_pid"), entry.get("updated")
            if isinstance(pid, int) and pid > 0 and isinstance(updated, (int, float)):
                if updated > latest:
                    latest, solidworks = updated, pid
        return solidworks

    @contextlib.contextmanager
    def choosing(
        self,
        attempts: int = 100,
        interval: float = 0.05,
        sleep: Callable[[float], None] = time.sleep,
    ) -> Iterator[bool]:
        """Hold ``choosing.lock`` while this server picks its SolidWorks.

        The lock file holds its owner's process id; a lock whose owner has
        exited is taken over. After ``attempts`` tries ``interval`` seconds
        apart (5 s) the server goes on without it, as it does where the
        directory can't be written: a lock must never stop it binding.

        Yields:
            bool: Whether the lock is held.
        """
        lock = self.directory / CHOOSING_LOCK
        held = False
        for _ in range(attempts):
            taken = self._take(lock)
            if taken is not None:
                held = taken
                break
            if self._abandoned(lock):
                _delete(lock)
                continue
            sleep(interval)
        else:
            logger.warning("{} stayed held; choosing a SolidWorks without it", lock)
        try:
            yield held
        finally:
            if held:
                _delete(lock)

    def _take(self, lock: Path) -> bool | None:
        """Create ``lock`` holding this server's pid.

        Returns:
            ``True`` when created, ``None`` when another server holds it,
            ``False`` when it can't be created here at all.
        """
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # The lock exists - or the directory is a file, and holds none.
            return None if self.directory.is_dir() else False
        except OSError as exc:
            logger.debug("Could not create {}: {}", lock, exc)
            return False
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(str(self.pid))
        return True

    def _abandoned(self, lock: Path) -> bool:
        """Whether the lock's owner has exited (an unreadable lock is being written)."""
        try:
            owner = int(lock.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return False
        return not self._alive(owner)


def shared_document_notice(label: str, others: list[dict[str, Any]]) -> str | None:
    """The warning for a document other servers are also working on."""
    if not others:
        return None
    pids = ", ".join(str(entry["pid"]) for entry in others)
    who = (
        "Another MCP server" if len(others) == 1 else f"{len(others)} other MCP servers"
    )
    return (
        f"{who} (process {pids}) is also working on {label} in this "
        "SolidWorks, so its edits and this session's go into the same "
        "document. Make sure that is meant; otherwise give each client its "
        "own document, or its own SolidWorks."
    )
