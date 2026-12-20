"""Binding the SolidWorks ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` names, and staying on it.

Two SolidWorks run: A (process 43888, started first) and B (51200). Unless a
test says otherwise each has an entry of its own, ``SolidWorks_PID_<pid>``,
in the running object table; some tests start one with only the shared
``SldWorks.Application`` entry, or with none (COM pitfall #68). The table,
the windows and the processes are faked (``solidworks/fake_rot.py``,
``solidworks/fake_user32.py``), so no SolidWorks is bound or started.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters import pywin32_adapter
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import window as window_module
from solidworks_mcp.adapters.solidworks.dialogs import find_modal_dialogs
from solidworks_mcp.adapters.solidworks.instances import SolidWorksProcesses
from solidworks_mcp.adapters.solidworks.sessions import SessionRegister
from solidworks_mcp.adapters.solidworks.window import SolidWorksWindow, keeper_for
from solidworks_mcp.exceptions import SolidWorksMCPError
from solidworks_mcp.tools.error_classifier import ErrorClassifier

from .solidworks.fake_rot import SHARED_NAME, FakeCom
from .solidworks.fake_user32 import FakeUser32

A_PID, B_PID, C_PID = 43888, 51200, 60000
A_FRAME, B_FRAME, C_FRAME, B_NEW_FRAME = 0x1000, 0x5000, 0x9000, 0x5100
EDITOR = 0x2000
ME = 11
STARTED = {A_PID: 100, B_PID: 200, C_PID: 300}
ENV = "SOLIDWORKS_MCP_SOLIDWORKS_PID"


class _Frame:
    def __init__(self, hwnd: int) -> None:
        self.hwnd = hwnd

    def GetHWnd(self) -> int:  # noqa: N802 - COM name
        return self.hwnd


class _App:
    """A ``SldWorks.Application``: its process, frame, revision and toggles."""

    def __init__(self, hwnd: int, pid: int = 0) -> None:
        self.hwnd = hwnd
        self.pid = pid
        self.revision: object = "34.4.1"
        self.toggles: list[tuple[int, bool]] = []
        self.Visible = True

    @property
    def RevisionNumber(self) -> object:  # noqa: N802 - COM name
        if isinstance(self.revision, BaseException):
            raise self.revision
        return self.revision

    def GetProcessID(self) -> int:  # noqa: N802 - COM name
        return self.pid

    def Frame(self) -> _Frame:  # noqa: N802 - COM name
        return _Frame(self.hwnd)

    def SetUserPreferenceToggle(self, preference: int, value: bool) -> None:  # noqa: N802
        self.toggles.append((preference, value))


class _Machine:
    """The windows, the running object table and the SolidWorks processes."""

    def __init__(self) -> None:
        self.user32 = FakeUser32()
        self.user32.add(EDITOR, 4242, title="Editor")
        self.user32.foreground = EDITOR
        self.rot = FakeCom()
        self.living: set[int] = set()
        #: The SLDWORKS.exe processes among ``living``.
        self.solidworks: set[int] = set()
        self.apps: dict[int, _App] = {}
        #: What GetActiveObject("SldWorks.Application") finds.
        self.active: _App | None = None
        self.active_calls = 0

    def start(
        self, pid: int, frame: int, *, own_entry: bool = True, shared: bool = False
    ) -> _App:
        """A SolidWorks starts, with its own ROT entry, the shared one, both or none."""
        app = self.apps[pid] = _App(frame, pid)
        self.user32.add(frame, pid, title="SOLIDWORKS")
        if own_entry:
            self.rot.register(pid, app)
        if shared:
            self.rot.register_shared(app)
        self.living.add(pid)
        self.solidworks.add(pid)
        return app

    def exit(self, pid: int) -> None:
        app = self.apps.pop(pid)
        self.user32.remove(app.hwnd)
        self.rot.revoke(pid)
        if any(self.rot.objects.get(m) is app for m in self.rot.entries):
            self.rot.revoke_shared()
        self.living.discard(pid)
        self.solidworks.discard(pid)
        if self.active is app:
            self.active = None

    def get_active_object(self, prog_id: str) -> _App:
        assert prog_id == "SldWorks.Application"
        self.active_calls += 1
        if self.active is None:
            raise RuntimeError(-2147221021, "Operation unavailable")
        return self.active


@pytest.fixture(autouse=True)
def _fresh_keepers() -> Any:
    yield
    for keeper in list(window_module._KEEPERS.values()):
        keeper.stop()
    window_module._KEEPERS.clear()


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> _Machine:
    made = _Machine()
    made.start(A_PID, A_FRAME)
    made.start(B_PID, B_FRAME)
    made.active = made.apps[A_PID]
    monkeypatch.setattr(pywin32_adapter, "PYWIN32_AVAILABLE", True)
    monkeypatch.setattr(pywin32_adapter.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        pywin32_adapter, "pywintypes", SimpleNamespace(com_error=RuntimeError)
    )
    monkeypatch.setattr(
        pywin32_adapter,
        "SolidWorksWindow",
        lambda hwnd: SolidWorksWindow(hwnd, made.user32),
    )
    monkeypatch.setattr(
        pywin32_adapter, "_dynamic_module", SimpleNamespace(Dispatch=lambda raw: raw)
    )
    monkeypatch.setattr(
        pywin32_adapter,
        "win32com",
        SimpleNamespace(client=SimpleNamespace(GetActiveObject=made.get_active_object)),
    )
    monkeypatch.setattr(
        pywin32_adapter,
        "pythoncom",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    monkeypatch.setenv("SOLIDWORKS_MCP_DIALOG_TIMEOUT_SECONDS", "0")
    monkeypatch.delenv("SOLIDWORKS_MCP_HEADLESS", raising=False)
    monkeypatch.delenv(ENV, raising=False)
    return made


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The connect's waits, which take no time here."""
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(pywin32_adapter.asyncio, "sleep", sleep)
    return waited


