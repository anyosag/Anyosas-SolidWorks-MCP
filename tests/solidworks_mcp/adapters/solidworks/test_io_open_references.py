"""``open_model`` checks a file's references first when asked (GlauCO session).

References on a network share that didn't answer stalled each open about
220 s; with ``missing_references`` the adapter reads the saved references
and asks each host before SolidWorks opens anything.
``reference_check`` itself is tested in ``test_reference_check.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import reference_check
from solidworks_mcp.adapters.solidworks.io import SolidWorksIOMixin
from solidworks_mcp.utils import share_hosts

from .fake_documents import FakeApp, FakeDocument, Harness


class _Harness(Harness):
    constants = {"swDocPART": 1, "swDocASSEMBLY": 2, "swDocDRAWING": 3}


def _io(adapter: Any) -> SolidWorksIOMixin:
    mixin = SolidWorksIOMixin()
    mixin._adapter = lambda _self: adapter  # type: ignore[method-assign]
    return mixin


class _App(FakeApp):
    """A SolidWorks that counts dependency reads."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    def GetDocumentDependencies2(self, path: str, *args: Any) -> Any:  # noqa: N802
        self.reads.append(path)
        if path in self.unreadable_paths:
            raise RuntimeError("not a SolidWorks file")
        return super().GetDocumentDependencies2(path, *args)

    unreadable_paths: set[str] = set()


@pytest.fixture(autouse=True)
def _network(monkeypatch: pytest.MonkeyPatch) -> None:
    share_hosts.forget()
    monkeypatch.setattr(share_hosts, "_connection", lambda _drive: None)
    monkeypatch.setattr(share_hosts, "_answers", lambda host, _s: host != "oldsrv")


def _box(tmp_path: Path, refs: list[str]) -> tuple[_App, str]:
    app = _App()
    path = str(tmp_path / "Box.SLDASM")
    Path(path).write_bytes(b"sw")
    app.dependencies[path] = refs
    app.on_open[path] = FakeDocument(app, "Box.SLDASM", path, 2)
    return app, path


async def test_without_a_choice_nothing_is_checked(tmp_path: Path) -> None:
    app, path = _box(tmp_path, [r"\\OldSrv\cad\Base.SLDPRT"])

    opened = await _io(_Harness(app)).open_model(path)

    assert opened.is_success, opened.error
    assert app.reads == []
    assert opened.metadata is None


async def test_a_file_with_nothing_missing_opens_with_its_check(tmp_path: Path) -> None:
    lid = tmp_path / "Lid.SLDPRT"
    lid.write_bytes(b"sw")
    app, path = _box(tmp_path, [str(lid)])

    opened = await _io(_Harness(app)).open_model(path, missing_references="ask")

    assert opened.is_success, opened.error
    found = opened.metadata["reference_check"]
    assert found["references"] == 1
    assert found["missing"] == [] and found["unreachable"] == []
    assert app.opened == [(path, 1)]


async def test_an_open_that_would_wait_on_a_dead_host_is_refused(
    tmp_path: Path,
) -> None:
    app, path = _box(tmp_path, [r"\\OldSrv\cad\Base.SLDPRT"])
    harness = _Harness(app)

    refused = await _io(harness).open_model(path, missing_references="ask")
    searched = await _io(harness).open_model_read_only(
        path, missing_references="search"
    )

    assert refused.is_error
    assert "didn't answer within 2 s" in (refused.error or "")
    assert refused.data["reference_check"]["unreachable_hosts"] == ["oldsrv"]
    # Asked to search, SolidWorks opens it as before (read-only: options 3).
    assert searched.is_success, searched.error
    assert app.opened == [(path, 3)]
    assert searched.metadata["reference_check"]["unreachable"][0]["host"] == "oldsrv"


async def test_a_file_on_a_dead_host_is_refused_before_anything(
    tmp_path: Path,
) -> None:
    app = _App()

    refused = await _io(_Harness(app)).open_model(
        r"\\OldSrv\cad\Box.SLDASM", missing_references="skip"
    )

    assert refused.is_error
    assert "didn't answer within" in (refused.error or "")
    assert app.reads == [] and app.opened == []


async def test_skip_opens_without_the_missing_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, path = _box(tmp_path, [str(tmp_path / "old" / "Gone.SLDPRT")])
    calls: list[tuple[Any, ...]] = []

    def skipping(
        adapter: Any, at: str, kind: int, read_only: bool, found: Any, plain: Any
    ):
        calls.append((at, kind, read_only, [e["path"] for e in found["missing"]]))
        return plain(), {"mode": "large_design_review", "not_loaded": []}

    monkeypatch.setattr(reference_check, "open_skipping", skipping)

    opened = await _io(_Harness(app)).open_model(path, missing_references="skip")
    nothing_missing = _box(tmp_path, [])
    clean = await _io(_Harness(nothing_missing[0])).open_model(
        nothing_missing[1], missing_references="skip"
    )

    assert opened.is_success, opened.error
    assert calls == [(path, 2, False, [str(tmp_path / "old" / "Gone.SLDPRT")])]
    assert opened.metadata["reference_check"]["skipped"]["mode"] == (
        "large_design_review"
    )
    # Nothing missing: opened as usual, nothing skipped.
    assert clean.is_success
    assert "skipped" not in clean.metadata["reference_check"]


async def test_a_file_whose_references_cannot_be_read_opens_as_before(
    tmp_path: Path,
) -> None:
    app, path = _box(tmp_path, [])
    app.unreadable_paths = {path}

    opened = await _io(_Harness(app)).open_model(path, missing_references="ask")

    assert opened.is_success, opened.error
    assert opened.metadata is None
    assert app.opened == [(path, 1)]
