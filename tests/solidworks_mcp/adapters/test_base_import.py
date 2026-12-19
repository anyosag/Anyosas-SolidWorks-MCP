"""The base adapter's default import_model."""

from __future__ import annotations

from solidworks_mcp.adapters.base import SolidWorksAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.adapters.solidworks.importing import MAX_TRIANGLES


async def test_an_adapter_without_it_says_so() -> None:
    result = await SolidWorksAdapter.import_model(
        MockSolidWorksAdapter({}), "C:/p.step"
    )

    assert result.error == "import_model is not implemented by this adapter"


def test_the_default_mesh_limit_is_the_importers() -> None:
    defaults = SolidWorksAdapter.import_model.__kwdefaults__ or {}

    assert defaults["max_triangles"] == MAX_TRIANGLES