def _server(
    machine: _Machine, directory: Path, pid: int = ME, relay: int = 0
) -> PyWin32Adapter:
    """An MCP server's adapter: its session register, over the fake ROT."""
    adapter = PyWin32Adapter({})
    adapter._sessions = SessionRegister(
        directory, pid=pid, alive=lambda _p: True, relay=relay
    )
    adapter._processes = SolidWorksProcesses(
        machine.rot,
        adapter._sessions,
        alive=lambda p: p in machine.living,
        started=STARTED.get,
        listed=lambda: set(machine.solidworks),
        identify=adapter._process_of,  # the adapter's own: GetProcessID
        shared_names=frozenset({SHARED_NAME}),
    )
    return adapter


@pytest.fixture
def server(machine: _Machine, tmp_path: Path, sleeps: list[float]) -> PyWin32Adapter:
    return _server(machine, tmp_path)


def _other_server(directory: Path, pid: int, solidworks: int, relay: int = 0) -> None:
    """Another live MCP server, bound to SolidWorks ``solidworks``."""
    register = SessionRegister(directory, pid=pid, alive=lambda _p: True, relay=relay)
    register.record(solidworks, None)


def _recorded(directory: Path, pid: int = ME) -> int | None:
    """The SolidWorks a server's session file says it is bound to (None: no file)."""
    file = directory / f"{pid}.json"
    if not file.exists():
        return None
    return int(json.loads(file.read_text(encoding="utf-8"))["solidworks_pid"])


def _unavailable(message: str | None) -> bool:
    classified = ErrorClassifier().classify(str(message))
    return classified.error_type == "solidworks_unavailable"


def _never_run() -> None:
    raise AssertionError("the operation ran")


# ---- a process id ------------------------------------------------------------


async def test_a_process_id_binds_that_solidworks(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, str(B_PID))

    await server.connect()

    assert server.swApp is machine.apps[B_PID]
    assert (server._sw_process_id, server._chosen_pid) == (B_PID, B_PID)
    assert server._window is not None and server._window.hwnd == B_FRAME
    assert (150, False) in machine.apps[B_PID].toggles
    assert machine.apps[A_PID].toggles == []  # the other SolidWorks untouched
    assert machine.active_calls == 0
    assert _recorded(tmp_path) == B_PID
    assert server.connection_problem() is None


