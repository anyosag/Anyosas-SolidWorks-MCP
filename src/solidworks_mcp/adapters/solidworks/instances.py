"""Which SolidWorks an MCP server binds to: ``SOLIDWORKS_MCP_SOLIDWORKS_PID``.

Every MCP server used to bind ``SldWorks.Application``, a single entry of the
running object table (ROT), so all of them drove one SolidWorks and their
agents took turns in it: each switch of the active document made the other
agent's next call fail with ``active_document_changed`` (runbook #16). With
``SOLIDWORKS_MCP_SOLIDWORKS_PID`` a server binds one SolidWorks by its process
id instead, so two agents can work in two SolidWorks processes at once:

* unset or empty: the SolidWorks ``GetActiveObject`` finds, as before.
  Connect starts one when none is running, and after it exits the server
  reconnects to whichever SolidWorks runs then.
* a process id: that SolidWorks only.
* ``auto``: a running SolidWorks no other live MCP server is bound to (each
  server writes the one it is bound to in its session file, ``sessions.py``),
  the one started last when several are free (:func:`pick_free`). A server
  the hot-reload relay starts in place of another keeps the one its
  predecessor had.

With a process id or ``auto`` the server never starts SolidWorks, and once
bound it stays on that SolidWorks: when it exits, calls return
``solidworks_unavailable`` (they never move to another SolidWorks, which
could be another agent's) until the server is restarted.

How a SolidWorks is found (:class:`SolidWorksProcesses`, COM pitfall #66). A
running SolidWorks can have two kinds of ROT entry, and may have neither:

* one of its own, ``SolidWorks_PID_<pid>``, whose name gives its process id.
  Seen for one session on 2026-12-15, but not for a second session started
  beside it, nor for a session started from the 3DEXPERIENCE launcher
  (2026-12-19).
* the shared one, ``!{CLSID of SldWorks.Application}``, which is what
  ``GetActiveObject`` finds. One session holds it at a time; a second took
  it only once the first had closed. Its name gives no process id, so when
  a SolidWorks without an entry of its own is wanted, the shared entry is
  bound and asked (``ISldWorks.GetProcessID``: one read-only call, which
  waits while that SolidWorks is busy).

The ``SLDWORKS.exe`` processes themselves come from Win32 (a toolhelp
snapshot, no COM), so a SolidWorks with neither entry is named in the error
as one this server can't reach. Binding (``GetObject``) runs on the server's
COM thread like every other call (CLAUDE.md, threading rule 1).
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .sessions import SessionRegister, process_alive, process_started

ENV = "SOLIDWORKS_MCP_SOLIDWORKS_PID"

#: The modes: share the SolidWorks ``GetActiveObject`` finds, bind one
#: process id, or bind a free running SolidWorks.
SHARED = "shared"
PINNED = "pid"
AUTO = "auto"

#: How a SolidWorks names its own ROT entry (an item moniker's name may
#: start with its "!" delimiter).
_MONIKER_NAME = re.compile(r"!?SolidWorks_PID_(\d+)", re.IGNORECASE)

#: SolidWorks' ProgID, and the CLSID it maps to on SOLIDWORKS 2026 (the
#: shared entry is named ``!`` and the CLSID), used when the registry can't
#: be read.
PROG_ID = "SldWorks.Application"
KNOWN_CLSID = "{666AAEE2-7A21-40FC-B768-2078840A88C3}"

#: The start of every message that says why no SolidWorks was bound; the
#: error classifier reads it as ``solidworks_unavailable``.
NOT_CONNECTED = "Not connected to SolidWorks"

#: How messages name the shared entry.
_SHARED_ENTRY = f"the shared {PROG_ID} entry"

#: ``CreateToolhelp32Snapshot``: list processes; its failure handle.
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_EXE_NAME = "sldworks.exe"


class InstanceUnavailable(Exception):
    """The SolidWorks the setting asks for can't be bound now; the message says why."""


