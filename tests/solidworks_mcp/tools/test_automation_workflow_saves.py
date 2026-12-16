"""``execute_workflow`` with ``skip_repeated_saves``: a document saved once.

The MMPLA Base session (2026-12-15) saved a part of 1,778 wells several times
in one workflow, at 1.3 to 2.7 s a save. Nothing saves on its own: the saves
were the workflow's own steps. With ``skip_repeated_saves`` a save step is
skipped when a later step makes the same save and only modelling steps run
between them, so the last of them saves the document, once.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools import automation, register_tools
from solidworks_mcp.tools.automation import WorkflowInput, register_automation_tools
from solidworks_mcp.tools.file_management import register_file_management_tools
from solidworks_mcp.tools.modeling import register_modeling_tools
from solidworks_mcp.tools.sketching import register_sketching_tools

_PART = "Plate"
_SAVE = {"save_file": {}}
_BOX = [
    {"create_sketch": {"plane": "Top"}},
    {"add_rectangle": {"x1": 0, "y1": 0, "x2": 40, "y2": 40}},
    {"exit_sketch": {}},
    {"create_extrusion": {"depth": 5}},
]
#: A peg on the plate: the modelling steps between two saves.
_PEG = [
    {"create_sketch": {"plane": "Top"}},
    {"add_circle": {"center_x": 10, "center_y": 10, "radius": 2}},
    {"exit_sketch": {}},
    {"create_extrusion": {"depth": 2}},
]


class _Saving(MockSolidWorksAdapter):
    """The mock, noting the path of each save it makes (None: in place)."""

    def __init__(self) -> None:
        super().__init__({})
        self.saves: list[str | None] = []

    async def save_file(
        self,
        file_path: str | None = None,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        self.saves.append(file_path)
        return await super().save_file(
            file_path, overwrite_modified_references, list_documents=list_documents
        )


@pytest.fixture
async def part(mock_config: Any) -> tuple[_Saving, Any]:
    adapter = _Saving()
    await adapter.connect()
    await adapter.create_part(name=_PART)
    mcp = FastMCP("saves")
    for register in (
        register_sketching_tools,
        register_modeling_tools,
        register_file_management_tools,
        register_automation_tools,
    ):
        await register(mcp, adapter, mock_config)
    run = next(t.fn for t in await mcp.list_tools() if t.name == "execute_workflow")
    return adapter, run


def test_it_is_off_by_default() -> None:
    assert WorkflowInput(steps=[_SAVE]).skip_repeated_saves is False


async def test_the_save_lists_name_tools_that_take_a_document(
    mock_config: Any,
) -> None:
    """A renamed tool would silently stop ending a run of saves."""
    mcp = FastMCP("every tool")
    await register_tools(mcp, MockSolidWorksAdapter({}), mock_config)
    registered = {t.name: t.fn for t in await mcp.list_tools()}

    for name in automation._SAVE_TOOLS | automation._ENDS_REPEATED_SAVES:
        assert name in registered, name
        assert automation._takes_document(registered[name]), name


async def test_every_save_step_saves_by_default(part: Any) -> None:
    adapter, run = part

    result = await run({"steps": [*_BOX, _SAVE, *_PEG, _SAVE, _SAVE]})

    assert result["status"] == "success", result
    assert adapter.saves == [None, None, None]
    assert result["message"] == "Workflow 'workflow' ran all 11 steps"


async def test_the_last_of_repeated_saves_saves_once(part: Any) -> None:
    adapter, run = part
    steps = [*_BOX, _SAVE, *_PEG, _SAVE, {"save_part": {}}]

    result = await run({"steps": steps, "skip_repeated_saves": True})

    assert result["status"] == "success", result
    assert adapter.saves == [None]
    assert result["message"] == (
        "Workflow 'workflow' ran all 11 steps, skipping 2 repeated save(s)"
    )
    for skipped in (4, 9):
        assert result["steps"][skipped] == {
            "index": skipped,
            "tool": "save_file",
            "status": "skipped",
            "message": (
                "Not saved here: step 10 saves this document again "
                "(skip_repeated_saves)"
            ),
            "saved_by_step": 10,
        }
    assert result["steps"][10]["status"] == "success"
    # The peg after the first skipped save was built as usual.
    assert result["steps"][8]["status"] == "success"


async def test_a_skipped_save_shows_whole_with_full_detail(part: Any) -> None:
    adapter, run = part
    steps = [_SAVE, *_PEG, _SAVE]

    result = await run(
        {"steps": [*_BOX, *steps], "skip_repeated_saves": True, "detail": "full"}
    )

    assert adapter.saves == [None]
    assert result["steps"][4]["result"] == {
        "status": "skipped",
        "message": (
            "Not saved here: step 9 saves this document again (skip_repeated_saves)"
        ),
        "saved_by_step": 9,
    }


@pytest.mark.parametrize(
    "between",
    [
        # Saves to a new path: the document takes that name.
        {"save_file": {"file_path": "C:/parts/Plate_v2.SLDPRT"}},
        # Takes no document: it picks its own, or runs code.
        {"list_open_documents": {}},
        {"generate_vba_code": {}},
        # Makes the named document the active one.
        {"tool": "rebuild_model", "document": _PART},
        # Its save isn't known before it runs.
        {"save_file": {"overwrite_modified_references": "$steps.4.data.saved"}},
    ],
)
async def test_a_step_that_may_change_documents_keeps_both_saves(
    part: Any, between: dict[str, Any]
) -> None:
    adapter, run = part

    result = await run(
        {"steps": [*_BOX, _SAVE, between, _SAVE], "skip_repeated_saves": True}
    )

    assert result["status"] == "success", result
    assert all(step["status"] == "success" for step in result["steps"])
    assert adapter.saves[0] is None
    assert adapter.saves[-1] is None
    assert result["message"] == "Workflow 'workflow' ran all 7 steps"


async def test_saves_of_one_named_document_are_one_save(part: Any) -> None:
    adapter, run = part
    save = {"tool": "save_file", "document": _PART}
    steps = [*_BOX, save, {"tool": "rebuild_model", "document": _PART}, *_PEG, save]

    result = await run({"steps": steps, "skip_repeated_saves": True})

    assert result["status"] == "success", result
    assert adapter.saves == [None]
    assert result["steps"][4]["status"] == "skipped"


async def test_a_save_with_another_confirmation_is_another_save(part: Any) -> None:
    adapter, run = part
    confirmed = {"save_file": {"overwrite_modified_references": True}}

    result = await run(
        {"steps": [*_BOX, confirmed, *_PEG, _SAVE], "skip_repeated_saves": True}
    )

    assert result["status"] == "success", result
    assert adapter.saves == [None, None]
    assert result["steps"][4]["status"] == "success"


async def test_a_failure_before_the_last_save_lists_the_skipped_saves(
    part: Any,
) -> None:
    adapter, run = part
    failing = {"select_edges": {"feature": "Nope"}}
    steps = [*_BOX, _SAVE, *_PEG, _SAVE, failing, _SAVE]

    result = await run({"steps": steps, "skip_repeated_saves": True})

    assert result["status"] == "error"
    assert adapter.saves == []
    assert result["data"]["failed_step"] == 10
    assert result["data"]["skipped_saves"] == [4, 9]
    assert [s["status"] for s in result["data"]["steps"]][4:10] == [
        "skipped",
        "success",
        "success",
        "success",
        "success",
        "skipped",
    ]


async def test_a_failure_after_the_last_save_lists_none(part: Any) -> None:
    adapter, run = part
    failing = {"select_edges": {"feature": "Nope"}}
    steps = [*_BOX, _SAVE, *_PEG, _SAVE, failing]

    result = await run({"steps": steps, "skip_repeated_saves": True})

    assert result["status"] == "error"
    assert adapter.saves == [None]
    assert "skipped_saves" not in result["data"]
