"""File management tools for SolidWorks MCP Server.

Provides tools for managing SolidWorks files including save, save as, file properties,
and reference management.
"""

import os
import shutil
from pathlib import Path
from typing import Any, Literal

from fastmcp import FastMCP
from pydantic import Field, field_validator

from ..adapters.base import SolidWorksAdapter
from ..adapters.solidworks.feature_editing import INSTANT3D
from ..adapters.solidworks.importing import FORMATS, MAX_TRIANGLES, format_of
from ..utils.feature_tree_classifier import (
    build_component_tree,
    classify_feature_tree_snapshot,
)
from .input_compat import CompatInput
from .reply_limits import limit_field, offset_field, page
from .tool_boundary import (
    InvalidInputError,
    ToolOperationError,
    UnsupportedOperationError,
    normalize_input,
    require_capability,
    require_success,
    with_tool_boundary,
)

# Input schemas using Python 3.14 built-in types


def _saved_references(data: Any) -> list[str]:
    """The other files an assembly save wrote, from the adapter's result data."""
    if isinstance(data, dict):
        return list(data.get("saved_references") or [])
    return []


def _with_open_warning(reply: dict[str, Any], result: Any) -> dict[str, Any]:
    """Add the ``warning`` of a file that opened although SolidWorks showed a dialog."""
    metadata = getattr(result, "metadata", None)
    warning = metadata.get("warning") if isinstance(metadata, dict) else None
    if isinstance(warning, str) and warning:
        earlier = reply.get("warning")
        reply["warning"] = f"{warning} {earlier}" if earlier else warning
    return reply


def with_open_documents(reply: dict[str, Any], result: Any) -> dict[str, Any]:
    """Add the documents open after a document operation, as ``open_documents``.

    The adapter read them in the operation itself (``list_documents``), so
    the agent needs no ``list_open_documents`` call next. Left out when the
    adapter didn't give them.

    Args:
        reply: The tool's success reply.
        result: The adapter result; the list is in ``metadata["open_documents"]``.

    Returns:
        dict[str, Any]: ``reply``.
    """
    metadata = getattr(result, "metadata", None)
    documents = metadata.get("open_documents") if isinstance(metadata, dict) else None
    if isinstance(documents, list):
        reply["open_documents"] = documents
    return reply


#: Shared by every tool that can save an assembly (see adapters/solidworks/saving.py).
_OVERWRITE_REFERENCES_DESCRIPTION = (
    "Set true only after the user agreed: lets an assembly save also overwrite "
    "the user's own modified part files that a `confirmation_required` error "
    "listed. New parts, and parts this session saved, are saved without it."
)


class SaveFileInput(CompatInput):
    """Input schema for saving a file.

    Attributes:
        file_path (str | None): The file path value.
    """

    file_path: str | None = Field(
        default=None,
        description="Optional output path. If omitted, saves the current active document.",
    )
    overwrite_modified_references: bool = Field(
        default=False, description=_OVERWRITE_REFERENCES_DESCRIPTION
    )


class SaveAsInput(CompatInput):
    """Input schema for save as operation.

    Attributes:
        file_path (str): The file path value.
        format_type (str): The format type value.
        overwrite (bool): The overwrite value.
    """

    file_path: str = Field(description="Full path for the new file")
    format_type: str = Field(
        default="solidworks", description="File format (solidworks, step, iges, etc.)"
    )
    overwrite: bool = Field(default=False, description="Overwrite existing file")
    overwrite_modified_references: bool = Field(
        default=False, description=_OVERWRITE_REFERENCES_DESCRIPTION
    )


class FileOperationInput(CompatInput):
    """Input schema for file operations.

    Attributes:
        file_path (str | None): The file path value.
        include_system (bool): The include system value.
        operation (str): The operation value.
        parameters (dict[str, Any] | None): The parameters value.
        properties (dict[str, Any] | None): The properties value.
        source_path (str | None): The source path value.
        target_path (str | None): The target path value.
    """

    operation: str = Field(
        description="Operation to perform (copy, move, delete, rename)"
    )
    source_path: str | None = Field(default=None, description="Source file path")
    file_path: str | None = Field(default=None, description="Alternative file path")
    target_path: str | None = Field(
        default=None, description="Target file path (for copy/move/rename)"
    )
    properties: dict[str, Any] | None = Field(
        default=None, description="File properties to set"
    )
    parameters: dict[str, Any] | None = Field(
        default=None, description="Operation parameters"
    )
    include_system: bool = Field(default=False, description="Include system properties")


class FormatConversionInput(CompatInput):
    """Input schema for format conversion.

    Attributes:
        conversion_options (dict[str, Any] | None): The conversion options value.
        invalid_format (str | None): The invalid format value.
        output_path (str | None): The output path value.
        quality (str): The quality value.
        source_file (str): The source file value.
        source_format (str | None): The source format value.
        target_file (str | None): The target file value.
        target_format (str): The target format value.
        units (str): The units value.
    """

    source_file: str = Field(description="Source file path")
    target_file: str | None = Field(default=None, description="Target file path")
    source_format: str | None = Field(default=None, description="Source file format")
    target_format: str = Field(description="Target file format")
    output_path: str | None = Field(default=None, description="Alternative output path")
    conversion_options: dict[str, Any] | None = Field(
        default=None, description="Conversion options"
    )
    quality: str = Field(default="high", description="Conversion quality")
    units: str = Field(default="mm", description="Units")
    invalid_format: str | None = Field(
        default=None, description="Invalid format for testing"
    )


class LoadPartInput(CompatInput):
    """Input schema for loading a part file.

    Attributes:
        file_path (str): The file path value.
    """

    file_path: str = Field(description="Full path to the .sldprt file")


class LoadAssemblyInput(CompatInput):
    """Input schema for loading an assembly file.

    Attributes:
        file_path (str): The file path value.
    """

    file_path: str = Field(description="Full path to the .sldasm file")


class SavePartInput(CompatInput):
    """Input schema for saving a part file.

    Attributes:
        file_path (str | None): The file path value.
        overwrite (bool): The overwrite value.
    """

    file_path: str | None = Field(
        default=None,
        description="Optional output path. If omitted, saves the active part to its existing location.",
    )
    overwrite: bool = Field(default=False, description="Overwrite existing file")


class SaveAssemblyInput(CompatInput):
    """Input schema for saving an assembly file.

    Attributes:
        file_path (str | None): The file path value.
        overwrite (bool): The overwrite value.
    """

    file_path: str | None = Field(
        default=None,
        description="Optional output path. If omitted, saves the active assembly to its existing location.",
    )
    overwrite: bool = Field(default=False, description="Overwrite existing file")
    include_references: bool = Field(
        default=False,
        description="When true and file_path is set, copy referenced assembly files into the target folder.",
    )
    overwrite_modified_references: bool = Field(
        default=False, description=_OVERWRITE_REFERENCES_DESCRIPTION
    )


class PackAndGoInput(CompatInput):
    """Input schema for Pack-and-Go assembly copy.

    Attributes:
        source_path (str): Path to the source assembly file.
        target_dir (str): Destination directory for the self-contained copy.
        export_preview (bool): Whether to export an isometric PNG preview.
        overwrite (bool): Whether to overwrite files already in target_dir.
    """

    source_path: str = Field(description="Absolute path to the source .sldasm file")
    target_dir: str = Field(
        description="Directory where the assembly and all referenced parts will be copied"
    )
    export_preview: bool = Field(
        default=True,
        description="Export an isometric PNG preview next to the copied files",
    )
    overwrite: bool = Field(
        default=False,
        description="Overwrite files that already exist in target_dir",
    )


class ManageConfigurationsInput(CompatInput):
    """Input schema for adding, activating, renaming and deleting configurations.

    Attributes:
        action (str): add, activate, rename or delete.
        name (str): The configuration.
        new_name (str | None): Its new name, for rename.
    """

    action: Literal["add", "activate", "rename", "delete"] = Field(
        description=(
            "add (a copy of the active configuration, made active), activate, "
            "rename or delete"
        )
    )
    name: str = Field(description='The configuration, e.g. "Pressed"')
    new_name: str | None = Field(default=None, description="Its new name, for rename")

    def model_post_init(self, __context: Any) -> None:
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name is required")
        if self.action == "rename" and not (self.new_name or "").strip():
            raise ValueError("rename needs new_name")
        if self.action != "rename" and self.new_name is not None:
            raise ValueError("new_name is for rename only")


class ListReferencesInput(CompatInput):
    """Input schema for listing a file's references.

    Attributes:
        file_path (str): The part, assembly or drawing on disk.
        traverse (bool): Also list what the referenced files reference.
    """

    file_path: str = Field(
        min_length=1,
        description="Full path of the part, assembly or drawing (.sldprt, .sldasm, .slddrw)",
    )
    traverse: bool = Field(
        default=False,
        description=(
            "Also list what the referenced files reference, all the way down "
            "(a drawing's assembly's parts); off lists only the file's own"
        ),
    )


class MoveDocumentInput(CompatInput):
    """Input schema for moving or renaming a SolidWorks file.

    Attributes:
        source (str): The file to move.
        destination (str): Its new path, or a folder.
        referencing_documents (list[str] | None): Documents known to use it.
        search_folders (list[str] | None): Folders searched for documents that use it.
        dry_run (bool): Only say what would change.
    """

    source: str = Field(
        min_length=1,
        description="Full path of the part, sub-assembly or drawing to move or rename",
    )
    destination: str = Field(
        min_length=1,
        description=(
            "Its new full path, with the same extension; or an existing folder to "
            "move it into under its own name"
        ),
    )
    referencing_documents: list[str] | None = Field(
        default=None,
        description=(
            "Assemblies, drawings or parts you know use it, full paths; they are "
            "repointed too, wherever they are"
        ),
    )
    search_folders: list[str] | None = Field(
        default=None,
        description=(
            "Folders whose SolidWorks files are checked for references to it "
            "(not their subfolders). Left out: the source's own folder"
        ),
    )
    dry_run: bool = Field(
        default=True,
        description=(
            "Only say what would move and which documents would be repointed "
            "(the default); false moves it"
        ),
    )