@dataclass(frozen=True)
class InstanceChoice:
    """How this server picks its SolidWorks.

    Attributes:
        mode: :data:`SHARED`, :data:`PINNED` or :data:`AUTO`.
        pid: The process id, in :data:`PINNED` mode.
    """

    mode: str = SHARED
    pid: int = 0

    @property
    def shared(self) -> bool:
        """Whether the server binds whatever ``GetActiveObject`` finds."""
        return self.mode == SHARED

    def setting(self) -> str:
        """The setting as a message names it, e.g. ``SOLIDWORKS_MCP_SOLIDWORKS_PID=auto``."""
        if self.shared:
            return f"{ENV} unset"
        return f"{ENV}={self.pid if self.mode == PINNED else AUTO}"


def instance_choice(env: Mapping[str, str] | None = None) -> InstanceChoice:
    """Read ``SOLIDWORKS_MCP_SOLIDWORKS_PID``.

    Args:
        env: The environment (``os.environ`` when omitted).

    Returns:
        InstanceChoice: Shared when the setting is unset or empty.

    Raises:
        InstanceUnavailable: The value is neither a process id nor ``auto``.
            A setting that can't be read binds nothing: sharing instead would
            put the agent on the SolidWorks the user meant to keep it off.
    """
    value = (os.environ if env is None else env).get(ENV, "").strip()
    if not value:
        return InstanceChoice()
    if value.lower() == AUTO:
        return InstanceChoice(AUTO)
    if value.isascii() and value.isdigit() and int(value) > 0:
        return InstanceChoice(PINNED, int(value))
    raise InstanceUnavailable(
        f"{NOT_CONNECTED}: {ENV} is {value!r}, which is neither a SolidWorks "
        "process id nor 'auto'. Set it to the process id of SLDWORKS.exe "
        "(Task Manager, Details tab), to 'auto', or leave it unset, then "
        "restart the MCP server."
    )


def solidworks_pid(name: str) -> int:
    """The process id in a ROT entry named ``SolidWorks_PID_<pid>`` (0: not one)."""
    match = _MONIKER_NAME.fullmatch(name.strip())
    return int(match.group(1)) if match else 0


def _registered_clsid(prog_id: str) -> str:
    """The CLSID the registry gives ``prog_id`` (no COM object is made)."""
    import pywintypes  # Windows only; imported here so the module loads anywhere

    return str(pywintypes.IID(prog_id))


def shared_entry_names(
    clsid_of: Callable[[str], str] = _registered_clsid,
) -> frozenset[str]:
    """The names the shared ``SldWorks.Application`` entry can have, upper case.

    Args:
        clsid_of: Reads a ProgID's CLSID (the registry; tests pass a fake).

    Returns:
        frozenset[str]: ``!`` and the CLSID: the registered one, and the one
        SOLIDWORKS 2026 has (:data:`KNOWN_CLSID`).
    """
    clsids = {KNOWN_CLSID}
    try:
        clsids.add(str(clsid_of(PROG_ID)))
    except Exception:  # noqa: BLE001 - SolidWorks not installed or not registered
        pass
    return frozenset(f"!{clsid.upper()}" for clsid in clsids)


class _ProcessEntry(ctypes.Structure):
    """``PROCESSENTRY32W`` (tlhelp32.h)."""

    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _load_kernel32() -> Any:
    """``kernel32`` with the toolhelp functions typed (handles are pointers)."""
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    dll.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    for name in ("Process32FirstW", "Process32NextW"):
        function = getattr(dll, name)
        function.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
        function.restype = ctypes.c_int
    dll.CloseHandle.argtypes = [ctypes.c_void_p]
    dll.CloseHandle.restype = ctypes.c_int
    return dll


def listed_solidworks(
    kernel32: Any = None, platform: str | None = None
) -> set[int] | None:
    """The ``SLDWORKS.exe`` processes running now, from Win32 only (no COM).

    Args:
        kernel32: A ``kernel32``-like object (tests pass a fake).
        platform: ``sys.platform`` (tests pass another value).

    Returns:
        set[int] | None: Their process ids; ``None`` off Windows or when the
        processes can't be listed.
    """
    if (platform or sys.platform) != "win32":
        return None
    dll = kernel32 or _load_kernel32()
    snapshot = dll.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        return None
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        found: set[int] = set()
        more = dll.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == _EXE_NAME:
                found.add(int(entry.th32ProcessID))
            more = dll.Process32NextW(snapshot, ctypes.byref(entry))
        return found
    finally:
        dll.CloseHandle(snapshot)


