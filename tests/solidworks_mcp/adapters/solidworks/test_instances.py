"""Choosing a SolidWorks: the setting, the ROT entries, and a free one for ``auto``.

The running object table is faked (``fake_rot.py``); no SolidWorks is bound.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from solidworks_mcp.adapters.solidworks import instances
from solidworks_mcp.adapters.solidworks.instances import (
    AUTO,
    PINNED,
    SHARED,
    InstanceChoice,
    InstanceUnavailable,
    SolidWorksProcesses,
    exited_message,
    instance_choice,
    no_free_message,
    pick_free,
    pinned_message,
    solidworks_pid,
)
from solidworks_mcp.adapters.solidworks.sessions import SessionRegister
from solidworks_mcp.tools.error_classifier import ErrorClassifier

from .fake_rot import FakeCom

SW_A, SW_B = 43888, 51200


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


def _register(directory: Path, pid: int = 11, relay: int = 0) -> SessionRegister:
    return SessionRegister(directory, pid=pid, alive=lambda _p: True, relay=relay)


def _processes(com: FakeCom, register: SessionRegister) -> SolidWorksProcesses:
    started = {SW_A: 100, SW_B: 200}
    return SolidWorksProcesses(
        com, register, alive=lambda pid: pid in started, started=started.get
    )


def test_every_registered_solidworks_is_listed(tmp_path: Path) -> None:
    com = FakeCom()
    com.add("!{F00D}")
    com.add("unnameable", RuntimeError("access denied"))
    first = com.register(SW_A, "app-1")
    com.register(SW_A, "app-1-again", name="!SolidWorks_PID_43888")
    com.register(SW_B, "app-2")

    running = _processes(com, _register(tmp_path)).running()

    assert running == {SW_A: first, SW_B: com.entries[-1]}


def test_binding_a_process_attaches_through_its_entry(tmp_path: Path) -> None:
    com = FakeCom()
    com.register(SW_A, "app-1")
    com.register(SW_B, "app-2")
    processes = _processes(com, _register(tmp_path))

    assert processes.bind(SW_B) == "app-2"
    assert processes.bind(1234) is None
    assert com.bound == ["SolidWorks_PID_51200"]


def test_an_entry_gone_by_the_time_it_is_bound_raises(tmp_path: Path) -> None:
    com = FakeCom()
    moniker = com.register(SW_A, "app-1")
    del com.objects[moniker]

    with pytest.raises(RuntimeError):
        _processes(com, _register(tmp_path)).bind(SW_A)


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
    com.register(SW_A, "app-1")
    com.register(SW_B, "app-2")

    first = _processes(com, _register(tmp_path, 11)).claim_free()
    second = _processes(com, _register(tmp_path, 22)).claim_free()

    assert (first, second) == (SW_B, SW_A)  # the one started last goes first
    assert _register(tmp_path, 33).claims() == {SW_B: [11], SW_A: [22]}
    assert not (tmp_path / "choosing.lock").exists()


def test_a_third_server_finds_none_free(tmp_path: Path) -> None:
    com = FakeCom()
    com.register(SW_A, "app-1")
    com.register(SW_B, "app-2")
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
    com.register(SW_A, "app-1")
    com.register(SW_B, "app-2")
    _register(tmp_path, 22, relay=7).record(SW_A, ("", "Part1"))

    new = _processes(com, _register(tmp_path, 33, relay=7))
    stranger = _processes(com, _register(tmp_path, 44, relay=8))

    assert stranger.free() == SW_B
    assert new.free() == SW_A
    assert new.claim_free() == SW_A


# ---- messages ---------------------------------------------------------------


def test_no_free_solidworks_says_why() -> None:
    none = no_free_message([], {})
    busy = no_free_message([2, 1], {1: [33, 22], 2: [44], 9: [55]})

    assert "binds a SolidWorks that is already running, and none is" in none
    assert (
        "(SolidWorks 1: MCP server 22, 33; SolidWorks 2: MCP server 44)" in busy
    )  # an exited SolidWorks' server isn't named
    assert all(_unavailable(m) for m in (none, busy))


def test_a_pinned_solidworks_that_cannot_be_bound_says_why() -> None:
    starting = pinned_message(7, [], alive=True)
    gone = pinned_message(7, [SW_A, SW_B], alive=False)
    nothing = pinned_message(7, [], alive=False)

    assert "process 7 runs but isn't a SolidWorks registered" in starting
    assert "SolidWorks running now: process 43888, 51200." in gone
    assert "No SolidWorks is running now." in nothing
    assert all(_unavailable(m) for m in (starting, gone, nothing))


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
