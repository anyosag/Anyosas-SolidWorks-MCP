"""open_model checks a file's references first (GlauCO session, 2026-12-19).

References on an unreachable share stalled each open about 220 s, and an
assembly with two missing parts took 870 s. Now an open SolidWorks would
wait on such a host for is refused at once unless ``missing_references``
says ``skip`` or ``search``, and the reply says what is missing.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.modeling import _references_reply, register_modeling_tools

BOX = "C:/work/Box.SLDASM"
BASE = {
    "name": "Base",
    "path": r"\\OldSrv\cad\Base.SLDPRT",
    "referenced_by": BOX,
    "host": "oldsrv",
}
GONE = {"name": "Gone", "path": "C:/old/Gone.SLDPRT", "referenced_by": BOX}


@pytest.fixture
async def tools() -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({"mock_model_delay": 0})
    await adapter.connect()
    mcp = FastMCP("references")
    await register_modeling_tools(mcp, adapter, {})
    return adapter, {t.name: t.fn for t in await mcp.list_tools()}


async def test_an_open_that_would_wait_on_a_dead_host_is_refused(
    tools: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, by_name = tools
    adapter._reference_checks[BOX] = {
        "references": 3,
        "unreachable": [BASE],
        "unreachable_hosts": ["oldsrv"],
    }

    reply = await by_name["open_model"]({"file_path": BOX})

    assert reply["status"] == "error"
    assert reply["error_type"] == "host_unreachable"
    assert "missing_references 'skip'" in reply["hint"]
    assert reply["data"]["reference_check"]["unreachable"] == [BASE]
    assert adapter._current_model is None  # nothing opened


async def test_skip_opens_it_and_names_what_was_not_loaded(
    tools: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, by_name = tools
    adapter._reference_checks[BOX] = {
        "references": 3,
        "missing": [GONE],
        "unreachable": [BASE],
        "unreachable_hosts": ["oldsrv"],
    }

    reply = await by_name["open_model"](
        {"file_path": BOX, "missing_references": "skip", "read_only": True}
    )

    assert reply["status"] == "success", reply
    assert reply["references"] == {
        "checked": 3,
        "seconds": 0.0,
        "missing": ["C:/old/Gone.SLDPRT"],
        "unreachable": [r"\\OldSrv\cad\Base.SLDPRT"],
        "unreachable_hosts": ["oldsrv"],
        "skipped": {
            "mode": "large_design_review",
            "not_loaded": [
                {"path": "C:/old/Gone.SLDPRT", "reason": "missing"},
                {"path": r"\\OldSrv\cad\Base.SLDPRT", "reason": "host_unreachable"},
            ],
        },
    }
    assert reply["warning"] == (
        "Opened in Large Design Review, loading only the components whose files "
        "are there. Not loaded: Gone.SLDPRT, Base.SLDPRT."
    )


async def test_a_local_missing_file_opens_with_a_warning(
    tools: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, by_name = tools
    adapter._reference_checks[BOX] = {"references": 2, "missing": [GONE]}

    reply = await by_name["open_model"]({"file_path": BOX})
    clean = await by_name["open_model"]({"file_path": "C:/work/Lid.SLDPRT"})

    assert reply["status"] == "success", reply
    assert reply["warning"].startswith("1 referenced file(s) are not where this file")
    assert clean["references"] == {"checked": 0, "seconds": 0.0}
    assert "warning" not in clean


async def test_search_waits_and_says_so(
    tools: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, by_name = tools
    adapter._reference_checks[BOX] = {
        "search_folders_unreachable": [r"\\OldSrv\cad\std"]
    }

    refused = await by_name["open_model"]({"file_path": BOX})
    reply = await by_name["open_model"](
        {"file_path": BOX, "missing_references": "search"}
    )

    assert refused["error_type"] == "host_unreachable"
    assert reply["status"] == "success", reply
    assert reply["references"]["search_folders_unreachable"] == [r"\\OldSrv\cad\std"]
    assert reply["warning"] == (
        "SolidWorks searched folders on hosts that didn't answer."
    )


def test_a_skip_that_could_not_load_the_components_says_so() -> None:
    found = {
        "references": 1,
        "seconds": 0.2,
        "missing": [GONE],
        "skipped": {
            "mode": "large_design_review",
            "loaded": 2,
            "selective_open": False,
            "not_loaded": [{"component": "Gone-1", "path": GONE["path"]}],
            "settings_changed": {"search_file_locations": True},
        },
    }

    reply, note = _references_reply(found)

    assert reply["skipped"] == {
        "mode": "large_design_review",
        "loaded": 2,
        "selective_open": False,
        "not_loaded": [{"component": "Gone-1", "path": GONE["path"]}],
    }
    assert note is not None
    assert "Not loaded: Gone-1." in note
    assert "SelectiveOpen returned False" in note

    _reply, odd = _references_reply({"skipped": {"mode": "other", "not_loaded": []}})
    assert odd == "Opened other."


async def test_the_choice_must_be_skip_or_search(
    tools: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    _adapter, by_name = tools

    reply = await by_name["open_model"](
        {"file_path": BOX, "missing_references": "ignore"}
    )

    assert reply["error_type"] == "invalid_input"
