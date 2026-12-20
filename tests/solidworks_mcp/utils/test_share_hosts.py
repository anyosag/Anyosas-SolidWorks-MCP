"""The host a path is on, and whether it answers, without touching the file."""

from __future__ import annotations

import ctypes
import socket
import sys
import threading
import time
from typing import Any

import pytest

from solidworks_mcp.utils import share_hosts

#: The real functions: ``tests/conftest.py`` stands both in for every test.
_CONNECTION = share_hosts._connection
_ANSWERS = share_hosts._answers


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Any:
    share_hosts.forget()
    monkeypatch.delenv(share_hosts.TIMEOUT_ENV, raising=False)
    yield
    share_hosts.forget()


@pytest.mark.parametrize(
    ("path", "host"),
    [
        (r"\\GlauCO-Srv\cad\Lid.SLDPRT", "glauco-srv"),
        ("//192.0.2.1/share/Base.SLDPRT", "192.0.2.1"),
        (r"\\?\UNC\srv\cad\a.sldprt", "srv"),
        (r"\\?\C:\work\a.sldprt", None),
        (r"\\.\C:\work\a.sldprt", None),
        (r"\\srv@SSL@443\DavWWWRoot\a.sldprt", None),
        ("\\\\", None),
        ("relative\\a.sldprt", None),
        ("", None),
    ],
)
def test_the_host_of_a_path(path: str, host: str | None) -> None:
    assert share_hosts.share_host(path) == host


def test_a_mapped_drive_is_its_shares_host(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def connection(drive: str) -> str | None:
        asked.append(drive)
        return {"Z:": r"\\Old-Server\Team", "Y:": "http://dav"}.get(drive)

    monkeypatch.setattr(share_hosts, "_connection", connection)

    assert share_hosts.share_host(r"z:\proj\Lid.SLDPRT") == "old-server"
    assert share_hosts.share_host(r"Z:\other.SLDPRT") == "old-server"
    assert share_hosts.share_host(r"C:\work\Lid.SLDPRT") is None
    assert share_hosts.share_host(r"Y:\web.SLDPRT") is None
    assert asked == ["Z:", "C:", "Y:"]  # each drive asked once


def test_the_drive_mapping_comes_from_wnetgetconnection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Mpr:
        def __init__(self, code: int, share: str) -> None:
            self.code, self.share = code, share

        def WNetGetConnectionW(self, drive: Any, buffer: Any, _size: Any) -> int:  # noqa: N802
            buffer.value = self.share
            return self.code

    monkeypatch.setattr(sys, "platform", "win32")
    for code, share, expected in [
        (0, r"\\srv\cad", r"\\srv\cad"),
        (1201, r"\\srv\cad", r"\\srv\cad"),  # remembered, not connected now
        (2250, "", None),  # not a network drive
        (0, "", None),
    ]:
        monkeypatch.setattr(
            ctypes, "WinDLL", lambda _name, m=_Mpr(code, share): m, raising=False
        )
        assert _CONNECTION("Z:") == expected

    monkeypatch.setattr(sys, "platform", "linux")
    assert _CONNECTION("Z:") is None


@pytest.mark.parametrize(
    ("raw", "seconds"), [("", 2.0), ("0.5", 0.5), ("0", 0.0), ("-3", 0.0), ("x", 2.0)]
)
def test_the_timeout_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, seconds: float
) -> None:
    monkeypatch.setenv(share_hosts.TIMEOUT_ENV, raw)

    assert share_hosts.timeout() == seconds


class _Connection:
    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


@pytest.mark.parametrize(
    ("outcome", "answers"),
    [
        (_Connection(), True),
        (ConnectionRefusedError(), True),
        (TimeoutError(), False),
        (socket.gaierror(11001, "getaddrinfo failed"), False),
        (OSError(10065, "no route to host"), False),
    ],
)
def test_a_host_answers_by_its_smb_port(
    monkeypatch: pytest.MonkeyPatch, outcome: Any, answers: bool
) -> None:
    calls: list[tuple[Any, float]] = []

    def connect(address: Any, timeout: float) -> Any:
        calls.append((address, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(socket, "create_connection", connect)

    assert _ANSWERS("srv", 1.5) is answers
    assert calls == [(("srv", 445), 1.5)]


def test_hosts_are_asked_together_and_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    ask_lock = threading.Lock()

    def answers(host: str, _seconds: float) -> bool:
        with ask_lock:
            asked.append(host)
        if host == "slow":
            time.sleep(1.0)  # a name lookup that hangs past the limit
        return host == "up"

    monkeypatch.setattr(share_hosts, "_answers", answers)

    started = time.monotonic()
    first = share_hosts.check_hosts(["up", "down", "slow", "up"], seconds=0.1)
    took = time.monotonic() - started
    again = share_hosts.check_hosts(["down", "up"], seconds=0.1)

    assert first == {"up": True, "down": False, "slow": False}
    assert took < 0.9
    assert again == {"down": False, "up": True}
    assert sorted(asked) == ["down", "slow", "up"]  # the second call asked nobody


def test_an_old_answer_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share_hosts, "_answers", lambda host, _s: True)
    share_hosts._cache["srv"] = (
        False,
        time.monotonic() - 2 * share_hosts.CACHE_SECONDS,
    )

    assert share_hosts.check_hosts(["srv"], seconds=0.1) == {"srv": True}


def test_with_the_test_off_every_host_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(share_hosts.TIMEOUT_ENV, "0")
    monkeypatch.setattr(share_hosts, "_answers", lambda *_a: pytest.fail("asked"))

    assert share_hosts.check_hosts(["a", "b"]) == {"a": True, "b": True}


def test_the_unreachable_paths_and_their_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share_hosts, "_answers", lambda host, _s: host == "live")

    found = share_hosts.unreachable(
        [r"\\live\cad\a.sldprt", r"\\dead\cad\b.sldprt", "C:/w/c.sldprt"], seconds=0.1
    )

    assert found == {r"\\dead\cad\b.sldprt": "dead"}