@dataclass
class Census:
    """The running SolidWorks, and which of them this server can reach.

    Attributes:
        listed: The ``SLDWORKS.exe`` processes (``None``: couldn't be listed).
        named: Each SolidWorks with an entry of its own: process id -> entry.
        shared: The shared ``SldWorks.Application`` entries (one, or none).
        probed: Whether the shared entry was asked which SolidWorks it is.
        holder: The SolidWorks the shared entry belongs to (0: not known).
        holder_app: What binding the shared entry returned.
    """

    listed: set[int] | None
    named: dict[int, Any]
    shared: list[Any]
    probed: bool = False
    holder: int = 0
    holder_app: Any = None

    @property
    def unnamed(self) -> set[int]:
        """The listed SolidWorks with no entry of their own."""
        return set() if self.listed is None else self.listed - set(self.named)

    @property
    def reachable(self) -> set[int]:
        """The SolidWorks this server can bind.

        Until the shared entry is asked, any SolidWorks without an entry of
        its own may be the one holding it.
        """
        found = set(self.named)
        if self.holder:
            found.add(self.holder)
        elif self.shared and not self.probed:
            found |= self.unnamed
        return found

    @property
    def unreachable(self) -> set[int]:
        """The listed SolidWorks this server can't bind."""
        return set() if self.listed is None else self.listed - self.reachable

    def not_solidworks(self, pid: int) -> bool:
        """Whether process ``pid`` is known not to be a SolidWorks (it may not run)."""
        return self.listed is not None and pid not in self.listed | set(self.named)


def pick_free(
    running: Iterable[int],
    claimed: Mapping[int, list[int]],
    inherited: int = 0,
    started: Callable[[int], int | None] = lambda _pid: None,
) -> int:
    """The SolidWorks an ``auto`` server takes (0: none).

    Of several free ones, the one started last: the SolidWorks the user just
    started for a new agent, or started again after one crashed. The one
    started first is usually the SolidWorks the user has been working in.

    Args:
        running: The process ids of the SolidWorks this server can reach.
        claimed: The ones other live servers are bound to, with their pids.
        inherited: The one the server this one replaces had (a hot reload
            starts the new server while the old one still holds it).
        started: When a process started (larger is later; ``None``:
            unknown, counted last).

    Returns:
        int: ``inherited`` while it runs, else the free one started last
        (the lowest process id among those whose start can't be read).
    """
    pids = set(running)
    if inherited in pids:
        return inherited
    free = [pid for pid in pids if pid not in claimed]
    if not free:
        return 0

    def order(pid: int) -> tuple[bool, float, int]:
        when = started(pid)
        return (when is not None, float(when or 0), -pid)

    return max(free, key=order)


def _servers(claimed: Mapping[int, list[int]]) -> str:
    """``SolidWorks 43888: MCP server 1234; ...`` for a message."""
    return "; ".join(
        f"SolidWorks {pid}: MCP server {', '.join(str(s) for s in sorted(servers))}"
        for pid, servers in sorted(claimed.items())
    )


def _shared_owner(census: Census) -> str:
    """Who holds the shared entry, as a clause."""
    if census.holder:
        return f"{_SHARED_ENTRY} belongs to SolidWorks {census.holder}"
    if census.shared:
        return f"{_SHARED_ENTRY} didn't say which SolidWorks it is"
    return f"no SolidWorks holds {_SHARED_ENTRY}"


def unreachable_note(census: Census) -> str:
    """A sentence on the running SolidWorks this server can't reach ('' when none)."""
    lost = sorted(census.unreachable)
    if not lost:
        return ""
    which = ", ".join(str(pid) for pid in lost)
    return (
        f" SolidWorks {which} runs but can't be reached: it has no entry of its "
        "own (SolidWorks_PID_<pid>) in the running object table, and "
        f"{_shared_owner(census)}, which SolidWorks gives to one session at a "
        "time."
    )


