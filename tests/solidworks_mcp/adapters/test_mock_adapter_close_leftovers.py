"""The mock closes what a closed assembly held, windows and all (GlauCO)."""

from __future__ import annotations

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_a_closed_assemblys_parts_close_with_it_but_not_the_active_one() -> None:
    adapter = MockSolidWorksAdapter({"mock_model_delay": 0})
    await adapter.connect()
    adapter._component_files = {
        "Lid-1": "C:/d/Lid.SLDPRT",
        "Lid-2": "C:/d/Lid.SLDPRT",
        "Base-1": "C:/d/Base.SLDPRT",
    }
    await adapter.open_model("C:/d/Lid.SLDPRT")
    await adapter.open_model("C:/d/Box.SLDASM")

    part = await adapter.close_model(list_used=True)
    await adapter.open_model("C:/d/Base.SLDPRT")
    left = await adapter.close_leftover_documents(
        released=part.metadata["used_documents"]
    )

    assert part.metadata["used_documents"] == ["C:/d/Lid.SLDPRT", "C:/d/Base.SLDPRT"]
    assert left.data["closed"] == [
        {"title": "Lid.SLDPRT", "path": "C:/d/Lid.SLDPRT", "lock_file": None}
    ]
    assert left.data["in_use"] == []
    # Base is the active document now: it stays.
    assert list(adapter._models) == ["C:/d/Base.SLDPRT"]

    plain = await adapter.close_model(list_used=True)
    assert plain.metadata["used_documents"] == []
