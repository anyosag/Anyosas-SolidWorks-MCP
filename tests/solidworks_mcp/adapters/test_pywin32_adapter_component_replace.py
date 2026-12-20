"""``PyWin32Adapter`` reaches the appearance and replace mixins, and paces them right.

A method left at module scope in a mixin file would fall through to the base
adapter's "not implemented" (see "Adapter wiring traps" in the COM pitfalls),
so the owning class is checked directly.
"""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters import pywin32_adapter


@pytest.mark.parametrize(
    ("name", "mixin"),
    [
        ("replace_component", "SolidWorksComponentReplaceMixin"),
        ("get_appearance", "SolidWorksAppearanceMixin"),
        ("set_appearance", "SolidWorksAppearanceMixin"),
    ],
)
def test_the_method_comes_from_its_mixin(name: str, mixin: str) -> None:
    owner = next(
        klass.__name__
        for klass in pywin32_adapter.PyWin32Adapter.__mro__
        if name in vars(klass)
    )

    assert owner == mixin


def test_a_replace_loads_a_file_and_clears_its_selection() -> None:
    assert "replace_component" in pywin32_adapter._DOCUMENT_OPERATIONS
    assert "replace_component" in pywin32_adapter._SELECTION_CLEARING_OPERATIONS
    assert "replace_component" not in pywin32_adapter._READ_ONLY_OPERATIONS


def test_reading_an_appearance_only_reads() -> None:
    assert "get_appearance" in pywin32_adapter._READ_ONLY_OPERATIONS
    assert "set_appearance" not in pywin32_adapter._READ_ONLY_OPERATIONS