def no_free_message(census: Census, claimed: Mapping[int, list[int]]) -> str:
    """Why ``auto`` bound nothing: none runs, none can be reached, or all are taken."""
    reachable = sorted(census.reachable)
    lost = unreachable_note(census)
    if not reachable and not lost:
        return (
            f"{NOT_CONNECTED}: {ENV}=auto binds a SolidWorks that is already "
            "running, and none is. Start SolidWorks; the next call binds it."
        )
    if not reachable:
        return f"{NOT_CONNECTED}: {ENV}=auto found no SolidWorks it can bind.{lost}"
    busy = {pid: claimed.get(pid, []) for pid in reachable}
    return (
        f"{NOT_CONNECTED}: {ENV}=auto binds a running SolidWorks that no other "
        f"MCP server is using, and every one it can reach has one "
        f"({_servers(busy)}).{lost} Start another SolidWorks and retry: the "
        f"next call binds it if it can reach it. Or leave {ENV} unset to share "
        "one, taking turns with the other server."
    )


def pinned_message(pid: int, census: Census, alive: bool) -> str:
    """Why SolidWorks ``pid`` (``SOLIDWORKS_MCP_SOLIDWORKS_PID``) couldn't be bound."""
    head = f"{NOT_CONNECTED}: {ENV}={pid}, and"
    fix = (
        f"Set {ENV} to the process id of the SolidWorks to use (or 'auto'), "
        "then restart the MCP server."
    )
    if not alive:
        now = sorted((census.listed or set()) | set(census.named))
        running = (
            f" SolidWorks running now: process {', '.join(str(p) for p in now)}."
            if now
            else " No SolidWorks is running now."
        )
        return f"{head} no SolidWorks with that process id is running.{running} {fix}"
    if census.not_solidworks(pid):
        return f"{head} process {pid} isn't SolidWorks (SLDWORKS.exe). {fix}"
    if census.holder and census.holder != pid:
        return (
            f"{head} SolidWorks {pid} runs but can't be reached: it has no "
            f"entry of its own (SolidWorks_PID_{pid}) in the running object "
            f"table, and {_shared_owner(census)}, which SolidWorks gives to one "
            f"session at a time. Close SolidWorks {census.holder} and {pid} "
            f"should take it over, or set {ENV} to {census.holder}."
        )
    return (
        f"{head} SolidWorks {pid} runs but has no entry in the running object "
        f"table yet, and {_shared_owner(census)}: it may still be starting "
        "(retry once it has), or run as administrator while the server doesn't."
    )


def exited_message(gone: str, choice: InstanceChoice, pid: int) -> str:
    """The error once the SolidWorks a bound server was on has exited.

    Args:
        gone: What exited and which call that stopped.
        choice: The setting the server binds by (not shared).
        pid: The process that exited.

    Returns:
        str: ``gone``, then why the server binds no other SolidWorks and
        what to do.
    """
    if choice.mode == PINNED:
        fix = (
            f"set {ENV} to the process id of a running SolidWorks (or 'auto') "
            "and restart the MCP server"
        )
    else:
        fix = (
            "restart the MCP server (the reload_mcp_server tool, where the "
            "client has it, or reconnect the server in the client); it then "
            "binds a running SolidWorks no other MCP server is using"
        )
    return (
        f"{gone}. This server stays on SolidWorks process {pid} "
        f"({choice.setting()}) and binds no other, which may be another "
        f"agent's; to go on, {fix}."
    )


