"""``PyWin32Adapter`` reaches the analysis mixin, and paces its methods right.

A method left at module scope in a mixin file would fall through to the base
adapter's "not implemented" (see "Adapter wiring traps" in the COM pitfalls),
so the owning class is checked directly.
"""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters import pywin32_adapter


@pytest.mark.parametrize(
    "name",
    [
        "rotation_clearance",
        "linear_travel",
        "enclosed_volume",
        "volume_by_plane",
        "cross_section",
        "set_density",
    ],
)
def test_the_method_comes_from_the_analysis_mixin(name: str) -> None:
    owner = next(
        klass.__name__
        for klass in pywin32_adapter.PyWin32Adapter.__mro__
        if name in vars(klass)
    )

    assert owner == "SolidWorksAnalysisMixin"


def test_only_the_volume_measures_and_the_section_are_reads() -> None:
    reads = pywin32_adapter._READ_ONLY_OPERATIONS

    # They work on temporary bodies: nothing selected, rebuilt or redrawn.
    assert {"volume_by_plane", "enclosed_volume", "cross_section"} <= reads
    # Turning or sliding a component moves it, and a density changes the part.
    assert not {"rotation_clearance", "linear_travel", "set_density"} & reads
    assert "rotation_clearance" not in pywin32_adapter._SELECTION_CLEARING_OPERATIONS
    assert "linear_travel" not in pywin32_adapter._SELECTION_CLEARING_OPERATIONS