async def test_the_watchers_follow_the_bound_solidworks(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keeper, the busy check and the dialog watchdog all use B's frame."""
    monkeypatch.setenv(ENV, str(B_PID))
    monkeypatch.setenv("SOLIDWORKS_MCP_BUSY_WAIT_SECONDS", "0")
    await server.connect()
    user32 = machine.user32

    assert server._keeper is keeper_for(SolidWorksWindow(B_FRAME, user32))
    # A is busy and shows a dialog: B's calls run.
    user32.windows[A_FRAME].hung = True
    user32.windows[A_FRAME].enabled = False
    user32.add(0x1100, A_PID, title="A's question", class_name="#32770")
    assert server._handle_com_operation("add_line", lambda: "line").data == "line"
    # B's frame is disabled too, but the only dialog up is A's.
    user32.windows[B_FRAME].enabled = False
    assert find_modal_dialogs(server._window, user32) == []  # type: ignore[arg-type]
    user32.add(0x5200, B_PID, title="B's question", class_name="#32770")
    assert find_modal_dialogs(server._window, user32) == [0x5200]  # type: ignore[arg-type]
    # B busy is refused.
    user32.remove(0x5200)
    user32.windows[B_FRAME].enabled = True
    user32.windows[B_FRAME].hung = True
    busy = server._handle_com_operation("add_line", _never_run)
    assert "SolidWorks is busy" in str(busy.error)


async def test_a_process_that_is_not_running_binds_nothing(
    server: PyWin32Adapter,
    machine: _Machine,
    sleeps: list[float],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, str(C_PID))

    with pytest.raises(SolidWorksMCPError, match="no SolidWorks with that process"):
        await server.connect()

    problem = server.connection_problem()
    assert problem is not None and _unavailable(problem)
    assert "SolidWorks running now: process 43888, 51200." in problem
    assert sleeps == []  # a process that isn't running isn't waited for
    assert server.swApp is None
    assert machine.active_calls == 0
    assert _recorded(tmp_path) is None


async def test_a_process_that_never_registers_is_waited_for_then_reported(
    server: PyWin32Adapter,
    machine: _Machine,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, str(C_PID))
    machine.living.add(C_PID)  # a SolidWorks starting: no ROT entry yet
    machine.solidworks.add(C_PID)

    with pytest.raises(SolidWorksMCPError, match="it may still be starting"):
        await server.connect()

    assert sleeps == [1.0] * 8


async def test_a_running_process_that_is_not_solidworks_is_refused_at_once(
    server: PyWin32Adapter,
    machine: _Machine,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "4242")
    machine.living.add(4242)  # the editor

    with pytest.raises(SolidWorksMCPError, match="isn't SolidWorks"):
        await server.connect()

    assert sleeps == []  # it won't become SolidWorks
    assert machine.rot.bound == []


async def test_a_process_that_registers_while_waited_for_is_bound(
    server: PyWin32Adapter,
    machine: _Machine,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, str(C_PID))
    machine.living.add(C_PID)
    machine.solidworks.add(C_PID)

    async def starting(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            machine.start(C_PID, C_FRAME)

    monkeypatch.setattr(pywin32_adapter.asyncio, "sleep", starting)

    await server.connect()

    assert server.swApp is machine.apps[C_PID]
    assert sleeps == [1.0, 1.0]


async def test_a_setting_that_cannot_be_read_binds_nothing(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, "sldworks")

    with pytest.raises(SolidWorksMCPError):
        await server.connect()

    assert "SOLIDWORKS_MCP_SOLIDWORKS_PID is 'sldworks'" in str(
        server.connection_problem()
    )
    assert server.is_application_running() is False
    assert machine.active_calls == 0


async def test_a_later_connect_clears_the_problem_and_disconnect_forgets(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, str(C_PID))
    with pytest.raises(SolidWorksMCPError):
        await server.connect()
    machine.start(C_PID, C_FRAME)

    await server.connect()
    assert server.connection_problem() is None
    await server.disconnect()

    assert (server._chosen_pid, server._sw_process_id) == (0, 0)
    assert server.connection_problem() is None
    assert _recorded(tmp_path) is None


# ---- auto ----------------------------------------------------------------------


async def test_auto_takes_the_solidworks_no_other_server_has(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "auto")
    _other_server(tmp_path, 22, A_PID)

    await server.connect()

    assert server.swApp is machine.apps[B_PID]
    assert server._sw_process_id == B_PID
    assert _recorded(tmp_path) == B_PID
    assert machine.active_calls == 0


async def test_two_auto_servers_take_one_solidworks_each(
    machine: _Machine,
    tmp_path: Path,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "auto")
    first, second = _server(machine, tmp_path, 11), _server(machine, tmp_path, 22)

    await first.connect()
    await second.connect()

    assert first.swApp is machine.apps[B_PID]  # started last
    assert second.swApp is machine.apps[A_PID]
    assert (_recorded(tmp_path, 11), _recorded(tmp_path, 22)) == (B_PID, A_PID)


async def test_auto_takes_the_solidworks_started_last(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A, open all along, is likely the user's; C was just started for this agent."""
    monkeypatch.setenv(ENV, "auto")
    machine.start(C_PID, C_FRAME)

    await server.connect()

    assert server.swApp is machine.apps[C_PID]


async def test_auto_with_every_solidworks_taken_binds_nothing(
    server: PyWin32Adapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, "auto")
    _other_server(tmp_path, 22, A_PID)
    _other_server(tmp_path, 33, B_PID)

    with pytest.raises(SolidWorksMCPError):
        await server.connect()

    problem = str(server.connection_problem())
    assert "SolidWorks 43888: MCP server 22; SolidWorks 51200: MCP server 33" in problem
    assert _unavailable(problem)
    assert _recorded(tmp_path) is None
    assert server.is_application_running() is False


async def test_auto_with_no_solidworks_running_binds_nothing(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, "auto")
    machine.exit(A_PID)
    machine.exit(B_PID)

    with pytest.raises(SolidWorksMCPError):
        await server.connect()

    assert "and none is" in str(server.connection_problem())
    assert machine.active_calls == 0


async def test_auto_lets_go_of_a_solidworks_it_could_not_bind(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "auto")
    _other_server(tmp_path, 22, B_PID)
    machine.rot.objects.clear()  # A is closing: its entry no longer binds

    with pytest.raises(SolidWorksMCPError, match="could not be bound"):
        await server.connect()

    assert _recorded(tmp_path) is None
    assert _unavailable(server.connection_problem())


async def test_a_hot_reloaded_server_keeps_its_solidworks(
    machine: _Machine,
    tmp_path: Path,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The relay starts the new server while the old one still holds A."""
    monkeypatch.setenv(ENV, "auto")
    _other_server(tmp_path, 22, A_PID, relay=7)
    new = _server(machine, tmp_path, 33, relay=7)

    await new.connect()

    assert new.swApp is machine.apps[A_PID]  # not B, though B started last


async def test_a_failure_after_binding_lets_the_solidworks_go(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "auto")
    machine.apps[B_PID].revision = None  # the one it takes never answers

    with pytest.raises(SolidWorksMCPError, match="did not become ready"):
        await server.connect()

    assert _recorded(tmp_path) is None
    assert server.connection_problem() is None  # not the setting's doing


# ---- staying on it --------------------------------------------------------------


async def test_a_pinned_server_whose_solidworks_exits_binds_no_other(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, str(B_PID))
    await server.connect()
    bound = server.swApp
    machine.exit(B_PID)
    machine.start(C_PID, C_FRAME)

    first = server._handle_com_operation("add_line", _never_run)
    second = server._handle_com_operation("add_line", _never_run)

    for result in (first, second):
        assert _unavailable(result.error)
        assert "stays on SolidWorks process 51200" in str(result.error)
        assert "SOLIDWORKS_MCP_SOLIDWORKS_PID=51200" in str(result.error)
    assert server.swApp is bound
    assert server._solidworks_lost is True
    assert machine.apps[A_PID].toggles == machine.apps[C_PID].toggles == []
    assert machine.active_calls == 0


async def test_an_auto_server_whose_solidworks_exits_binds_no_other(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "auto")
    _other_server(tmp_path, 22, B_PID)
    await server.connect()  # takes A
    machine.exit(A_PID)
    machine.start(C_PID, C_FRAME)  # free, but not the one it took

    result = server._handle_com_operation("add_line", _never_run)

    assert _unavailable(result.error)
    assert "stays on SolidWorks process 43888" in str(result.error)
    assert "reload_mcp_server" in str(result.error)
    assert machine.apps[C_PID].toggles == []
    assert machine.active_calls == 0


async def test_a_new_window_of_the_same_solidworks_runs_the_call(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, str(B_PID))
    await server.connect()
    machine.user32.remove(B_FRAME)
    machine.user32.add(B_NEW_FRAME, B_PID, title="SOLIDWORKS")
    machine.apps[B_PID].hwnd = B_NEW_FRAME

    result = server._handle_com_operation("add_line", lambda: "line")

    assert result.data == "line"
    assert server._window is not None and server._window.hwnd == B_NEW_FRAME


async def test_a_bound_solidworks_closing_slowly_is_retried_then_gone(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, str(B_PID))
    await server.connect()
    machine.user32.remove(B_FRAME)  # its window is gone, its ROT entry not yet
    machine.apps[B_PID].revision = RuntimeError("closing")

    closing = server._handle_com_operation("add_line", _never_run)
    machine.exit(B_PID)
    gone = server._handle_com_operation("add_line", _never_run)

    assert "not answering yet" in str(closing.error)
    assert "stays on SolidWorks process 51200" in str(gone.error)


async def test_a_reply_that_never_reached_solidworks_names_its_exit(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``get_model_info`` with no document open makes no COM call (live, 2026-12-19).

    Its "No active model" would send the agent to open a document; the tool
    boundary puts this reason in its place.
    """
    monkeypatch.setenv(ENV, str(B_PID))
    await server.connect()
    assert server.connection_problem() is None  # B still runs

    machine.exit(B_PID)
    machine.start(C_PID, C_FRAME)
    problem = server.connection_problem()

    assert _unavailable(problem)
    assert "has exited" in str(problem)
    assert "stays on SolidWorks process 51200" in str(problem)
    assert machine.apps[C_PID].toggles == []
    assert machine.active_calls == 0


async def test_a_shared_server_leaves_an_exit_to_its_next_call(
    server: PyWin32Adapter, machine: _Machine
) -> None:
    await server.connect()  # unset: whatever GetActiveObject finds (A)
    machine.exit(A_PID)

    assert server.connection_problem() is None


async def test_unset_shares_and_records_what_it_bound(
    server: PyWin32Adapter, machine: _Machine, tmp_path: Path
) -> None:
    """The old behaviour, now with the session file written at connect."""
    await server.connect()

    assert server.swApp is machine.apps[A_PID]
    assert (server._sw_process_id, server._chosen_pid) == (A_PID, 0)
    assert _recorded(tmp_path) == A_PID

    machine.exit(A_PID)
    machine.active = machine.start(C_PID, C_FRAME)
    result = server._handle_com_operation("add_line", _never_run)

    assert "has reconnected" in str(result.error)
    assert server.swApp is machine.apps[C_PID]
    assert _recorded(tmp_path) == C_PID


# ---- is it running? ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "running"),
    [
        (None, True),
        (str(B_PID), True),
        (str(C_PID), False),
        ("auto", True),
        ("x", False),
    ],
)
def test_whether_the_setting_s_solidworks_runs(
    server: PyWin32Adapter,
    machine: _Machine,
    monkeypatch: pytest.MonkeyPatch,
    setting: str | None,
    running: bool,
) -> None:
    if setting is not None:
        monkeypatch.setenv(ENV, setting)

    assert server.is_application_running() is running
    assert machine.rot.bound == []  # read, never bound
    assert machine.active_calls == (1 if setting is None else 0)


def test_unset_and_nothing_running_is_not_running(
    server: PyWin32Adapter, machine: _Machine
) -> None:
    machine.active = None

    assert server.is_application_running() is False


def test_the_rot_is_read_through_pythoncom_by_default(
    server: PyWin32Adapter,
) -> None:
    server._processes = None

    processes = server._solidworks_processes()

    assert processes._com is pywin32_adapter.pythoncom
    assert processes.register is server._sessions


# ---- a SolidWorks without an entry of its own (COM pitfall #68) --------------


def _only_the_shared_entry(machine: _Machine, *, second: bool = False) -> None:
    """A runs with only the shared entry (started from the launcher, 2026-12-19).

    With ``second``, B runs too with no entry at all: started beside A, it got
    none while A ran (2026-12-15).
    """
    machine.exit(A_PID)
    machine.exit(B_PID)
    machine.start(A_PID, A_FRAME, own_entry=False, shared=True)
    if second:
        machine.start(B_PID, B_FRAME, own_entry=False)


async def test_a_process_id_is_reached_through_the_shared_entry(
    server: PyWin32Adapter,
    machine: _Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _only_the_shared_entry(machine)
    monkeypatch.setenv(ENV, str(A_PID))

    await server.connect()

    assert server.swApp is machine.apps[A_PID]
    assert server._sw_process_id == A_PID
    assert _recorded(tmp_path) == A_PID
    assert machine.active_calls == 0


async def test_one_the_shared_entry_does_not_lead_to_is_refused_at_once(
    server: PyWin32Adapter,
    machine: _Machine,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _only_the_shared_entry(machine, second=True)
    monkeypatch.setenv(ENV, str(B_PID))

    with pytest.raises(SolidWorksMCPError):
        await server.connect()

    problem = str(server.connection_problem())
    assert "SolidWorks 51200 runs but can't be reached" in problem
    assert "belongs to SolidWorks 43888" in problem
    assert _unavailable(problem)
    assert sleeps == []  # no point waiting while A holds the entry
    assert machine.apps[A_PID].toggles == []  # A was only asked its process id


async def test_auto_takes_what_it_can_reach_and_names_what_it_cannot(
    machine: _Machine,
    tmp_path: Path,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _only_the_shared_entry(machine, second=True)
    monkeypatch.setenv(ENV, "auto")
    first, second = _server(machine, tmp_path, 11), _server(machine, tmp_path, 22)

    await first.connect()
    with pytest.raises(SolidWorksMCPError):
        await second.connect()

    assert first.swApp is machine.apps[A_PID]  # B started last, but is out of reach
    problem = str(second.connection_problem())
    assert "SolidWorks 43888: MCP server 11" in problem
    assert "SolidWorks 51200 runs but can't be reached" in problem
    assert machine.apps[B_PID].toggles == []


async def test_a_server_bound_through_the_shared_entry_stays_on_it(
    server: PyWin32Adapter, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_the_shared_entry(machine)
    monkeypatch.setenv(ENV, "auto")
    await server.connect()
    # A new window, same process: found again through the shared entry.
    machine.user32.remove(A_FRAME)
    machine.user32.add(B_NEW_FRAME, A_PID, title="SOLIDWORKS")
    machine.apps[A_PID].hwnd = B_NEW_FRAME
    assert server._handle_com_operation("add_line", lambda: "line").data == "line"

    machine.exit(A_PID)
    machine.start(B_PID, B_FRAME, own_entry=False, shared=True)  # B takes the entry
    result = server._handle_com_operation("add_line", _never_run)

    assert "stays on SolidWorks process 43888" in str(result.error)
    assert machine.apps[B_PID].toggles == []


@pytest.mark.parametrize("setting", [str(B_PID), "auto"])
def test_one_that_might_hold_the_shared_entry_counts_as_running(
    server: PyWin32Adapter,
    machine: _Machine,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
) -> None:
    """The background connect then finds out; nothing is bound to ask."""
    _only_the_shared_entry(machine, second=True)
    monkeypatch.setenv(ENV, setting)

    assert server.is_application_running() is True
    assert machine.rot.bound == []
