"""Which SolidWorks an MCP server binds to: ``SOLIDWORKS_MCP_SOLIDWORKS_PID``.

Every MCP server used to bind ``SldWorks.Application``, a single entry of the
running object table (ROT), so all of them drove one SolidWorks and their
agents took turns in it: each switch of the active document made the other
agent's next call fail with ``active_document_changed`` (runbook #16). Each
running SolidWorks also registers itself in the ROT as ``SolidWorks_PID_<its
process id>`` (seen on SOLIDWORKS 2026 SP4.1, 2026-12-15), so a server can
bind one SolidWorks by its process id instead, and two agents can work in two
SolidWorks processes at once:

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

Listing the ROT reads its entries' names. Binding one (``GetObject``) is
what attaches, and it runs on the server's COM thread like every other call
(CLAUDE.md, threading rule 1).
"""

from __future__ import annotations

import os
import re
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

#: How a SolidWorks names itself in the ROT (an item moniker's name may
#: start with its "!" delimiter).
_MONIKER_NAME = re.compile(r"!?SolidWorks_PID_(\d+)", re.IGNORECASE)

#: The start of every message that says why no SolidWorks was bound; the
#: error classifier reads it as ``solidworks_unavailable``.
NOT_CONNECTED = "Not connected to SolidWorks"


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
        running: The process ids of the running SolidWorks.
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


def no_free_message(running: Iterable[int], claimed: Mapping[int, list[int]]) -> str:
    """Why ``auto`` bound nothing: no SolidWorks runs, or every one has a server."""
    pids = sorted(running)
    if not pids:
        return (
            f"{NOT_CONNECTED}: {ENV}=auto binds a SolidWorks that is already "
            "running, and none is. Start SolidWorks; the next call binds it."
        )
    busy = {pid: claimed[pid] for pid in pids if pid in claimed}
    return (
        f"{NOT_CONNECTED}: {ENV}=auto binds a running SolidWorks that no other "
        "MCP server is using, and every running one has one "
        f"({_servers(busy)}). Start another SolidWorks and the next call "
        f"binds it; or leave {ENV} unset to share one, taking turns with the "
        "other server."
    )


def pinned_message(pid: int, running: Iterable[int], alive: bool) -> str:
    """Why SolidWorks ``pid`` (``SOLIDWORKS_MCP_SOLIDWORKS_PID``) couldn't be bound."""
    if alive:
        return (
            f"{NOT_CONNECTED}: {ENV}={pid}, and process {pid} runs but isn't a "
            "SolidWorks registered for automation: it may still be starting "
            "(retry once it has), run as administrator while the server "
            "doesn't, or not be SolidWorks."
        )
    pids = sorted(running)
    now = (
        f" SolidWorks running now: process {', '.join(str(p) for p in pids)}."
        if pids
        else " No SolidWorks is running now."
    )
    return (
        f"{NOT_CONNECTED}: {ENV}={pid}, and no SolidWorks with that process id "
        f"is running.{now} Set {ENV} to the process id of the SolidWorks to "
        "use (or 'auto'), then restart the MCP server."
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
    """The running SolidWorks: listed and bound through the ROT.

    Args:
        com: ``pythoncom`` (tests pass a fake with ``GetRunningObjectTable``,
            ``CreateBindCtx`` and ``IID_IDispatch``).
        register: This server's session register: which SolidWorks the
            other servers are bound to.
        alive: Whether a process runs (:func:`sessions.process_alive`).
        started: When a process started (:func:`sessions.process_started`).
    """

    def __init__(
        self,
        com: Any,
        register: SessionRegister,
        alive: Callable[[int], bool] = process_alive,
        started: Callable[[int], int | None] = process_started,
    ) -> None:
        self._com = com
        self.register = register
        self.alive = alive
        self._started = started

    def running(self) -> dict[int, Any]:
        """Every SolidWorks in the ROT: its process id -> its ROT entry (moniker)."""
        table = self._com.GetRunningObjectTable()
        context = self._com.CreateBindCtx(0)
        found: dict[int, Any] = {}
        for moniker in table.EnumRunning():
            try:
                name = moniker.GetDisplayName(context, None)
            except Exception:  # noqa: BLE001 - an entry that can't be named isn't SolidWorks'
                continue
            pid = solidworks_pid(str(name or ""))
            if pid:
                found.setdefault(pid, moniker)
        return found

    def bind(self, pid: int) -> Any:
        """SolidWorks ``pid``'s application object, as ``IDispatch``.

        Returns:
            Any: The object, or ``None`` when no SolidWorks with that process
            id is registered.

        Raises:
            Exception: ``com_error`` when its entry went away meanwhile.
        """
        moniker = self.running().get(pid)
        if moniker is None:
            return None
        unknown = self._com.GetRunningObjectTable().GetObject(moniker)
        return unknown.QueryInterface(self._com.IID_IDispatch)

    def _pick(self) -> tuple[int, dict[int, Any], dict[int, list[int]]]:
        """The free SolidWorks (0: none), the running ones and the claimed ones."""
        running = self.running()
        # Before claims(), which deletes the files of exited servers.
        inherited = self.register.inherited()
        claimed = self.register.claims()
        return pick_free(running, claimed, inherited, self._started), running, claimed

    def free(self) -> int:
        """The SolidWorks :meth:`claim_free` would take now (0: none); claims nothing."""
        return self._pick()[0]

    def claim_free(self) -> int:
        """Take a running SolidWorks no other live server is bound to.

        Under the register's lock, so two servers starting together don't
        take the same one; this server's session file names it before the
        lock is let go.

        Returns:
            int: Its process id.

        Raises:
            InstanceUnavailable: None runs, or every one has a server.
        """
        with self.register.choosing():
            pid, running, claimed = self._pick()
            if not pid:
                raise InstanceUnavailable(no_free_message(running, claimed))
            self.register.record(pid, None)
        return pid
