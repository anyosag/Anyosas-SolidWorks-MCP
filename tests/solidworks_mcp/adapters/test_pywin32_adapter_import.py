"""The PyWin32 adapter imports files through SolidWorksImportMixin."""

from __future__ import annotations

from solidworks_mcp.adapters import pywin32_adapter
from solidworks_mcp.adapters.solidworks.importing import SolidWorksImportMixin


def test_the_adapter_imports_through_the_mixin() -> None:
    adapter_class = pywin32_adapter.PyWin32Adapter

    assert issubclass(adapter_class, SolidWorksImportMixin)
    assert adapter_class.import_model is SolidWorksImportMixin.import_model


def test_a_new_part_chooses_its_document_and_an_insert_does_not() -> None:
    """A new part is opened whatever is active; an insert acts on the active one."""
    assert "import_model" in pywin32_adapter._DOCUMENT_CHOOSING_OPERATIONS
    assert "import_for_insert" not in pywin32_adapter._DOCUMENT_CHOOSING_OPERATIONS


def test_both_get_the_document_settle_pause() -> None:
    assert {"import_model", "import_for_insert"} <= pywin32_adapter._DOCUMENT_OPERATIONS