class ListFeaturesInput(CompatInput):
    """Input schema for feature tree listing.

    Attributes:
        include_suppressed (bool): The include suppressed value.
        max_assembly_depth (int): Sub-assembly recursion depth for Assembly
            documents.
        include_standard (bool): Keep the folders, origin and default planes
            every tree has.
        types (list[str] | None): Feature types to keep.
        last (int | None): Keep only the newest N features of each document.
        limit (int): The most features to return.
        offset (int): Features to skip first.
    """

    include_suppressed: bool = Field(
        default=False,
        description="Include suppressed features in the returned list",
    )
    max_assembly_depth: int = Field(
        default=2,
        ge=0,
        description=(
            "For an assembly, how many levels of components to list: 0 its own "
            "tree only, 1 adds its components' features. Ignored for a part"
        ),
    )
    include_standard: bool = Field(
        default=True,
        description=(
            "false drops what every tree has: the Origin, the three default "
            "planes, the Mates folder and the system folders (History, "
            "Sensors, Annotations, Solid Bodies, Equations, Material, Lights "
            "Cameras and Scene, Favorites, Selection Sets and so on). Folders "
            "you made stay."
        ),
    )
    types: list[str] | None = Field(
        default=None,
        min_length=1,
        description=(
            "Keep only features of these types (the `type` each entry shows, "
            "any case), e.g. ['Extrusion', 'Cut', 'Fillet', 'ProfileFeature']; "
            "a sketch is 'ProfileFeature'. An Instant3D extrude whose kind "
            "SolidWorks doesn't say ('ICE') matches 'Extrusion' and 'Cut'"
        ),
    )
    last: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Keep only the newest N features: the bottom of the tree (the list "
            "stays in tree order, oldest first). In an assembly, the newest N "
            "of each document. Applied after include_standard and types"
        ),
    )
    limit: int = limit_field()
    offset: int = offset_field()

    @field_validator("types")
    @classmethod
    def _named_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        names = [str(name).strip() for name in value]
        if not all(names):
            raise ValueError("each type must be a non-empty name")
        return names


#: ``GetTypeName2`` values of the items SolidWorks puts in every feature tree
#: that don't end in "Folder" (those are matched by ``_is_standard_item``).
_STANDARD_TYPES = frozenset(
    {"DetailCabinet", "OriginProfileFeature", "MateGroup", "MateReferenceGroup"}
)
#: The folder a user makes to group features: not standard.
_USER_FOLDER_TYPE = "FtrFolder"
#: SolidWorks always puts the three default planes first in a document's tree.
_DEFAULT_PLANE_COUNT = 3


def _is_standard_item(feature_type: str) -> bool:
    """Whether a type is tree furniture (a system folder, the origin)."""
    if feature_type in _STANDARD_TYPES:
        return True
    return feature_type.endswith("Folder") and feature_type != _USER_FOLDER_TYPE


def _drop_standard_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop each document's system folders, origin and three default planes.

    The default planes are matched by position (the first three ``RefPlane``
    rows of each document), so it works in any SolidWorks language.
    """
    planes_seen: dict[Any, int] = {}
    kept = []
    for row in rows:
        kind = str(row.get("type") or "")
        if kind == "RefPlane":
            document = row.get("component")
            planes_seen[document] = planes_seen.get(document, 0) + 1
            if planes_seen[document] <= _DEFAULT_PLANE_COUNT:
                continue
        elif _is_standard_item(kind):
            continue
        kept.append(row)
    return kept


def _keep_types(rows: list[dict[str, Any]], types: list[str]) -> list[dict[str, Any]]:
    """Keep the rows whose type is in ``types``.

    The live adapter names an Instant3D extrude Extrusion or Cut; one it
    couldn't tell stays "ICE", which may be either (pitfall #43).
    """
    wanted = {name.casefold() for name in types}

    def matches(kind: str) -> bool:
        if kind == INSTANT3D:
            return bool(wanted & {"extrusion", "cut", INSTANT3D.casefold()})
        return kind.casefold() in wanted

    return [row for row in rows if matches(str(row.get("type") or ""))]


def _keep_newest(rows: list[dict[str, Any]], last: int) -> list[dict[str, Any]]:
    """Keep each document's newest ``last`` rows, in the order listed.

    Newest is the highest tree ``position``, or the latest in the list for a
    row without one; the adapter's fallback walk can list rows newest first.
    """

    def tree_order(index: int) -> int:
        position = rows[index].get("position")
        return position if isinstance(position, int) else index

    by_document: dict[Any, list[int]] = {}
    for index, row in enumerate(rows):
        by_document.setdefault(row.get("component"), []).append(index)
    keep: set[int] = set()
    for indices in by_document.values():
        keep.update(sorted(indices, key=tree_order)[-last:])
    return [row for index, row in enumerate(rows) if index in keep]


def filter_features(
    rows: list[dict[str, Any]],
    include_standard: bool = True,
    types: list[str] | None = None,
    last: int | None = None,
) -> list[dict[str, Any]]:
    """Apply ``list_features``' filters, in order: standard items, types, last.

    Args:
        rows: The adapter's flat ``list_features`` rows.
        include_standard: False drops the system folders, origin and default
            planes of each document.
        types: Feature types to keep (any case), or None for all.
        last: Keep each document's newest N rows, or None for all.

    Returns:
        list[dict[str, Any]]: The rows kept, in the order given.
    """
    kept = list(rows)
    if not include_standard:
        kept = _drop_standard_items(kept)
    if types:
        kept = _keep_types(kept, types)
    if last is not None:
        kept = _keep_newest(kept, last)
    return kept


class ClassifyFeatureTreeInput(CompatInput):
    """Input schema for feature-family classification.

    Attributes:
        features (list[dict[str, Any]] | None): The features value.
        include_suppressed (bool): The include suppressed value.
        model_info (dict[str, Any] | None): The model info value.
    """

    include_suppressed: bool = Field(
        default=True,
        description="Include suppressed features when reading the active model tree",
    )
    model_info: dict[str, Any] | None = Field(
        default=None,
        description="Optional pre-fetched model info payload to classify without re-reading the active model",
    )
    features: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional feature-tree payload to classify without re-reading the active model",
    )


class ActivateDocumentInput(CompatInput):
    """Input schema for activating an already-open document.

    Attributes:
        title_or_path (str): Window title, full path, or file name of a
            document that is already open in SolidWorks.
    """

    title_or_path: str = Field(
        description=(
            "Window title (e.g. 'bracket.SLDPRT'), full path, or bare file "
            "name of a document that is already open"
        )
    )

    def model_post_init(self, __context: Any) -> None:
        if not self.title_or_path.strip():
            raise ValueError("title_or_path is required")


class SaveBodyAsPartInput(CompatInput):
    """Input schema for extracting a solid body to its own part file.

    Attributes:
        body_name (str): Name of a solid body in the active multibody part.
        file_path (str): Absolute path for the new ``.sldprt``.
    """

    body_name: str = Field(
        description="Name of a solid body in the active part, e.g. 'Boss-Extrude1'"
    )
    file_path: str = Field(
        description="Absolute path for the new .sldprt (parent directory must exist)"
    )
    assembly_path: str | None = Field(
        default=None,
        description=(
            "Also make an assembly of the saved part at this .sldasm path. "
            "Left out: no assembly (an untitled one SolidWorks makes anyway "
            "is closed)"
        ),
    )

    def model_post_init(self, __context: Any) -> None:
        if not self.body_name.strip():
            raise ValueError("body_name is required")
        if not self.file_path.strip():
            raise ValueError("file_path is required")
        if self.assembly_path is not None and not self.assembly_path.lower().endswith(
            ".sldasm"
        ):
            raise ValueError("assembly_path must end in .sldasm")


class ListOpenDocumentsInput(CompatInput):
    """Input schema for listing open documents.

    Attributes:
        check_hidden (bool): Also check the documents loaded without a window.
    """

    check_hidden: bool = Field(
        default=False,
        description=(
            "Also check each document loaded without a window of its own: "
            "which open documents use it, and whether it is left over from a "
            "closed assembly (with its ~$ lock file)"
        ),
    )


class SaveBodiesFeatureInput(CompatInput):
    """Input schema naming a Save Bodies feature, or all of them.

    Attributes:
        feature_name (str | None): The feature; None means every one.
    """

    feature_name: str | None = Field(
        default=None,
        description="A Save Bodies feature, e.g. 'Save Bodies1'. Left out: all of them",
    )


class EditSaveBodiesInput(CompatInput):
    """Input schema for changing a Save Bodies feature.

    Attributes:
        feature_name (str): The feature.
        files (dict[str, str] | None): Body name to its new .sldprt path.
        assembly_path (str | None): The assembly to make, '' for none.
        consume_body (bool | None): Consume the bodies in the master.
        copy_custom_properties (bool | None): Copy custom properties.
    """

    feature_name: str = Field(
        description="The Save Bodies feature, e.g. 'Save Bodies1'"
    )
    files: dict[str, str] | None = Field(
        default=None,
        description=(
            "Not supported: SolidWorks ignores a body's new file, so this is "
            "refused; delete the feature and use save_body_as_part instead"
        ),
    )
    assembly_path: str | None = Field(
        default=None,
        description="The .sldasm the feature makes of its parts; '' for none",
    )
    consume_body: bool | None = Field(
        default=None, description="Remove the saved bodies from the master part"
    )
    copy_custom_properties: bool | None = Field(
        default=None, description="Copy the master's custom properties to the parts"
    )

    def model_post_init(self, __context: Any) -> None:
        if not self.feature_name.strip():
            raise ValueError("feature_name is required")
        if not self.changes():
            raise ValueError(
                "give at least one of files, assembly_path, consume_body or "
                "copy_custom_properties"
            )

    def changes(self) -> dict[str, Any]:
        """The changes given, by name."""
        names = ("files", "assembly_path", "consume_body", "copy_custom_properties")
        return {n: getattr(self, n) for n in names if getattr(self, n) is not None}


#: ``import_model``'s ``into``, to the adapter's: a new part, or the active one.
IMPORT_INTO: dict[str, str | None] = {
    "new_part": None,
    "active_part": "part",
    "active_assembly": "assembly",
}
#: An STL solid whose volume is off the mesh's by more than this share is reported.
MESH_VOLUME_SHARE = 0.01


class ImportModelInput(CompatInput):
    """Input schema for importing a STEP, IGES, Parasolid or STL file.

    Attributes:
        file_path (str): The file.
        into (str): A new part, or the active part or assembly.
        save_path (str | None): The .SLDPRT, or its folder.
        overwrite (bool): Replace a .SLDPRT already there.
        at_mm (list[float] | None): Where an insert's origin goes.
        stl_units (str): The unit an STL's numbers are in.
        stl_kind (str): The body an STL makes.
        max_triangles (int): The largest STL solid or surface.
    """

    file_path: str = Field(
        description="The file: .step/.stp, .igs/.iges, .x_t/.x_b or .stl"
    )
    into: Literal["new_part", "active_part", "active_assembly"] = Field(
        default="new_part",
        description="new_part opens it; active_part adds its bodies; "
        "active_assembly adds a component",
    )
    save_path: str | None = Field(
        default=None,
        description="The .SLDPRT to write, or its folder; beside the file when omitted",
    )
    overwrite: bool = Field(default=False, description="Replace a .SLDPRT there")
    at_mm: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Into the active part or assembly: its origin's place [x, y, z]",
    )
    stl_units: Literal["mm", "cm", "m", "in", "ft"] = Field(
        default="mm", description="STL: the unit of its numbers (STL has none)"
    )
    stl_kind: Literal["solid", "surface", "graphics"] = Field(
        default="solid", description="STL: the body to make; graphics has no volume"
    )
    max_triangles: int = Field(
        default=MAX_TRIANGLES,
        ge=1,
        le=1_000_000,
        description="STL: refuse a bigger mesh as a solid or surface",
    )

    def model_post_init(self, __context: Any) -> None:
        """Refuse a blank path, an unknown format, or a place for a new part."""
        self.file_path = self.file_path.strip()
        if not self.file_path:
            raise ValueError("file_path is required")
        if format_of(self.file_path) is None:
            raise ValueError(
                f"file_path must end in one of {', '.join(sorted(FORMATS))}"
            )
        if self.at_mm is not None and self.into == "new_part":
            raise ValueError("at_mm is for into active_part or active_assembly")


def imported_features(rows: Any) -> list[dict[str, Any]]:
    """The imported document's own features: its tree without the standard items."""
    if not isinstance(rows, list):
        return []
    return [
        {"name": row.get("name"), "type": row.get("type")}
        for row in _drop_standard_items([r for r in rows if isinstance(r, dict)])
    ]


