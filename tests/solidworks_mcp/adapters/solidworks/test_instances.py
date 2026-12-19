"""Choosing a SolidWorks: the setting, the ROT entries, and a free one for ``auto``.

The running object table, the process list and the SolidWorks objects are
faked (``fake_rot.py``); no SolidWorks is bound.

Live findings the cases follow (COM pitfall #66): a SolidWorks may have an
entry of its own (``SolidWorks_PID_<pid>``), the shared ``SldWorks.Application``
entry, both, or neither. One started from the 3DEXPERIENCE launcher had only
the shared one (2026-12-19); a second one started beside a first had none
until the first closed (2026-12-15).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import instances
from solidworks_mcp.adapters.solidworks.instances import (
    AUTO,
    KNOWN_CLSID,
    PINNED,
    SHARED,
    Census,
    InstanceChoice,
    InstanceUnavailable,
    SolidWorksProcesses,
    exited_message,
    instance_choice,
    listed_solidworks,
    no_free_message,
    pick_free,
    pinned_message,
    shared_entry_names,
    solidworks_pid,
)
from solidworks_mcp.adapters.solidworks.sessions import SessionRegister
from solidworks_mcp.tools.error_classifier import ErrorClassifier

from .fake_rot import SHARED_NAME, FakeCom

SW_A, SW_B = 43888, 51200
STARTED = {SW_A: 100, SW_B: 200}


def _unavailable(message: str) -> bool:
    return ErrorClassifier().classify(message).error_type == "solidworks_unavailable"


# ---- the setting -----------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_shares_the_solidworks_get_active_object_finds(value: str | None) -> None:
    env = {} if value is None else {instances.ENV: value}

    choice = instance_choice(env)

    assert choice == InstanceChoice(SHARED, 0)
    assert choice.shared
    assert choice.setting() == "SOLIDWORKS_MCP_SOLIDWORKS_PID unset"


@pytest.mark.parametrize("value", ["auto", " AUTO ", "Auto"])
def test_auto_takes_a_free_one(value: str) -> None:
    choice = instance_choice({instances.ENV: value})

    assert choice == InstanceChoice(AUTO, 0)
    assert not choice.shared
    assert choice.setting() == "SOLIDWORKS_MCP_SOLIDWORKS_PID=auto"


def test_a_process_id_pins_that_solidworks() -> None:
    choice = instance_choice({instances.ENV: " 43888 "})

    assert choice == InstanceChoice(PINNED, SW_A)
    assert choice.setting() == "SOLIDWORKS_MCP_SOLIDWORKS_PID=43888"


@pytest.mark.parametrize("value", ["sldworks", "0", "-5", "12.5", "٤٣٨٨٨", "1 2"])
def test_anything_else_binds_nothing(value: str) -> None:
    with pytest.raises(InstanceUnavailable) as raised:
        instance_choice({instances.ENV: value})

    message = str(raised.value)
    assert f"SOLIDWORKS_MCP_SOLIDWORKS_PID is {value.strip()!r}" in message
    assert _unavailable(message)


def test_the_process_environment_is_read_when_none_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(instances.ENV, "auto")

    assert instance_choice().mode == AUTO


# ---- the ROT entries --------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "pid"),
    [
        ("SolidWorks_PID_43888", SW_A),
        ("!SolidWorks_PID_7", 7),
        (" solidworks_pid_7 ", 7),
        ("SolidWorks_PID_", 0),
        ("SolidWorks_PID_12x", 0),
        ("!{00000000-0000-0000-0000-000000000000}", 0),
        ("C:\\work\\bracket.SLDPRT", 0),
    ],
)
def test_a_solidworks_entry_is_named_by_its_process(name: str, pid: int) -> None:
    assert solidworks_pid(name) == pid


def test_the_shared_entry_is_named_by_solidworks_class() -> None:
    def unregistered(_prog_id: str) -> str:
        raise OSError("SldWorks.Application is not registered")

    assert shared_entry_names(lambda _p: "{abc}") == {"!" + KNOWN_CLSID, "!{ABC}"}
    assert shared_entry_names(unregistered) == {"!" + KNOWN_CLSID}
    # The registry's, where SolidWorks is installed (the same CLSID on 2026).
    assert "!" + KNOWN_CLSID in shared_entry_names()


class _App:
    """A SolidWorks application object: its process id, or what asking raises."""

    def __init__(self, pid: int, error: Exception | None = None) -> None:
        self.pid, self.error = pid, error


def _identify(app: _App) -> int:
    if app.error is not None:
        raise app.error
    return app.pid


def _register(directory: Path, pid: int = 11, relay: int = 0) -> SessionRegister:
    return SessionRegister(directory, pid=pid, alive=lambda _p: True, relay=relay)


def _processes(
    com: FakeCom,
    register: SessionRegister,
    running: frozenset[int] = frozenset(STARTED),
    listable: bool = True,
    identify: Any = _identify,
) -> SolidWorksProcesses:
    """Over the fake ROT, with ``running`` the SLDWORKS.exe processes."""
    return SolidWorksProcesses(
        com,
        register,
        alive=lambda pid: pid in running,
        started=STARTED.get,
        listed=lambda: set(running) if listable else None,
        identify=identify,
        shared_names=frozenset({SHARED_NAME}),
    )


def test_the_entries_are_sorted_into_their_own_and_the_shared_one(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.add("!{F00D}")
    com.add("unnameable", RuntimeError("access denied"))
    first = com.register(SW_A, _App(SW_A))
    com.register(SW_A, _App(SW_A), name="!SolidWorks_PID_43888")
    second = com.register(SW_B, _App(SW_B))
    shared = com.register_shared(_App(SW_A))

    named, found = _processes(com, _register(tmp_path)).entries()

    assert named == {SW_A: first, SW_B: second}
    assert found == [shared]
    assert com.bound == []  # names only


def test_with_every_solidworks_named_the_shared_entry_is_left_alone(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.register(SW_A, _App(SW_A))
    com.register(SW_B, _App(SW_B))
    com.register_shared(_App(SW_A))

    census = _processes(com, _register(tmp_path)).census()

    assert census.reachable == {SW_A, SW_B}
    assert census.unreachable == set()
    assert (census.probed, census.holder) == (False, 0)
    assert com.bound == []


def test_a_solidworks_with_only_the_shared_entry_is_reached_through_it(
    tmp_path: Path,
) -> None:
    """The 2026-12-19 case: one SolidWorks from the launcher, no entry of its own."""
    com = FakeCom()
    app = _App(SW_A)
    com.register_shared(app)

    processes = _processes(com, _register(tmp_path), running=frozenset({SW_A}))
    census = processes.census()

    assert (census.holder, census.holder_app) == (SW_A, app)
    assert census.reachable == {SW_A}
    assert processes.find(SW_A) is app
    assert com.bound == [SHARED_NAME, SHARED_NAME]  # asked once per census


def test_a_second_solidworks_with_no_entry_cannot_be_reached(tmp_path: Path) -> None:
    """The 2026-12-15 case: B started beside A got no entry while A ran."""
    com = FakeCom()
    com.register(SW_A, _App(SW_A))
    com.register_shared(_App(SW_A))

    processes = _processes(com, _register(tmp_path))
    census = processes.census()

    assert census.holder == SW_A
    assert census.reachable == {SW_A}
    assert census.unreachable == {SW_B}
    assert processes.find(SW_B) is None


def test_before_asking_any_unnamed_solidworks_might_hold_the_shared_entry(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.register_shared(_App(SW_A))
    with_shared = _processes(com, _register(tmp_path)).census(probe=False)
    without = _processes(FakeCom(), _register(tmp_path)).census(probe=False)

    assert with_shared.reachable == {SW_A, SW_B}
    assert with_shared.unreachable == set()
    assert without.reachable == set()
    assert without.unreachable == {SW_A, SW_B}
    assert com.bound == []


@pytest.mark.parametrize(
    "app",
    [_App(SW_A, RuntimeError("busy")), _App(0), None],
    ids=["asking-fails", "no-process-id", "entry-gone"],
)
def test_a_shared_entry_that_does_not_answer_reaches_nothing(
    tmp_path: Path, app: _App | None
) -> None:
    com = FakeCom()
    moniker = com.register_shared(app)
    if app is None:
        del com.objects[moniker]

    census = _processes(com, _register(tmp_path)).census()

    assert census.probed and census.holder == 0
    assert census.reachable == set()
    assert "the shared SldWorks.Application entry didn't say which" in (
        instances.unreachable_note(census)
    )


def test_without_a_way_to_identify_it_the_shared_entry_is_not_asked(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.register_shared(_App(SW_A))

    census = _processes(com, _register(tmp_path), identify=None).census()

    assert census.probed and census.holder == 0
    assert com.bound == []


def test_when_the_processes_cannot_be_listed_the_shared_entry_is_asked(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.register(SW_B, _App(SW_B))
    com.register_shared(_App(SW_A))

    census = _processes(com, _register(tmp_path), listable=False).census()

    assert census.listed is None
    assert census.holder == SW_A
    assert census.reachable == {SW_A, SW_B}
    assert census.unreachable == set()  # unknown, so none named


def test_finding_one_process_asks_only_when_that_one_needs_it(tmp_path: Path) -> None:
    com = FakeCom()
    named = _App(SW_B)
    com.register(SW_B, named)
    com.register_shared(_App(SW_A))
    processes = _processes(com, _register(tmp_path))

    assert processes.find(SW_B) is named
    assert processes.find(1234) is None  # not a SolidWorks: nothing asked
    assert com.bound == ["SolidWorks_PID_51200"]
    assert processes.find(SW_A) is com.objects[com.entries[-1]]
    assert com.bound[-1] == SHARED_NAME


def test_an_entry_gone_by_the_time_it_is_bound_raises(tmp_path: Path) -> None:
    com = FakeCom()
    moniker = com.register(SW_A, _App(SW_A))
    del com.objects[moniker]

    with pytest.raises(RuntimeError):
        _processes(com, _register(tmp_path)).find(SW_A)


# ---- the processes ------------------------------------------------------------


class _Toolhelp:
    """A ``kernel32`` with the toolhelp snapshot calls."""

    def __init__(self, processes: dict[int, str], snapshot: int | None = 7) -> None:
        self.processes = processes
        self.snapshot = snapshot
        self.closed: list[int] = []
        self._left: list[tuple[int, str]] = []

    def CreateToolhelp32Snapshot(self, flags: int, pid: int) -> int | None:  # noqa: N802
        assert (flags, pid) == (2, 0)
        return self.snapshot

    def Process32FirstW(self, snapshot: int, entry: Any) -> int:  # noqa: N802
        assert entry._obj.dwSize > 0
        self._left = list(self.processes.items())
        return self._next(entry)

    def Process32NextW(self, snapshot: int, entry: Any) -> int:  # noqa: N802
        return self._next(entry)

    def _next(self, entry: Any) -> int:
        if not self._left:
            return 0
        pid, name = self._left.pop(0)
        entry._obj.th32ProcessID = pid
        entry._obj.szExeFile = name
        return 1

    def CloseHandle(self, handle: int) -> int:  # noqa: N802
        self.closed.append(handle)
        return 1


def test_the_solidworks_processes_are_listed_from_win32() -> None:
    kernel32 = _Toolhelp({1: "SLDWORKS.exe", 2: "explorer.exe", 3: "sldworks.EXE"})

    assert listed_solidworks(kernel32, platform="win32") == {1, 3}
    assert kernel32.closed == [7]


@pytest.mark.parametrize("snapshot", [None, 0, instances._INVALID_HANDLE])
def test_a_snapshot_that_fails_lists_nothing(snapshot: int | None) -> None:
    kernel32 = _Toolhelp({1: "SLDWORKS.exe"}, snapshot=snapshot)

    assert listed_solidworks(kernel32, platform="win32") is None
    assert kernel32.closed == []


def test_processes_are_not_listed_off_windows() -> None:
    assert listed_solidworks(platform="linux") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 toolhelp")
def test_this_machine_s_processes_can_be_listed() -> None:
    assert isinstance(listed_solidworks(), set)


# ---- picking a free one ----------------------------------------------------


def test_the_free_one_started_last_is_picked() -> None:
    """The one just started for the agent, not the one the user works in."""
    started = {1: 500, 2: 100, 3: 300}

    assert pick_free([1, 2, 3], {}, started=started.get) == 1
    assert pick_free([1, 2, 3], {1: [22]}, started=started.get) == 3


def test_one_whose_start_is_unknown_comes_last_then_by_process_id() -> None:
    started = {9: 500, 7: 100}

    assert pick_free([7, 8, 9], {}, started=started.get) == 9
    assert pick_free([7, 8], {}, started=started.get) == 7  # known beats unknown
    assert pick_free([8, 7], {}) == 7


def test_nothing_running_or_nothing_free_picks_none() -> None:
    assert pick_free([], {}) == 0
    assert pick_free([1, 2], {1: [22], 2: [33]}) == 0


def test_the_solidworks_a_predecessor_had_is_kept_while_it_runs() -> None:
    assert pick_free([1, 2], {1: [22]}, inherited=1) == 1
    assert pick_free([2], {}, inherited=1) == 2


def test_two_servers_take_two_solidworks(tmp_path: Path) -> None:
    com = FakeCom()
    com.register(SW_A, _App(SW_A))
    com.register(SW_B, _App(SW_B))

    first = _processes(com, _register(tmp_path, 11)).claim_free()
    second = _processes(com, _register(tmp_path, 22)).claim_free()

    assert (first, second) == (SW_B, SW_A)  # the one started last goes first
    assert _register(tmp_path, 33).claims() == {SW_B: [11], SW_A: [22]}
    assert not (tmp_path / "choosing.lock").exists()


def test_auto_takes_a_solidworks_reached_only_through_the_shared_entry(
    tmp_path: Path,
) -> None:
    com = FakeCom()
    com.register_shared(_App(SW_A))
    processes = _processes(com, _register(tmp_path), running=frozenset({SW_A}))

    assert processes.claim_free() == SW_A


def test_a_third_server_finds_none_free(tmp_path: Path) -> None:
    com = FakeCom()
    com.register(SW_A, _App(SW_A))
    com.register(SW_B, _App(SW_B))
    _register(tmp_path, 11).record(SW_A, None)
    _register(tmp_path, 22).record(SW_B, None)
    third = _processes(com, _register(tmp_path, 33))

    assert third.free() == 0
    with pytest.raises(InstanceUnavailable) as raised:
        third.claim_free()

    message = str(raised.value)
    assert "SolidWorks 43888: MCP server 11; SolidWorks 51200: MCP server 22" in message
    assert _unavailable(message)
    assert not (tmp_path / "33.json").exists()  # nothing claimed
    assert not (tmp_path / "choosing.lock").exists()


def test_a_hot_reload_keeps_the_old_server_s_solidworks(tmp_path: Path) -> None:
    """The relay starts the new server while the old one still holds A.

    B is free and started last: any other server would take B.
    """
    com = FakeCom()
    com.register(SW_A, _App(SW_A))
    com.register(SW_B, _App(SW_B))
    _register(tmp_path, 22, relay=7).record(SW_A, ("", "Part1"))

    new = _processes(com, _register(tmp_path, 33, relay=7))
    stranger = _processes(com, _register(tmp_path, 44, relay=8))

    assert stranger.free() == SW_B
    assert new.free() == SW_A
    assert new.claim_free() == SW_A


# ---- messages ---------------------------------------------------------------


def test_no_free_solidworks_says_why() -> None:
    entry = object()
    none = no_free_message(Census(set(), {}, []), {})
    lost = no_free_message(Census({1}, {}, [], probed=True), {})
    busy = no_free_message(
        Census({1, 2, 3}, {1: entry, 2: entry}, [entry], probed=True, holder=1),
        {1: [33, 22], 2: [44], 9: [55]},
    )

    assert "binds a SolidWorks that is already running, and none is" in none
    assert "found no SolidWorks it can bind. SolidWorks 1 runs but can't" in lost
    assert "no SolidWorks holds the shared SldWorks.Application entry" in lost
    assert "(SolidWorks 1: MCP server 22, 33; SolidWorks 2: MCP server 44)" in busy
    assert "SolidWorks 3 runs but can't be reached" in busy
    assert "the shared SldWorks.Application entry belongs to SolidWorks 1" in busy
    assert all(_unavailable(m) for m in (none, lost, busy))


def test_a_pinned_solidworks_that_cannot_be_bound_says_why() -> None:
    entry = object()
    nothing = Census(set(), {}, [])
    gone = pinned_message(7, Census({SW_A}, {SW_B: entry}, []), alive=False)
    no_list = pinned_message(7, Census(None, {}, []), alive=False)
    not_solidworks = pinned_message(7, Census({SW_A}, {}, []), alive=True)
    held = pinned_message(
        7, Census({7, SW_A}, {}, [entry], probed=True, holder=SW_A), alive=True
    )
    starting = pinned_message(7, Census({7}, {}, []), alive=True)

    assert "SolidWorks running now: process 43888, 51200." in gone
    assert "No SolidWorks is running now." in no_list
    assert "process 7 isn't SolidWorks (SLDWORKS.exe)" in not_solidworks
    assert "SolidWorks 7 runs but can't be reached" in held
    assert "belongs to SolidWorks 43888" in held
    assert "Close SolidWorks 43888 and 7 should take it over" in held
    assert "may still be starting" in starting
    assert "no SolidWorks holds the shared" in starting
    assert "No SolidWorks is running now." in pinned_message(7, nothing, False)
    for message in (gone, no_list, not_solidworks, held, starting):
        assert _unavailable(message)


def test_an_exited_solidworks_is_not_replaced() -> None:
    gone = "The SolidWorks this server was connected to has exited (it was closed or crashed), so add_line was not run"

    pinned = exited_message(gone, InstanceChoice(PINNED, 7), 7)
    automatic = exited_message(gone, InstanceChoice(AUTO), 9)

    assert "stays on SolidWorks process 7 (SOLIDWORKS_MCP_SOLIDWORKS_PID=7)" in pinned
    assert "set SOLIDWORKS_MCP_SOLIDWORKS_PID to the process id" in pinned
    assert "(SOLIDWORKS_MCP_SOLIDWORKS_PID=auto)" in automatic
    assert "reload_mcp_server" in automatic
    for message in (pinned, automatic):
        assert _unavailable(message)
        assert "has reconnected" not in message