class SolidWorksProcesses:
    """The running SolidWorks: listed through Win32, bound through the ROT.

    Args:
        com: ``pythoncom`` (tests pass a fake with ``GetRunningObjectTable``,
            ``CreateBindCtx`` and ``IID_IDispatch``).
        register: This server's session register: which SolidWorks the
            other servers are bound to.
        alive: Whether a process runs (:func:`sessions.process_alive`).
        started: When a process started (:func:`sessions.process_started`).
        listed: The ``SLDWORKS.exe`` processes (:func:`listed_solidworks`).
        identify: The process id of the SolidWorks behind a bound entry
            (the adapter reads ``ISldWorks.GetProcessID``); without it the
            shared entry is never asked.
        shared_names: The shared entry's names (:func:`shared_entry_names`).
    """

    def __init__(
        self,
        com: Any,
        register: SessionRegister,
        alive: Callable[[int], bool] = process_alive,
        started: Callable[[int], int | None] = process_started,
        listed: Callable[[], set[int] | None] = listed_solidworks,
        identify: Callable[[Any], int] | None = None,
        shared_names: frozenset[str] | None = None,
    ) -> None:
        self._com = com
        self.register = register
        self.alive = alive
        self._started = started
        self._listed = listed
        self._identify = identify
        self._shared_names = (
            shared_entry_names() if shared_names is None else shared_names
        )

    def entries(self) -> tuple[dict[int, Any], list[Any]]:
        """The ROT's SolidWorks entries: their own by process id, and the shared ones."""
        table = self._com.GetRunningObjectTable()
        context = self._com.CreateBindCtx(0)
        named: dict[int, Any] = {}
        shared: list[Any] = []
        for moniker in table.EnumRunning():
            try:
                name = str(moniker.GetDisplayName(context, None) or "")
            except Exception:  # noqa: BLE001 - an entry that can't be named isn't SolidWorks'
                continue
            pid = solidworks_pid(name)
            if pid:
                named.setdefault(pid, moniker)
            elif name.strip().upper() in self._shared_names:
                shared.append(moniker)
        return named, shared

    def census(self, probe: bool = True, target: int = 0) -> Census:
        """What runs, and what this server can reach.

        Args:
            probe: Whether the shared entry may be asked which SolidWorks it
                is. It is asked only when that can matter: a listed
                SolidWorks has no entry of its own (or ``target`` has none),
                or the processes couldn't be listed.
            target: The one SolidWorks wanted (0: any).

        Returns:
            Census: The processes and entries found.
        """
        named, shared = self.entries()
        census = Census(self._listed(), named, shared)
        if probe and shared and self._worth_asking(census, target):
            self._ask_shared(census)
        return census

    @staticmethod
    def _worth_asking(census: Census, target: int) -> bool:
        """Whether knowing the shared entry's SolidWorks can change the answer."""
        if target:
            return target not in census.named and (
                census.listed is None or target in census.listed
            )
        return census.listed is None or bool(census.unnamed)

    def _ask_shared(self, census: Census) -> None:
        """Bind the shared entry and ask its SolidWorks for its process id."""
        census.probed = True
        if self._identify is None:
            return
        for moniker in census.shared:
            try:
                app = self._bind(moniker)
                pid = int(self._identify(app))
            except Exception:  # noqa: BLE001 - gone, or not answering: not reachable
                continue
            if pid > 0:
                census.holder, census.holder_app = pid, app
                return

    def _bind(self, moniker: Any) -> Any:
        """The object an entry was registered with, as ``IDispatch``."""
        unknown = self._com.GetRunningObjectTable().GetObject(moniker)
        return unknown.QueryInterface(self._com.IID_IDispatch)

    def find(self, pid: int, census: Census | None = None) -> Any:
        """SolidWorks ``pid``'s application object, as ``IDispatch``.

        Args:
            pid: Its process id.
            census: What was found already (taken now when omitted).

        Returns:
            Any: The object, or ``None`` when that SolidWorks can't be reached.

        Raises:
            Exception: ``com_error`` when its entry went away meanwhile.
        """
        census = census or self.census(target=pid)
        moniker = census.named.get(pid)
        if moniker is not None:
            return self._bind(moniker)
        return census.holder_app if census.holder == pid else None

    def _pick(self, census: Census) -> tuple[int, dict[int, list[int]]]:
        """The free SolidWorks among ``census``'s (0: none), and the claimed ones."""
        # Before claims(), which deletes the files of exited servers.
        inherited = self.register.inherited()
        claimed = self.register.claims()
        free = pick_free(census.reachable, claimed, inherited, self._started)
        return free, claimed

    def free(self, probe: bool = True) -> int:
        """The SolidWorks :meth:`claim_free` would take now (0: none); claims nothing.

        Without ``probe`` the shared entry isn't asked, so a SolidWorks with
        no entry of its own counts as one that might be reached.
        """
        return self._pick(self.census(probe=probe))[0]

    def claim_free(self) -> int:
        """Take a running SolidWorks no other live server is bound to.

        The shared entry is asked first, outside the register's lock: a busy
        SolidWorks makes that call wait, and it mustn't hold up other
        servers' picks. The pick is under the lock, so two servers starting
        together don't take the same one; this server's session file names it
        before the lock is let go.

        Returns:
            int: Its process id.

        Raises:
            InstanceUnavailable: None runs, none can be reached, or every one
                has a server.
        """
        census = self.census()
        with self.register.choosing():
            pid, claimed = self._pick(census)
            if not pid:
                raise InstanceUnavailable(no_free_message(census, claimed))
            self.register.record(pid, None)
        return pid