def import_warnings(data: dict[str, Any], stl_kind: str) -> list[str]:
    """What an import's result says to look at: no solid, a volume off the mesh's."""
    counts = data.get("body_counts") or {}
    solids, surfaces = counts.get("solid", 0), counts.get("surface", 0)
    stl = data.get("stl")
    warnings = []
    if stl is not None and stl_kind == "graphics":
        warnings.append(
            "A graphics body has no faces or volume to measure, cut or mate to; "
            "import with stl_kind 'solid' for that."
        )
    elif not solids and surfaces:
        warnings.append(
            f"It came in as {surfaces} surface bodies and no solid: its surfaces "
            "did not knit into one."
            if stl is None or stl_kind == "solid"
            else f"It came in as {surfaces} surface bodies."
        )
    elif not solids:
        warnings.append("SolidWorks made no solid or surface body of it.")
    mesh = (stl or {}).get("mesh") or {}
    if stl is not None and stl_kind == "solid" and solids:
        expected, got = mesh.get("volume_mm3"), data.get("volume_mm3")
        if (
            isinstance(expected, int | float)
            and isinstance(got, int | float)
            and abs(got - expected) > MESH_VOLUME_SHARE * max(abs(expected), 1e-9)
        ):
            warnings.append(
                f"The solid holds {got} mm3 but the mesh {expected} mm3 in "
                f"{stl.get('units')}: check the units, or the mesh."
            )
    if stl is not None and mesh.get("closed") is False and stl_kind == "solid":
        warnings.append(
            f"The mesh is open ({mesh.get('open_edges')} open edges), so it "
            "may not make a closed solid."
        )
    if data.get("settings_restored") is False:
        warnings.append(
            "Some import options could not be put back; check Tools > Options > "
            "Import in SolidWorks."
        )
    return warnings


async def register_file_management_tools(
    mcp: FastMCP, adapter: SolidWorksAdapter, config: dict[str, Any]
) -> int:
    """Register file management tools with FastMCP.

    Registers essential file operations for SolidWorks document management including save
    operations, file format conversions, and file property access. These tools provide
    fundamental document lifecycle management capabilities.

    Args:
        mcp (FastMCP): The mcp value.
        adapter (SolidWorksAdapter): Adapter instance used for the operation.
        config (dict[str, Any]): Configuration values for the operation.

    Returns:
        int: The computed numeric result.

    Example:
                        ```python
                        from solidworks_mcp.tools.file_management import register_file_management_tools

                        tool_count = await register_file_management_tools(mcp, adapter, config)
                        print(f"Registered {tool_count} file management tools")
                        ```

                    Note:
                        File management tools require an active SolidWorks document.
                        Save operations preserve the current document state and metadata.
    """
    mcp = with_tool_boundary(mcp, adapter)
    tool_count = 0

    def _coerce_input(model_cls: Any, payload: Any) -> Any:
        """Accept legacy dict payloads from compatibility wrapper as well as model instances.

        Args:
            model_cls (Any): The model cls value.
            payload (Any): The payload value.

        Returns:
            Any: The result produced by the operation.
        """
        return (
            payload
            if isinstance(payload, model_cls)
            else model_cls.model_validate(payload)
        )

    def _result_value(payload: Any, *keys: str, default: Any = None) -> Any:
        """Read a value from adapter result payloads that may be dicts or model objects.

        Args:
            payload (Any): The payload value.
            *keys (str): Additional positional arguments forwarded to the call.
            default (Any): Fallback value returned when the operation fails. Defaults to None.

        Returns:
            Any: The result produced by the operation.
        """
        if payload is None:
            return default

        if isinstance(payload, dict):
            for key in keys:
                if key in payload and payload[key] is not None:
                    return payload[key]
            return default

        for key in keys:
            value = getattr(payload, key, None)
            if value is not None:
                return value
        return default

    def _prepare_save_target(
        raw_path: str,
        *,
        required_extension: str,
        overwrite: bool,
    ) -> str:
        """Normalize and validate a save target before adapter/COM calls.

        Enforces pre-save guardrails used by save convenience tools so invalid paths are
        rejected consistently in both mock and real adapter modes. The helper performs:
        path trimming, extension normalization, parent-directory existence check,
        directory writability check, and overwrite policy enforcement.

        Args:
            raw_path (str): User-supplied path where the file should be saved.
            required_extension (str): Required extension for the target document type
                (for example, ``.sldprt`` or ``.sldasm``).
            overwrite (bool): Whether saving is allowed to replace an existing file.

        Returns:
            str: The normalized save path.

        Raises:
            InvalidInputError: When the path is empty, has the wrong extension, its
                directory is missing or not writable, or it exists and overwrite is
                False.

        Example:
            ```python
            target = _prepare_save_target(
                r"C:/Exports/bracket.step",
                required_extension=".sldprt",
                overwrite=False,
            )

            # target == "C:/Exports/bracket.sldprt" when valid; raises
            # InvalidInputError when the directory is missing/not writable,
            # or when the target exists and overwrite is False.
            ```

        Note:
            Validation is intentionally executed before adapter calls to avoid opaque COM
            failures and to provide deterministic, user-friendly error messages.
        """
        file_path = raw_path.strip()
        if not file_path:
            raise InvalidInputError("Invalid file_path: path is empty or whitespace.")

        cleaned = file_path.strip()
        extension_name = required_extension.lstrip(".")
        if (
            cleaned.count(".") == 1
            and cleaned.startswith(".")
            and cleaned[1:].lower() == extension_name
        ):
            # Reject extension-only input such as ".sldprt".
            raise InvalidInputError(
                "Invalid file_path: missing base filename before extension."
            )

        target = Path(file_path)
        if target.suffix.lower() != required_extension.lower():
            # Normalize extension so save_part/save_assembly always use their canonical type.
            target = target.with_suffix(required_extension)

        target_dir = target.parent
        if not target_dir.exists():
            raise InvalidInputError(f"Target directory does not exist: {target_dir}")

        if not target_dir.is_dir():
            raise InvalidInputError(
                f"Target parent path is not a directory: {target_dir}"
            )

        if not os.access(target_dir, os.W_OK):
            raise InvalidInputError(f"Target directory is not writable: {target_dir}")

        if target.exists() and target.is_dir():
            raise InvalidInputError(
                f"Target path is a directory, expected file path: {target}"
            )

        if target.exists() and not overwrite:
            raise InvalidInputError(
                f"File already exists and overwrite=False: {target}. Set overwrite=True to replace it."
            )

        return str(target)

    def _get_attr_or_call(obj: Any, name: str, default: Any = None) -> Any:
        """Read COM values that may be exposed as either properties or methods."""
        candidate = getattr(obj, name, None)
        if candidate is None:
            return default
        if callable(candidate):
            try:
                value = candidate()
            except Exception:
                return default
            return default if value is None else value
        return candidate

    def _extract_dependency_paths(
        raw_dependencies: Any,
    ) -> list[Path]:
        """Extract model file paths from SolidWorks GetDependencies2 payloads."""
        if not isinstance(raw_dependencies, (list, tuple)):
            return []

        dependency_paths: list[Path] = []
        for item in raw_dependencies:
            if not isinstance(item, str):
                continue
            lower_item = item.lower()
            if lower_item.endswith((".sldprt", ".sldasm", ".slddrw")):
                dependency_paths.append(Path(item))
        return dependency_paths

    def _copy_with_collision_handling(source_path: Path, target_dir: Path) -> Path:
        """Copy a source file into target_dir, suffixing when name collisions occur."""
        destination = target_dir / source_path.name
        try:
            same_target = destination.exists() and source_path.resolve(
                strict=False
            ) == destination.resolve(strict=False)
        except Exception:
            same_target = False
        if same_target:
            return destination

        if not destination.exists():
            shutil.copy2(source_path, destination)
            return destination

        stem = source_path.stem
        suffix = source_path.suffix
        index = 1
        while True:
            candidate = target_dir / f"{stem}_{index}{suffix}"
            if not candidate.exists():
                shutil.copy2(source_path, candidate)
                return candidate
            index += 1

    def _copy_active_assembly_with_references(
        target_assembly_path: str,
    ) -> dict[str, Any]:
        """Copy active assembly and resolved dependencies into target folder."""
        current_model = getattr(adapter, "currentModel", None)
        if current_model is None:
            raise ToolOperationError("No active model available to copy references.")

        source_assembly_raw = _get_attr_or_call(current_model, "GetPathName")
        source_assembly = (
            Path(str(source_assembly_raw)) if source_assembly_raw else None
        )
        if source_assembly is None or not source_assembly.exists():
            raise ToolOperationError(
                "Active assembly must be saved before include_references=True can copy dependencies."
            )

        target_assembly = Path(target_assembly_path)
        target_dir = target_assembly.parent
        target_dir.mkdir(parents=True, exist_ok=True)

        dependency_callable = getattr(current_model, "GetDependencies2", None)
        if not callable(dependency_callable):
            raise ToolOperationError(
                "Adapter does not expose GetDependencies2; cannot copy assembly references in this mode."
            )

        try:
            raw_dependencies = dependency_callable(True, True, False)
        except Exception as exc:
            raise ToolOperationError(
                f"Failed to enumerate assembly dependencies: {exc}"
            ) from exc

        dependency_paths = _extract_dependency_paths(raw_dependencies)
        unique_sources: list[Path] = [source_assembly]
        for dep in dependency_paths:
            if dep not in unique_sources:
                unique_sources.append(dep)

        copied_files: list[str] = []
        missing_sources: list[str] = []

        for source in unique_sources:
            if not source.exists():
                missing_sources.append(str(source))
                continue

            if source.resolve(strict=False) == source_assembly.resolve(strict=False):
                shutil.copy2(source, target_assembly)
                copied_files.append(str(target_assembly))
            else:
                copied_target = _copy_with_collision_handling(source, target_dir)
                copied_files.append(str(copied_target))

        copied_files = sorted(copied_files)
        return {
            "status": "success",
            "message": f"Assembly and references copied to: {target_dir}",
            "file_path": str(target_assembly),
            "copied_file_count": len(copied_files),
            "copied_files": copied_files,
            "missing_source_files": missing_sources,
            "copy_method": "tool_dependency_copy",
        }

    @mcp.tool()
    async def save_file(input_data: SaveFileInput) -> dict[str, Any]:
        """Save the active document, to its own path or to a new path in its own format.

        Use it after changes you want to keep. For a part or an assembly with checks on
        the target path (folder exists, no accidental overwrite), use `save_part` or
        `save_assembly`; to write another format, use `save_as` or an `export_*` tool.
        Needs: an open, active document, already saved once unless you give a path.
        Changes: writes the file, without SolidWorks dialogs; a different file at
        `file_path` is replaced. An assembly also saves its modified parts; if that
        would overwrite the user's own files, nothing is written and the error is
        `confirmation_required`. Returns: `data` with `file_path`,
        `saved_references` and `warnings`.

        Args:
            input_data: The save. Nothing is required: give `file_path` to save to a
                new path, or omit it to save in place.

        Returns:
            dict[str, Any]: The save result.
        """
        input_data = _coerce_input(SaveFileInput, input_data)
        require_capability(
            adapter,
            "save_file",
            "Active adapter does not support save_file; the file was not saved.",
        )
        result = await adapter.save_file(
            input_data.file_path, input_data.overwrite_modified_references
        )
        require_success(result, "Failed to save file")
        return {
            "status": "success",
            "message": "File saved successfully",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def save_as(input_data: SaveAsInput) -> dict[str, Any]:
        """Save the active document under a new path, as a SolidWorks file or in an exchange format such as STEP or IGES.

        For a SolidWorks format (solidworks, sldprt, sldasm, slddrw) it saves a copy
        like File > Save As; any other `format_type` is passed to the exporter. For one
        known format with its options, prefer `export_step`, `export_stl` and the other
        `export_*` tools. Needs: an open, active document. Changes: writes the file. A
        file already at `file_path` is kept and the call refused, unless `overwrite`
        is on. Returns: `file_path` and `format`; for a SolidWorks format also
        `open_documents` (`title`, `type`, `active`, `modified`).

        Args:
            input_data: The target. `file_path` is required; `format_type` defaults
                to "solidworks", and `overwrite` is off.

        Returns:
            dict[str, Any]: The path written.
        """
        input_data = _coerce_input(SaveAsInput, input_data)
        if Path(input_data.file_path).exists() and not input_data.overwrite:
            raise InvalidInputError(
                f"A file already exists at {input_data.file_path}; it was left "
                "untouched. Pass overwrite: true to replace it, or choose another path."
            )
        if hasattr(adapter, "save_file") and input_data.format_type.lower() in {
            "solidworks",
            "sldprt",
            "sldasm",
            "slddrw",
        }:
            result = await adapter.save_file(
                input_data.file_path,
                input_data.overwrite_modified_references,
                list_documents=True,
            )
            require_success(result, "Failed to save file")
            return with_open_documents(
                {
                    "status": "success",
                    "message": f"File saved as: {input_data.file_path}",
                    "file_path": input_data.file_path,
                    "format": input_data.format_type,
                    "execution_time": result.execution_time,
                },
                result,
            )

        require_capability(
            adapter,
            "export_file",
            "Active adapter does not support save_file or export_file; "
            f"no file was saved as {input_data.file_path}.",
        )
        result = await adapter.export_file(
            input_data.file_path,
            input_data.format_type,
        )
        require_success(result, "Failed to export file")
        return {
            "status": "success",
            "message": f"File exported as: {input_data.file_path}",
            "file_path": input_data.file_path,
            "format": input_data.format_type,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def get_file_properties() -> dict[str, Any]:
        """Report the active document's file details: name, path, size, dates, type, configuration and unsaved changes.

        Use it to check what is open and whether it has unsaved changes before saving or
        closing. For the model itself (rebuild status included), use `get_model_info`;
        for custom properties, use `get_custom_properties`. Needs: an open, active
        document. Read-only. Returns: `properties` with `file_name`, `file_path`,
        `file_size_bytes`, `created_date` and `modified_date` (Unix timestamps; empty
        for a document never saved), `document_type`, `configuration`, `is_dirty` and
        `feature_count`.
        """
        require_capability(
            adapter, "get_model_info", "Active adapter does not support model metadata"
        )

        result = await adapter.get_model_info()
        if not result.is_success or not isinstance(result.data, dict):
            raise ToolOperationError(result.error or "No active SolidWorks document")

        model_info = dict(result.data)
        raw_path = str(model_info.get("path") or "")
        file_path = Path(raw_path) if raw_path else None
        properties: dict[str, Any] = {
            "file_name": (
                file_path.name
                if file_path is not None
                else str(model_info.get("title") or "")
            ),
            "file_path": raw_path,
            "file_size_bytes": None,
            "created_date": None,
            "modified_date": None,
            "document_type": model_info.get("type"),
            "configuration": model_info.get("configuration"),
            "is_dirty": model_info.get("is_dirty"),
            "feature_count": model_info.get("feature_count"),
        }

        if file_path is not None and file_path.is_file():
            stat = file_path.stat()
            properties.update(
                {
                    "file_size_bytes": stat.st_size,
                    "created_date": stat.st_ctime,
                    "modified_date": stat.st_mtime,
                }
            )

        return {
            "status": "success",
            "properties": properties,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def get_model_info() -> dict[str, Any]:
        """Report the active document's title, path, type, active configuration, unsaved changes, feature count and rebuild status.

        Use it first in a session, to see which document is active (it follows a switch
        made in the SolidWorks window). For file size and dates, use
        `get_file_properties`; for every open document, use `list_open_documents`.
        Needs: an open document. Read-only. Returns: `model_info` with `title`, `path`,
        `type`, `configuration`, `is_dirty`, `feature_count` and `rebuild_status` (0
        rebuilt, 1 needs a rebuild).
        """
        require_capability(
            adapter, "get_model_info", "Active adapter does not support get_model_info"
        )
        result = await adapter.get_model_info()
        require_success(result, "Failed to get model info")
        return {
            "status": "success",
            "model_info": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def list_features(input_data: ListFeaturesInput) -> dict[str, Any]:
        """List the feature tree of the active part or assembly, in tree order (oldest first).

        Use it before editing a model, to find a feature's exact name for
        `delete_feature`, `suppress_feature` or `rename_feature`. Keep the reply
        short: `include_standard: false` drops the folders, origin and default
        planes every tree has, `types` keeps only some kinds (e.g. ["Extrusion",
        "Cut", "Fillet"]) and `last` only the newest N; they apply in that order.
        For an assembly it also lists each component's features, down to
        `max_assembly_depth` levels (0: the assembly's own tree only). Needs: an
        open part or assembly. Read-only.
        Returns: `features` (each with `name`, `type`, `suppressed` and, in an
        assembly, `component`), `count`, `total` (before the filters) and, when
        components are listed, `assembly_tree`, the same list grouped by component.
        Up to 50 features come back: a longer list has `truncated`, `full_count`
        and `next_offset` (pass it as `offset`).

        Args:
            input_data: What to list. Nothing is required: `include_suppressed`
                (off), `max_assembly_depth` (2) and `include_standard` (on) have
                defaults; `types` and `last` are off unless given.

        Returns:
            dict[str, Any]: The feature list.
        """
        input_data = _coerce_input(ListFeaturesInput, input_data)
        require_capability(
            adapter, "list_features", "Active adapter does not support list_features"
        )
        result = await adapter.list_features(
            include_suppressed=input_data.include_suppressed,
            max_assembly_depth=input_data.max_assembly_depth,
        )
        require_success(result, "Failed to list features")
        rows = list(result.data or [])
        features = filter_features(
            rows,
            include_standard=input_data.include_standard,
            types=input_data.types,
            last=input_data.last,
        )
        features, notes = page(features, input_data.limit, input_data.offset)
        reply: dict[str, Any] = {
            "status": "success",
            "features": features,
            "count": len(features),
            "total": len(rows),
            **notes,
        }
        # A part's tree is just ``features`` again; the grouped view is only
        # worth its size when there are components to group by.
        if any(row.get("component") is not None for row in rows):
            reply["assembly_tree"] = build_component_tree(features)
        reply["execution_time"] = result.execution_time
        return reply

    @mcp.tool()
    async def get_selected_entities() -> dict[str, Any]:
        """Describe the faces, edges and vertices selected in the SolidWorks window right now.

        Use it when the user has clicked something and says "this face": it reads the
        selection instead of guessing from a screenshot. To select edges yourself, use
        `select_face_edges`. Needs: an open document. Read-only. Returns: `entities`
        (each with `index` and `type`; a face adds `bounding_box_mm`, `center_mm`,
        `area_mm2` and `normal` when flat, an edge `start_mm`, `end_mm` and
        straight-line `length_mm`, a vertex `point_mm`) and `count`.
        """
        require_capability(
            adapter,
            "get_selected_entities",
            "Active adapter does not support get_selected_entities",
        )
        result = await adapter.get_selected_entities()
        require_success(result, "Failed to get selected entities")
        return {
            "status": "success",
            "entities": result.data or [],
            "count": len(result.data or []),
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def classify_feature_tree(
        input_data: ClassifyFeatureTreeInput,
    ) -> dict[str, Any]:
        """Classify the active model's kind (part, sheet metal, assembly, drawing and so on) from its feature tree, and suggest how to work on it.

        Use it before rebuilding or editing an unfamiliar model, to pick a workflow. It
        reads the model unless you pass `model_info` and `features` you already have
        (from `get_model_info` and `list_features`). Needs: an open document, unless
        both are passed. Read-only. Returns: `classification` with `family`,
        `recommended_workflow`, `confidence`, `needs_vba`, `evidence`, `warnings`,
        `next_actions` and `feature_count`, plus the `model_info` and `features` used.

        Args:
            input_data: What to classify. Nothing is required: pass `model_info`
                and `features` to classify them without reading the model;
                `include_suppressed` is off by default.

        Returns:
            dict[str, Any]: The classification.
        """
        input_data = _coerce_input(ClassifyFeatureTreeInput, input_data)
        model_info = input_data.model_info
        features = input_data.features
        execution_time = 0.0

        if model_info is None and hasattr(adapter, "get_model_info"):
            model_result = await adapter.get_model_info()
            if model_result.is_success:
                model_info = model_result.data
                execution_time = max(execution_time, model_result.execution_time or 0.0)

        if features is None:
            if hasattr(adapter, "list_features"):
                feature_result = await adapter.list_features(
                    include_suppressed=input_data.include_suppressed
                )
                if feature_result.is_success:
                    features = feature_result.data or []
                    execution_time = max(
                        execution_time, feature_result.execution_time or 0.0
                    )
                else:
                    raise ToolOperationError(
                        feature_result.error
                        or "Failed to list features for classification"
                    )
            else:
                raise UnsupportedOperationError(
                    "Active adapter does not support list_features"
                )

        classification = classify_feature_tree_snapshot(model_info, features or [])  # type: ignore[arg-type]
        return {
            "status": "success",
            "classification": classification,
            "model_info": model_info or {},
            "features": features or [],
            "execution_time": execution_time,
        }

    @mcp.tool()
    async def list_configurations() -> dict[str, Any]:
        """List the names of the active model's configurations, and which one is active.

        Use it to see which configurations a part or assembly has; change them with
        `manage_configurations`. Needs: an open part or assembly. Read-only. Returns:
        `configurations` (names), `count` and `active` (null when unreadable).
        """
        require_capability(
            adapter,
            "list_configurations",
            "Active adapter does not support list_configurations",
        )
        result = await adapter.list_configurations()
        require_success(result, "Failed to list configurations")
        metadata = result.metadata if isinstance(result.metadata, dict) else {}
        return {
            "status": "success",
            "configurations": result.data or [],
            "count": len(result.data or []),
            "active": metadata.get("active"),
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def manage_configurations(
        input_data: ManageConfigurationsInput,
    ) -> dict[str, Any]:
        """Add, activate, rename or delete a configuration of the active part or assembly.

        Use it to keep variants in one file, such as an assembly at rest and pressed:
        `add` copies the active configuration and activates the copy; then change
        values with `set_dimension` or `suppress_feature` and their
        `configurations`. SolidWorks can't delete the active configuration. Needs: an
        open part or assembly. Changes: the model's configurations. Returns: `data`
        with `configuration`, `active`, `previously_active` and `configurations`.

        Args:
            input_data: `action` and `name` are required; `new_name` for rename.

        Returns:
            dict[str, Any]: The configurations afterwards.
        """
        input_data = _coerce_input(ManageConfigurationsInput, input_data)
        require_capability(
            adapter,
            "manage_configurations",
            "Active adapter does not support manage_configurations",
        )
        result = await adapter.manage_configurations(
            input_data.action, input_data.name, input_data.new_name
        )
        require_success(result, f"Failed to {input_data.action} the configuration")
        data = result.data if isinstance(result.data, dict) else {}
        done = {
            "add": "Added",
            "activate": "Activated",
            "rename": "Renamed",
            "delete": "Deleted",
        }[input_data.action]
        message = f"{done} configuration {input_data.name}"
        if input_data.action == "rename":
            message += f" to {data.get('configuration')}"
        message += f"; {data.get('active')} is active"
        return {
            "status": "success",
            "message": message,
            "data": data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def manage_file_properties(input_data: FileOperationInput) -> dict[str, Any]:
        """Read or change the file-level properties of a SolidWorks file on disk.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. To read or
        set custom properties on the active model today, use `get_custom_properties` and
        `set_custom_property`. Changes: once available, the file's properties. Returns:
        once available, the properties under `data`.

        Args:
            input_data: The operation. `operation` is required; `file_path` or
                `source_path`, `properties` and `include_system` have defaults.

        Returns:
            dict[str, Any]: The properties, or a `not_supported` error.
        """
        input_data = _coerce_input(FileOperationInput, input_data)
        require_capability(
            adapter,
            "manage_file_properties",
            "Active adapter does not support manage_file_properties; "
            f"no {input_data.operation} operation was performed.",
        )
        result = await adapter.manage_file_properties(input_data.model_dump())
        require_success(result, "Failed to manage file properties")
        return {
            "status": "success",
            "message": "File properties managed successfully",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def convert_file_format(input_data: FormatConversionInput) -> dict[str, Any]:
        """Convert a SolidWorks file on disk to another format without opening it first.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. Today, open
        the file with `open_model` and use `save_as` or an `export_*` tool such as
        `export_step`. Changes: once available, writes the converted file. Returns: once
        available, the converted file under `data`.

        Args:
            input_data: The conversion. `source_file` and `target_format` are
                required; `target_file`, `quality` and `units` have defaults.

        Returns:
            dict[str, Any]: The conversion, or a `not_supported` error.
        """
        input_data = _coerce_input(FormatConversionInput, input_data)
        require_capability(
            adapter,
            "convert_file_format",
            "Active adapter does not support convert_file_format; "
            f"{input_data.source_file} was not converted.",
        )
        result = await adapter.convert_file_format(input_data.model_dump())
        require_success(result, "Failed to convert file format")
        return {
            "status": "success",
            "message": "File converted successfully",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def batch_file_operations(input_data: FileOperationInput) -> dict[str, Any]:
        """Copy, move, rename or delete SolidWorks files on disk in one call.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. To copy an
        assembly with every part it uses, use `pack_and_go_assembly`. Changes: once
        available, copies, moves, renames or deletes files. Returns: once available, a
        per-file result under `data`.

        Args:
            input_data: The operation. `operation` (copy, move, delete or rename) is
                required; `source_path`, `target_path` and `parameters` have
                defaults.

        Returns:
            dict[str, Any]: The results, or a `not_supported` error.
        """
        input_data = _coerce_input(FileOperationInput, input_data)
        require_capability(
            adapter,
            "batch_file_operations",
            "Active adapter does not support batch_file_operations; "
            f"no {input_data.operation} batch operation was performed.",
        )
        result = await adapter.batch_file_operations(input_data.model_dump())
        require_success(result, "Failed to run batch file operations")
        return {
            "status": "success",
            "message": "Batch file operations completed successfully",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def load_part(input_data: LoadPartInput) -> dict[str, Any]:
        """Open a part (.sldprt) from disk and make it the active document.

        Use it to start work on an existing part; for any document type, use
        `open_model`, and to switch to a document that is already open, use
        `activate_document`. A path that isn't a .sldprt is refused. Needs: the file on
        disk. Changes: opens the part (no file is written). Returns: `model` with
        `name`, `type`, `path` and `configuration`.

        Args:
            input_data: The part. `file_path` (a .sldprt) is required.

        Returns:
            dict[str, Any]: The opened part.
        """
        input_data = _coerce_input(LoadPartInput, input_data)
        # Ensure file path ends with .sldprt
        file_path = input_data.file_path
        if not file_path.lower().endswith(".sldprt"):
            raise InvalidInputError(f"File must be a .sldprt part file: {file_path}")

        result = await adapter.open_model(file_path)
        require_success(result, context="Failed to load part")
        model = result.data
        title = _result_value(model, "title", "name", default=file_path)
        path = _result_value(model, "path", "file_path", default=file_path)
        configuration = _result_value(model, "configuration", default="Default")
        return _with_open_warning(
            {
                "status": "success",
                "message": f"Loaded part: {title}",
                "model": {
                    "name": title,
                    "type": "Part",
                    "path": path,
                    "configuration": configuration,
                },
                "execution_time": result.execution_time,
            },
            result,
        )

    @mcp.tool()
    async def load_assembly(input_data: LoadAssemblyInput) -> dict[str, Any]:
        """Open an assembly (.sldasm) from disk and make it the active document.

        Use it to start work on an existing assembly; for any document type, use
        `open_model`, and to switch to a document that is already open, use
        `activate_document`. A path that isn't a .sldasm is refused. Needs: the file on
        disk. Changes: opens the assembly (no file is written). Returns: `model` with
        `name`, `type`, `path` and `configuration`.

        Args:
            input_data: The assembly. `file_path` (a .sldasm) is required.

        Returns:
            dict[str, Any]: The opened assembly.
        """
        input_data = _coerce_input(LoadAssemblyInput, input_data)
        # Ensure file path ends with .sldasm
        file_path = input_data.file_path
        if not file_path.lower().endswith(".sldasm"):
            raise InvalidInputError(
                f"File must be a .sldasm assembly file: {file_path}"
            )

        result = await adapter.open_model(file_path)
        require_success(result, context="Failed to load assembly")
        model = result.data
        title = _result_value(model, "title", "name", default=file_path)
        path = _result_value(model, "path", "file_path", default=file_path)
        configuration = _result_value(model, "configuration", default="Default")
        return _with_open_warning(
            {
                "status": "success",
                "message": f"Loaded assembly: {title}",
                "model": {
                    "name": title,
                    "type": "Assembly",
                    "path": path,
                    "configuration": configuration,
                },
                "execution_time": result.execution_time,
            },
            result,
        )

    @mcp.tool()
    async def save_part(input_data: SavePartInput | None = None) -> dict[str, Any]:
        """Save the active part in place, or as a new .sldprt with the target path checked first.

        Before writing to a new path it checks the folder exists and is writable,
        changes the extension to .sldprt, and refuses an existing file unless
        `overwrite` is on. For an assembly, use `save_assembly`; for other formats, use
        `save_as` or an `export_*` tool. Needs: an open, active part. Changes: writes
        the part file. Returns: `file_path` when saved to a new path.

        Args:
            input_data: The save. Nothing is required: give `file_path` for a new
                path or omit it to save in place; `overwrite` is off.

        Returns:
            dict[str, Any]: The save result.
        """
        if input_data is None:
            input_data = SavePartInput()
        else:
            input_data = _coerce_input(SavePartInput, input_data)

        # If file_path provided, use save_as; otherwise use regular save
        if input_data.file_path:
            file_path = _prepare_save_target(
                input_data.file_path,
                required_extension=".sldprt",
                overwrite=input_data.overwrite,
            )

            result = await adapter.save_file(file_path)
            require_success(result, context="Failed to save part")
            return {
                "status": "success",
                "message": f"Part saved as: {file_path}",
                "file_path": file_path,
                "execution_time": result.execution_time,
            }
        else:
            # Save to current location
            result = await adapter.save_file(None)
            require_success(result, context="Failed to save part")
            return {
                "status": "success",
                "message": "Part saved successfully",
                "execution_time": result.execution_time,
            }

    @mcp.tool()
    async def save_assembly(
        input_data: SaveAssemblyInput | None = None,
    ) -> dict[str, Any]:
        """Save the active assembly in place, or as a new .sldasm, optionally copying the parts it uses alongside.

        Before writing to a new path it checks the folder exists and is writable,
        changes the extension to .sldasm, and refuses an existing file unless
        `overwrite` is on. With `include_references`, it instead copies the assembly
        file as last saved, and the files it references, into the new folder; unsaved
        changes are left out and references are not updated. For a self-contained copy,
        use `pack_and_go_assembly`. Needs: an open, active assembly, saved once for
        `include_references`. Changes: writes the assembly file and its modified
        parts, without SolidWorks dialogs (or, with `include_references`, copies).
        If saving would overwrite the user's own modified part files, nothing is
        written and the error is `confirmation_required` with the files in
        `data.files`: ask the user, then call again with
        `overwrite_modified_references: true`. Returns: `file_path` and
        `saved_references`, plus `copied_files` and `missing_source_files` when
        copying references.

        Args:
            input_data: The save. Nothing is required: give `file_path` for a new
                path or omit it to save in place; `overwrite`,
                `include_references` and `overwrite_modified_references` are off.

        Returns:
            dict[str, Any]: The save result.
        """
        if input_data is None:
            input_data = SaveAssemblyInput()
        else:
            input_data = _coerce_input(SaveAssemblyInput, input_data)

        # If file_path provided, use save_as; otherwise use regular save
        if input_data.file_path:
            file_path = _prepare_save_target(
                input_data.file_path,
                required_extension=".sldasm",
                overwrite=input_data.overwrite,
            )

            if input_data.include_references:
                return _copy_active_assembly_with_references(file_path)

            result = await adapter.save_file(
                file_path, input_data.overwrite_modified_references
            )
            require_success(result, context="Failed to save assembly")
            return {
                "status": "success",
                "message": f"Assembly saved as: {file_path}",
                "file_path": file_path,
                "saved_references": _saved_references(result.data),
                "execution_time": result.execution_time,
            }
        else:
            # Save to current location
            result = await adapter.save_file(
                None, input_data.overwrite_modified_references
            )
            require_success(result, context="Failed to save assembly")
            return {
                "status": "success",
                "message": "Assembly saved successfully",
                "saved_references": _saved_references(result.data),
                "execution_time": result.execution_time,
            }

    @mcp.tool()
    async def pack_and_go_assembly(
        input_data: PackAndGoInput | None = None,
    ) -> dict[str, Any]:
        """Copy an assembly and every part it references into one folder, with the references updated (SolidWorks Pack and Go).

        Use it to hand over or archive an assembly as a self-contained folder. It
        refuses a folder that already has files unless `overwrite` is on, and can add an
        isometric PNG preview. Needs: the .sldasm on disk. Changes: writes the copies
        into `target_dir`, creating it if needed. Returns: `source_assembly`,
        `target_dir`, `copied_files`, `source_files`, `all_files_saved` and, with a
        preview, `preview_image`.

        Args:
            input_data: The copy. `source_path` (a .sldasm) and `target_dir` are
                required; `export_preview` and `overwrite` are off.

        Returns:
            dict[str, Any]: The files copied.
        """
        if input_data is None:
            input_data = PackAndGoInput(source_path="", target_dir="")
        else:
            input_data = _coerce_input(PackAndGoInput, input_data)

        from pathlib import Path as _Path

        source = _Path(input_data.source_path)
        out_dir = _Path(input_data.target_dir)

        if not source.exists():
            raise ToolOperationError(f"Source assembly not found: {source}")

        if not source.suffix.lower() == ".sldasm":
            raise InvalidInputError(
                f"source_path must be a .sldasm file, got: {source.suffix}"
            )

        if not input_data.overwrite and out_dir.exists() and any(out_dir.iterdir()):
            raise InvalidInputError(
                f"target_dir already contains files: {out_dir}. "
                "Set overwrite=True to replace them."
            )

        result = await adapter.pack_and_go_assembly(  # type: ignore[attr-defined]
            source_path=str(source),
            target_dir=str(out_dir),
        )

        require_success(result)

        report: dict[str, Any] = {
            "status": "success",
            "method": "native_pack_and_go",
            "execution_time": result.execution_time,
            **result.data,
        }

        if input_data.export_preview:
            preview_path = out_dir / "assembly_preview.png"
            img_result = await adapter.export_image(
                {
                    "file_path": str(preview_path),
                    "format_type": "png",
                    "width": 1600,
                    "height": 1000,
                    "view_orientation": "isometric",
                }
            )
            report["preview_image"] = (
                str(preview_path) if img_result.is_success else None
            )

        return report

    @mcp.tool()
    async def list_references(input_data: ListReferencesInput) -> dict[str, Any]:
        """List the files a part, assembly or drawing references, read from the file without opening it.

        Use it to see what a file needs before opening, moving or sending it, and
        which references are broken: each says whether its file is still there and,
        when it isn't, whether a file of that name sits beside the referencing
        file, where SolidWorks would find it. A file on a network host that
        doesn't answer is never looked at (`exists` null, `host_unreachable`). To
        move or rename a file and keep its users working, use `move_document`.
        Needs: SolidWorks running and the file on disk; it doesn't have to be open.
        Read-only. Returns: `data` with `file`, `references` (each with `name`,
        `path` as saved in the file, `type`, `exists`, `read_only` or
        `found_beside`), `count`, `missing`, `unreachable` and `unreachable_hosts`.

        Args:
            input_data: The file. `file_path` is required; `traverse` is off.

        Returns:
            dict[str, Any]: The file's references.
        """
        input_data = _coerce_input(ListReferencesInput, input_data)
        require_capability(
            adapter,
            "list_references",
            "The active adapter cannot read file references; nothing was read.",
        )
        result = await adapter.list_references(
            input_data.file_path, input_data.traverse
        )
        require_success(result, context="Failed to list references")
        data = result.data if isinstance(result.data, dict) else {}
        missing = data.get("missing") or []
        unreachable = data.get("unreachable") or []
        hosts = ", ".join(f"\\\\{h}" for h in data.get("unreachable_hosts") or [])
        reply: dict[str, Any] = {
            "status": "success",
            "message": (
                f"{data.get('count', 0)} reference(s)"
                + (f", {len(missing)} missing" if missing else "")
                + (f", {len(unreachable)} on {hosts}" if unreachable else "")
                + ("" if missing or unreachable else ", all found")
            ),
            "data": data,
            "execution_time": result.execution_time,
        }
        if unreachable:
            reply["warning"] = (
                f"{hosts} didn't answer, so {len(unreachable)} file(s) there were "
                "not looked at. Opening this file would make SolidWorks wait on "
                "each, about 220 s: open_model refuses it unless "
                "missing_references is 'skip' (open without them) or 'search'."
            )
        return reply

    @mcp.tool()
    async def move_document(input_data: MoveDocumentInput) -> dict[str, Any]:
        """Move or rename a part, sub-assembly or drawing file and repoint the documents that use it.

        Use it instead of moving the file in Explorer, which breaks every assembly
        and drawing that uses it. A dry run by default: it lists the documents that
        would be repointed and what stops the move; `dry_run: false` moves it. The
        users are found among `referencing_documents` and the SolidWorks files in
        `search_folders` (the source's folder when left out); one elsewhere is not
        found, so name it or its folder. It refuses a source or user open in
        SolidWorks, a source another program holds open, a folder it can't
        write, a read-only user and a destination that exists, and warns about a
        cloud-sync folder. Changes: with dry_run false, moves the file
        (MoveDocument, or a plain file move when SolidWorks refuses a closed one)
        and rewrites each user's reference (ReplaceReferencedDocument); if a
        rewrite fails, the move is undone. Returns: `data` with `source`,
        `destination`, `users`, `blocked`, `warnings`, `would_update` and
        `can_move` (dry run), or `moved`, `method` and `updated` (each `verified`
        from the file).

        Args:
            input_data: The move. `source` and `destination` are required;
                `dry_run` is on.

        Returns:
            dict[str, Any]: The plan, or what was moved and repointed.
        """
        input_data = _coerce_input(MoveDocumentInput, input_data)
        require_capability(
            adapter,
            "move_document",
            "The active adapter cannot move documents; nothing was moved.",
        )
        result = await adapter.move_document(
            input_data.source,
            input_data.destination,
            input_data.referencing_documents,
            input_data.search_folders,
            input_data.dry_run,
        )
        require_success(result, context="Failed to move the document")
        data = result.data if isinstance(result.data, dict) else {}
        users = data.get("users") or []
        reply: dict[str, Any] = {
            "status": "success",
            "data": data,
            "execution_time": result.execution_time,
        }
        if data.get("dry_run", True):
            reply["message"] = (
                f"Dry run: moving {data.get('source')} to {data.get('destination')} "
                f"would repoint {len(users)} document(s); nothing was changed"
            )
        else:
            method = str(data.get("method") or "")
            how = f" by {method}" if method.startswith("file move") else ""
            reply["message"] = (
                f"Moved {data.get('source')} to {data.get('destination')}{how} and "
                f"repointed {len(data.get('updated') or [])} document(s)"
            )
        warnings = []
        if data.get("blocked"):
            warnings.append(
                "It can't be moved yet: "
                + "; ".join(f"{b['path']} {b['reason']}" for b in data["blocked"])
                + "."
            )
        warnings += [str(w) for w in data.get("warnings") or []]
        if data.get("scan_truncated"):
            warnings.append(
                "The search folders hold too many files: only the first ones were "
                "checked, so some documents that use it may be missed. Name them in "
                "referencing_documents, or search a smaller folder."
            )
        unverified = [u["path"] for u in data.get("updated") or [] if not u["verified"]]
        if unverified:
            warnings.append(
                "SolidWorks repointed these, but reading them back did not show the "
                f"new path: {', '.join(unverified)}; open one to check."
            )
        if warnings:
            reply["warning"] = " ".join(warnings)
        return reply

    @mcp.tool()
    async def list_open_documents(
        input_data: ListOpenDocumentsInput | None = None,
    ) -> dict[str, Any]:
        """List every document open in SolidWorks and say which one is active.

        Use it before `activate_document`, or when tool calls seem to act on the wrong
        document. With `check_hidden` it also finds documents SolidWorks still has
        loaded with no window, such as parts left by an assembly that was closed (their
        `~$` lock files stay); `close_model` with `close_leftovers` closes them. Needs:
        SolidWorks running. Read-only. Returns: `documents` (each with `title`, `path`,
        `type` and `is_active`; with `check_hidden` also `visible`, `modified`,
        `used_by`, `leftover` and `lock_file`), `count` and, with `check_hidden`,
        `leftovers`.

        Args:
            input_data: Optional. `check_hidden` (default false) adds the checks
                of documents loaded without a window.

        Returns:
            dict[str, Any]: The documents.
        """
        input_data = _coerce_input(ListOpenDocumentsInput, input_data or {})
        if input_data.check_hidden:
            require_capability(
                adapter,
                "list_loaded_documents",
                "The active adapter can't check documents loaded without a window.",
            )
            loaded = await adapter.list_loaded_documents()
            require_success(loaded, context="Failed to list loaded documents")
            data = loaded.data if isinstance(loaded.data, dict) else {}
            docs = list(data.get("documents") or [])
            leftovers = list(data.get("leftovers") or [])
        else:
            result = await adapter.list_open_documents()
            require_success(result, context="Failed to list open documents")
            loaded = result
            docs = result.data if isinstance(result.data, list) else []
            leftovers = None
        active = next((d.get("title") for d in docs if d.get("is_active")), None)
        reply: dict[str, Any] = {
            "status": "success",
            "message": (
                f"{len(docs)} document(s) open"
                + (f"; active: {active}" if active else "")
                + (f"; {len(leftovers)} left over with no window" if leftovers else "")
            ),
            "documents": docs,
            "count": len(docs),
            "execution_time": loaded.execution_time,
        }
        if leftovers is not None:
            reply["leftovers"] = leftovers
        return reply

    @mcp.tool()
    async def activate_document(
        input_data: ActivateDocumentInput,
    ) -> dict[str, Any]:
        """Make an already-open document the active one, so the next tools act on it.

        Match it by window title, full path or file name (not case-sensitive); see
        `list_open_documents`. To open a file that isn't open yet, use `open_model`. A
        part an assembly loaded, with no window of its own, is opened first. Needs:
        the document open in SolidWorks. Changes: the active document. Returns: `data`
        with `activated` (the title), `verified` (read back from SolidWorks; null when
        it couldn't be read) and `opened_window`, and `open_documents` (`title`,
        `type`, `active`, `modified`). No match is an error that lists the open
        documents; a name that two match (a part and an assembly with one title)
        is refused, naming each by file name.

        Args:
            input_data: The document. `title_or_path` is required.

        Returns:
            dict[str, Any]: The activated document.
        """
        input_data = _coerce_input(ActivateDocumentInput, input_data)
        result = await adapter.activate_document(
            input_data.title_or_path, list_documents=True
        )
        require_success(result, context="Failed to activate document")
        data = result.data if isinstance(result.data, dict) else {}
        activated = data.get("activated", input_data.title_or_path)
        message = f"Activated {activated}"
        if data.get("verified") is None:
            message += " (could not be read back to confirm)"
        return with_open_documents(
            {
                "status": "success",
                "message": message,
                "data": data,
                "execution_time": result.execution_time,
            },
            result,
        )

    @mcp.tool()
    async def save_body_as_part(
        input_data: SaveBodyAsPartInput,
    ) -> dict[str, Any]:
        """Save one solid body of the active multibody part as a new part file (Insert > Features > Save Bodies).

        Use it to split a multibody part into parts, e.g. after `create_extrusion`
        without merging. To update parts a Save Bodies feature already wrote, use
        `resplit_bodies`. Needs: an open, active part with the named body and an
        existing target folder; a file already there is replaced unless SolidWorks has
        it loaded. Changes: adds a Save Bodies feature to the part and writes the new
        .sldprt; an untitled assembly SolidWorks opens for it is closed and the part is
        made active again. The file is read back, so a SolidWorks dialog the server
        cancelled is only a `warning` when the file holds the body. Returns: `data` with
        `body`, `file_path`, `feature`, `solid_bodies` (every body name, to correct a
        wrong one), `file_check` (`holds_body`, `volume_mm3`) and `closed_documents`,
        and `open_documents` (`title`, `type`, `active`, `modified`).

        Args:
            input_data: The body. `body_name` and `file_path` (a .sldprt) are
                required; `assembly_path` is optional.

        Returns:
            dict[str, Any]: The file written.
        """
        require_capability(
            adapter,
            "save_body_as_part",
            "Active adapter does not support save_body_as_part; no file was written.",
        )
        input_data = _coerce_input(SaveBodyAsPartInput, input_data)
        result = await adapter.save_body_as_part(
            input_data.body_name,
            input_data.file_path,
            input_data.assembly_path,
            list_documents=True,
        )
        require_success(result, context="Failed to save body as part")
        data = result.data if isinstance(result.data, dict) else {}
        reply = {
            "status": "success",
            "message": (
                f"Saved body {input_data.body_name} to "
                f"{data.get('file_path', input_data.file_path)}"
            ),
            "data": data,
            "execution_time": result.execution_time,
        }
        return with_open_documents(_with_open_warning(reply, result), result)

    @mcp.tool()
    async def list_save_bodies(
        input_data: SaveBodiesFeatureInput | None = None,
    ) -> dict[str, Any]:
        """Read the active part's Save Bodies features: each body and the part file it is saved to.

        Use it before `edit_save_bodies` or `resplit_bodies`, to see which files a
        multibody master writes and what can be changed. Needs: an open, active part.
        Read-only. Returns: `features`, each with `feature`, `bodies` (`body`,
        `file_path`, `consumed`, `exists`, `lock_file`), `assembly_path`,
        `consume_body`, `copy_custom_properties` and `settable` (what
        `edit_save_bodies` can change).

        Args:
            input_data: Optional. `feature_name` reads one feature; left out, all.

        Returns:
            dict[str, Any]: The features.
        """
        require_capability(
            adapter, "get_save_bodies", "The active adapter can't read Save Bodies."
        )
        input_data = _coerce_input(SaveBodiesFeatureInput, input_data or {})
        result = await adapter.get_save_bodies(input_data.feature_name)
        require_success(result, context="Failed to read Save Bodies")
        data = result.data if isinstance(result.data, dict) else {}
        features = list(data.get("features") or [])
        bodies = sum(len(f.get("bodies") or []) for f in features)
        return {
            "status": "success",
            "message": f"{len(features)} Save Bodies feature(s), {bodies} body file(s)",
            "features": features,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def edit_save_bodies(input_data: EditSaveBodiesInput) -> dict[str, Any]:
        """Change a Save Bodies feature's options: its assembly, consuming bodies, properties.

        Use it to stop or start the feature making an assembly, or to change whether
        it consumes its bodies or copies custom properties; `list_save_bodies` shows
        what it holds. `files` (a body's new file) is refused: SolidWorks ignored that
        change, so delete the feature and call `save_body_as_part` with the new path.
        Needs: an open, active part with the feature. Changes: edits the feature and
        checks it reads back as asked. An untitled assembly SolidWorks opens is
        closed. Returns: `data` with `changed`, `definition` (the feature read back)
        and `closed_documents`.

        Args:
            input_data: The change. `feature_name` and at least one of `files`,
                `assembly_path`, `consume_body` or `copy_custom_properties` are
                required.

        Returns:
            dict[str, Any]: The feature after the change.
        """
        require_capability(
            adapter, "edit_save_bodies", "The active adapter can't edit Save Bodies."
        )
        input_data = _coerce_input(EditSaveBodiesInput, input_data)
        result = await adapter.edit_save_bodies(
            input_data.feature_name, input_data.changes()
        )
        require_success(result, context="Failed to edit Save Bodies")
        data = result.data if isinstance(result.data, dict) else {}
        reply = {
            "status": "success",
            "message": f"Changed {input_data.feature_name}: {', '.join(data.get('changed') or [])}",
            "data": data,
            "execution_time": result.execution_time,
        }
        return _with_open_warning(reply, result)

    @mcp.tool()
    async def resplit_bodies(
        input_data: SaveBodiesFeatureInput | None = None,
    ) -> dict[str, Any]:
        """Update the part files a multibody master's Save Bodies features already wrote, in place.

        Use it after changing the master, to bring its derived parts up to date without
        new file names or dialogs; for a new body, use `save_body_as_part`. Each part
        file is opened silently, rebuilt from the master, saved silently and closed
        again, so assemblies that use it keep working. A part with unsaved changes is
        left alone (`kept_modified`). Needs: the master open and active. Changes:
        overwrites those part files. Returns: `data` with `files` (each `feature`,
        `body`, `file_path` and `status`: `updated` with `holds_body`, `missing`,
        `kept_modified` or `failed` with `error`) and `counts`.

        Args:
            input_data: Optional. `feature_name` updates one feature's files; left
                out, all of them.

        Returns:
            dict[str, Any]: Each file's outcome.
        """
        require_capability(
            adapter, "resplit_bodies", "The active adapter can't update Save Bodies."
        )
        input_data = _coerce_input(SaveBodiesFeatureInput, input_data or {})
        result = await adapter.resplit_bodies(input_data.feature_name)
        require_success(result, context="Failed to update the Save Bodies files")
        data = result.data if isinstance(result.data, dict) else {}
        files = list(data.get("files") or [])
        updated = [f for f in files if f.get("status") == "updated"]
        if files and not updated:
            raise ToolOperationError(
                "No part file was updated; see each file's status in `data`.",
                result.execution_time,
                data,
            )
        reply = {
            "status": "success",
            "message": f"Updated {len(updated)} of {len(files)} part file(s)",
            "data": data,
            "execution_time": result.execution_time,
        }
        wrong = [f["file_path"] for f in updated if f.get("holds_body") is False]
        others = [f for f in files if f.get("status") != "updated"]
        notes = []
        if wrong:
            notes.append(
                f"These files don't hold their body's volume after the update: "
                f"{', '.join(wrong)}; open one to check."
            )
        if others:
            notes.append(f"{len(others)} file(s) were not updated; see their `status`.")
        if notes:
            reply["warning"] = " ".join(notes)
        return _with_open_warning(reply, result)

    @mcp.tool()
    async def import_model(input_data: ImportModelInput) -> dict[str, Any]:
        """Import a STEP, IGES, Parasolid or STL file as a new part, as bodies of the active part, or as a component.

        Use it to bring a supplier's model in as a reference. It is saved as a
        .SLDPRT (beside the file unless `save_path`; one there is kept unless
        `overwrite`), with 3D Interconnect off and an assembly made one multibody
        part. STL has no units: give `stl_units` (mm). An STL is read first, and a
        solid or surface of over `max_triangles` triangles refused. Changes:
        writes the .SLDPRT and opens it, or inserts it (`insert_part`,
        `insert_component`). Returns: `data` with `file_path`, `bodies` (`kind`,
        `volume_mm3` or `area_mm2`), `body_counts`, `volume_mm3`, `features`,
        `stl` (`units`, `mesh`), and `inserted` or `component`.

        Args:
            input_data: The import. `file_path` is required.

        Returns:
            dict[str, Any]: The part written and what it holds.
        """
        input_data = normalize_input(input_data, ImportModelInput)
        require_capability(
            adapter, "import_model", "The active adapter can't import files."
        )
        into = IMPORT_INTO[input_data.into]
        result = await adapter.import_model(
            input_data.file_path,
            input_data.save_path,
            into=into,
            overwrite=input_data.overwrite,
            stl_units=input_data.stl_units,
            stl_kind=input_data.stl_kind,
            max_triangles=input_data.max_triangles,
        )
        require_success(result, context="Failed to import the file")
        data = dict(result.data or {})
        data["features"] = imported_features(data.get("features"))
        warnings = import_warnings(data, input_data.stl_kind)
        path = str(data.get("file_path"))
        elapsed = result.execution_time or 0.0
        if into is not None:
            if into == "part":
                inserted = await adapter.insert_part(path, None, input_data.at_mm)
                what, key = "inserting its bodies", "inserted"
            else:
                x, y, z = input_data.at_mm or [0.0, 0.0, 0.0]
                inserted = await adapter.insert_component(path, x, y, z)
                what, key = "inserting it as a component", "component"
            if not inserted.is_success:
                raise ToolOperationError(
                    f"Imported {input_data.file_path} as {path}, but {what} "
                    f"failed: {inserted.error}",
                    inserted.execution_time,
                    {"import": data},
                )
            data[key] = inserted.data
            elapsed += inserted.execution_time or 0.0
            added = inserted.data if isinstance(inserted.data, dict) else {}
            if (added.get("placement") or {}).get("placed") is False:
                warnings.append(
                    "The component is in the assembly, but its origin could not "
                    "be put where asked; mate it into place."
                )
        counts = data.get("body_counts") or {}
        units = f", read as {input_data.stl_units}" if data.get("stl") else ""
        reply: dict[str, Any] = {
            "status": "success",
            "message": (
                f"Imported {Path(input_data.file_path).name} as {path}: "
                f"{counts.get('solid', 0)} solid and {counts.get('surface', 0)} "
                f"surface bodies{units}"
            ),
            "data": data,
            "execution_time": elapsed,
        }
        if warnings:
            reply["warning"] = " ".join(warnings)
        return _with_open_warning(reply, result)

    tool_count = 26  # Total number of registered tools in this module
    return tool_count
