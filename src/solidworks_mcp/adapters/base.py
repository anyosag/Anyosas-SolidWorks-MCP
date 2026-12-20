"""Base adapter interface for SolidWorks integration.

Defines the common interface that all SolidWorks adapters must implement, following the
adapter pattern from the original TypeScript implementation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class AdapterHealth(BaseModel):
    """Health status information for adapters.

    Attributes:
        average_response_time (float): The average response time value.
        connection_status (str): The connection status value.
        error_count (int): The error count value.
        healthy (bool): The healthy value.
        last_check (datetime): The last check value.
        metrics (dict[str, Any] | None): The metrics value.
        success_count (int): The success count value.
    """

    healthy: bool
    last_check: datetime
    error_count: int
    success_count: int
    average_response_time: float
    connection_status: str
    metrics: dict[str, Any] | None = None

    def __getitem__(self, key: str) -> Any:
        """Build internal getitem.

        Args:
            key (str): The key value.

        Returns:
            Any: The result produced by the operation.
        """
        if key == "status":
            return "healthy" if self.healthy else "unhealthy"
        if key == "connected":
            return self.connection_status == "connected"
        if key == "adapter_type":
            return (self.metrics or {}).get("adapter_type")
        if key == "version":
            return (self.metrics or {}).get("version", "mock-1.0")
        if key == "uptime":
            return (self.metrics or {}).get("uptime", 0.0)
        return self.model_dump().get(key)

    def __contains__(self, key: str) -> bool:
        """Build internal contains.

        Args:
            key (str): The key value.

        Returns:
            bool: True if contains, otherwise False.
        """
        legacy_keys = {"status", "connected", "adapter_type", "version", "uptime"}
        if key in legacy_keys:
            return True
        return key in self.model_dump()


class AdapterResultStatus(StrEnum):
    """Result status for adapter operations.

    Attributes:
        ERROR (Any): The error value.
        SUCCESS (Any): The success value.
        TIMEOUT (Any): The timeout value.
        WARNING (Any): The warning value.
    """

    SUCCESS = "success"
    ERROR = "error"
    WARNING = "warning"
    TIMEOUT = "timeout"


@dataclass
class AdapterResult[T]:
    """Result wrapper for adapter operations.

    Attributes:
        data (T | None): The data value.
        error (str | None): The error value.
        execution_time (float | None): The execution time value.
        metadata (dict[str, Any] | None): The metadata value.
        status (AdapterResultStatus): The status value.
    """

    status: AdapterResultStatus
    data: T | None = None
    error: str | None = None
    execution_time: float | None = None
    metadata: dict[str, Any] | None = None

    @property
    def is_success(self) -> bool:
        """Check if operation was successful.

        Returns:
            bool: True if success, otherwise False.
        """
        return self.status == AdapterResultStatus.SUCCESS

    @property
    def is_error(self) -> bool:
        """Check if operation had an error.

        Returns:
            bool: True if error, otherwise False.
        """
        return self.status == AdapterResultStatus.ERROR


# SolidWorks data models
class SolidWorksModel(BaseModel):
    """SolidWorks model information.

    Attributes:
        configuration (str | None): The configuration value.
        is_active (bool): The is active value.
        name (str): The name value.
        path (str): The path value.
        properties (dict[str, Any] | None): The properties value.
        type (str): The type value.
    """

    path: str
    name: str
    type: str  # "Part", "Assembly", "Drawing"
    is_active: bool
    configuration: str | None = None
    properties: dict[str, Any] | None = None

    def __getitem__(self, key: str) -> Any:
        """Build internal getitem.

        Args:
            key (str): The key value.

        Returns:
            Any: The result produced by the operation.
        """
        if key == "title":
            return self.name
        if key == "units":
            return (self.properties or {}).get("units")
        return self.model_dump().get(key)


class SolidWorksFeature(BaseModel):
    """SolidWorks feature information.

    Attributes:
        id (str | None): The id value.
        name (str): The name value.
        parameters (dict[str, Any] | None): The parameters value.
        parent (str | None): The parent value.
        properties (dict[str, Any] | None): The properties value.
        type (str): The type value.
    """

    name: str
    type: str
    id: str | None = None
    parent: str | None = None
    properties: dict[str, Any] | None = None
    parameters: dict[str, Any] | None = None

    def __getitem__(self, key: str) -> Any:
        """Build internal getitem.

        Args:
            key (str): The key value.

        Returns:
            Any: The result produced by the operation.
        """
        if self.parameters and key in self.parameters:
            return self.parameters.get(key)
        return self.model_dump().get(key)


class ExtrusionParameters(BaseModel):
    """Parameters for extrusion operations.

    Attributes:
        auto_select (bool): The auto select value.
        both_directions (bool): The both directions value.
        depth (float): The depth value.
        draft_angle (float): The draft angle value.
        end_condition (str): The end condition value.
        feature_scope (bool): The feature scope value.
        merge_result (bool): The merge result value.
        reverse_direction (bool): The reverse direction value.
        sketch_name (str | None): Explicit sketch to operate on. When set,
            callers (e.g. create_cut_extrude) must select exactly this
            sketch and fail with a clear error if it doesn't exist rather
            than silently falling back to some other sketch.
        thin_feature (bool): The thin feature value.
        thin_thickness (float | None): The thin thickness value.
        thin_side (str): Which side of the sketch a thin wall grows on:
            ``one_side``, ``other_side`` or ``mid_plane``.
        up_to_surface (str | None): The up to surface value.
        start_offset (float): Start the feature this many mm from the sketch
            plane instead of on it (``swStartOffset``): positive along the
            sketch normal, negative against it. 0 starts on the plane.
        draft_outward (bool): With ``draft_angle``, draft outward (the far
            end wider) instead of SolidWorks' default inward draft.
        regions (str | None): ``"all"`` builds from every region the sketch's
            contours enclose, which SolidWorks unions: contours that cross or
            touch make one solid, and a hole inside a contour is filled.
            None uses the sketch as it is.
    """

    depth: float
    draft_angle: float = 0.0
    draft_outward: bool = False
    start_offset: float = 0.0
    reverse_direction: bool = False
    both_directions: bool = False
    thin_feature: bool = False
    thin_thickness: float | None = None
    thin_side: str = "one_side"
    auto_fillet_corners: bool = False
    fillet_corners_radius: float = 0.0
    end_condition: str = "Blind"
    up_to_surface: str | None = None
    merge_result: bool = True
    feature_scope: bool = False
    auto_select: bool = True
    sketch_name: str | None = None
    regions: Literal["all"] | None = None


class RevolveParameters(BaseModel):
    """Parameters for revolve operations.

    Attributes:
        angle (float): The angle value.
        both_directions (bool): The both directions value.
        merge_result (bool): The merge result value.
        reverse_direction (bool): The reverse direction value.
        thin_feature (bool): The thin feature value.
        thin_thickness (float | None): The thin thickness value.
        sketch_name (str | None): The sketch to revolve, by its tree name;
            ``None`` for the sketch closed last.
        axis_entity (str | None): A reference axis to revolve about, by its
            tree name; ``None`` for the sketch's own centreline.
        cut (bool): Remove material (a cut-revolve) instead of adding it.
    """

    angle: float
    reverse_direction: bool = False
    both_directions: bool = False
    thin_feature: bool = False
    thin_thickness: float | None = None
    merge_result: bool = True
    sketch_name: str | None = None
    axis_entity: str | None = None
    cut: bool = False


class SweepParameters(BaseModel):
    """Parameters for sweep operations.

    Attributes:
        merge_result (bool): The merge result value.
        path (str): The path: a sketch, or a curve feature such as a helix.
        twist_along_path (bool): The twist along path value.
        twist_angle (float): The twist angle value.
        circular_profile_diameter (float | None): Sweep a circle of this
            diameter (mm) along the path instead of a profile sketch.
    """

    path: str
    twist_along_path: bool = False
    twist_angle: float = 0.0
    merge_result: bool = True
    circular_profile_diameter: float | None = None


class HelixParameters(BaseModel):
    """Parameters for a helix or spiral built on a new circle sketch.

    A constant-pitch helix has two of ``pitch_mm``, ``height_mm`` and
    ``revolutions`` (the third follows); a spiral has ``pitch_mm`` (the gap
    between turns) and ``revolutions``; a variable-pitch helix has
    ``regions`` and ``first_pitch_mm``.

    Attributes:
        plane (str): The plane the base circle is drawn on, as
            ``create_sketch`` takes it; the helix runs along its normal.
        center_mm (list[float]): The circle's centre [x, y], mm, in the
            plane's sketch coordinates.
        diameter_mm (float): The circle's diameter (the helix's at its start).
        pitch_mm (float | None): Distance between turns, mm.
        height_mm (float | None): Length along the axis, mm.
        revolutions (float | None): Number of turns.
        spiral (bool): A flat spiral in the plane instead of a helix.
        start_angle_deg (float): Where on the circle it starts, degrees.
        clockwise (bool): SolidWorks' Clockwise option.
        reverse_direction (bool): Run against the plane's normal.
        taper_angle_deg (float): Taper; positive widens the helix.
        hand (str | None): ``right`` or ``left``: build that hand, whichever
            way SolidWorks' Clockwise turns out to go (overrides
            ``clockwise``).
        regions (list[list[float]] | None): Variable pitch: [revolutions,
            height mm] counted from the start, the first [0, 0].
        first_pitch_mm (float | None): A variable-pitch helix's pitch at its
            start, mm.
    """

    plane: str = "Top"
    center_mm: list[float] = Field(default_factory=lambda: [0.0, 0.0])
    diameter_mm: float
    pitch_mm: float | None = None
    height_mm: float | None = None
    revolutions: float | None = None
    spiral: bool = False
    start_angle_deg: float = 0.0
    clockwise: bool = False
    reverse_direction: bool = False
    taper_angle_deg: float = 0.0
    hand: str | None = None
    regions: list[list[float]] | None = None
    first_pitch_mm: float | None = None


class LoftParameters(BaseModel):
    """Parameters for loft operations.

    Attributes:
        end_tangent (str | None): The end tangent value.
        guide_curves (list[str] | None): The guide curves value.
        merge_result (bool): The merge result value.
        profiles (list[str]): The profiles value.
        start_tangent (str | None): The start tangent value.
    """

    profiles: list[str]
    guide_curves: list[str] | None = None
    start_tangent: str | None = None
    end_tangent: str | None = None
    merge_result: bool = True


class MassProperties(BaseModel):
    """Mass properties information.

    Attributes:
        center_of_mass (list[float]): The center of mass value.
        mass (float): The mass value.
        moments_of_inertia (dict[str, float]): The moments of inertia value.
        principal_axes (dict[str, list[float]] | None): The principal axes value.
        surface_area (float): The surface area value.
        volume (float): The volume value.
    """

    volume: float
    surface_area: float
    mass: float
    center_of_mass: list[float]  # [x, y, z]
    moments_of_inertia: dict[str, float]
    principal_axes: dict[str, list[float]] | None = None


def configurations_kwargs(
    configurations: str | list[str] | None,
) -> dict[str, str | list[str]]:
    """``{"configurations": ...}`` when given, else nothing.

    ``get_dimension``, ``set_dimension`` and ``suppress_feature`` gained a
    ``configurations`` argument; passing it only when given keeps adapters
    (and test doubles) written without it working.
    """
    return {} if configurations is None else {"configurations": configurations}


def open_extras(
    list_documents: bool, summarize: bool, missing_references: str | None
) -> dict[str, Any]:
    """The ``open_model`` keywords a wrapper passes on: only those set.

    Passing one left at its default would break an adapter that doesn't take
    it, so the circuit breaker and the connection pool call the adapter as
    before unless the caller asked for more.
    """
    extras: dict[str, Any] = {
        name: True
        for name, on in (("list_documents", list_documents), ("summarize", summarize))
        if on
    }
    if missing_references is not None:
        extras["missing_references"] = missing_references
    return extras


class SolidWorksAdapter(ABC):
    """Base adapter interface for SolidWorks integration.

    Args:
        config (object | None): Configuration values for the operation. Defaults to None.

    Attributes:
        _metrics (Any): The metrics value.
        config (Any): The config value.
        config_dict (Any): The config dict value.
    """

    def __init__(self, config: object | None = None):
        """Initialize adapter with configuration.

        Args:
            config (object | None): Configuration values for the operation. Defaults to None.
        """
        if config is None:
            normalized_config: dict[str, Any] = {}
        elif isinstance(config, Mapping):
            normalized_config = dict(config)
        elif hasattr(config, "model_dump"):
            normalized_config = dict(config.model_dump())
        else:
            normalized_config = {}

        # Preserve original config object for compatibility with tests and
        # call sites that compare object identity/equality.
        self.config = config
        # Keep a normalized mapping for adapter internals.
        self.config_dict = normalized_config
        self._metrics = {
            "operations_count": 0,
            "errors_count": 0,
            "average_response_time": 0.0,
        }
        # SolidWorks-as-Code session logging. Set soc_session_id to enable
        # automatic ToolCallRecord writes for every adapter operation.
        self.soc_session_id: str | None = None
        self.soc_db_path: Path | None = None

    # Connection Management
    @abstractmethod
    async def connect(self) -> None:
        """Connect to SolidWorks application.

        Returns:
            None: None.
        """
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect from SolidWorks application.

        Returns:
            None: None.
        """
        pass

    @abstractmethod
    def is_connected(self) -> bool:
        """Check if connected to SolidWorks.

        Returns:
            bool: True if connected, otherwise False.
        """
        pass

    @abstractmethod
    async def health_check(self) -> AdapterHealth:
        """Get adapter health status.

        Returns:
            AdapterHealth: The result produced by the operation.
        """
        pass

    # Model Operations
    @abstractmethod
    async def open_model(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a SolidWorks model (part, assembly, or drawing).

        Args:
            file_path (str): Path to the target file.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (each ``title``, ``type``,
                ``active`` and ``modified``), read in the same operation.
            summarize (bool): Also return the opened document's own feature
                rows and solid-body names in ``metadata["contents"]``
                (``features``, ``bodies``).
            missing_references (str | None): Check the file's references
                before opening, into ``metadata["reference_check"]``:
                ``"ask"`` refuses (nothing opened, ``host_unreachable``) when
                SolidWorks would wait on a network host that doesn't answer,
                ``"skip"`` opens without looking for missing references,
                ``"search"`` opens as usual. None checks nothing.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        pass

    async def open_model_read_only(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a SolidWorks model read-only, so nothing can be saved over it.

        Args:
            file_path (str): Path to the ``.sldprt``, ``.sldasm`` or ``.slddrw``.
            list_documents (bool): As for ``open_model``.
            summarize (bool): As for ``open_model``.
            missing_references (str | None): As for ``open_model``.

        Returns:
            AdapterResult[SolidWorksModel]: The opened model; its
            ``properties["read_only"]`` says whether SolidWorks holds it
            read-only (an already-open document stays as it was).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="open_model_read_only is not implemented by this adapter",
        )

    async def get_feature_definition(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Read a feature's parameters without editing it.

        Args:
            name (str): The feature's tree name.

        Returns:
            AdapterResult[dict[str, Any]]: ``feature``, ``type``,
            ``suppressed``, ``known_type``, ``parameters`` and ``dimensions``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_feature_definition is not implemented by this adapter",
        )

    async def get_sketch(
        self, name: str, detail: str = "full"
    ) -> AdapterResult[dict[str, Any]]:
        """Read a sketch's plane and segments without opening it for editing.

        Args:
            name (str): The sketch's tree name.
            detail (str): ``"full"`` (every segment) or ``"summary"`` (counts,
                circles, dimensions, relations and the definition state).

        Returns:
            AdapterResult[dict[str, Any]]: ``sketch``, ``kind``, ``plane``,
            ``references``, ``axes``, ``segments`` and ``segment_counts``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_sketch is not implemented by this adapter",
        )

    async def list_references(
        self, file_path: str, traverse: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """List the files a SolidWorks file references, without opening it.

        Args:
            file_path (str): The part, assembly or drawing on disk.
            traverse (bool): Also list what the referenced files reference.

        Returns:
            AdapterResult[dict[str, Any]]: ``file``, ``references`` (each with
            ``name``, ``path``, ``exists``, ...), ``count`` and ``missing``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_references is not implemented by this adapter",
        )

    async def move_document(
        self,
        source: str,
        destination: str,
        referencing: list[str] | None = None,
        search_folders: list[str] | None = None,
        dry_run: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Move or rename a SolidWorks file and repoint the documents that use it.

        Args:
            source (str): The file to move.
            destination (str): Its new path (same extension).
            referencing (list[str] | None): Documents known to use it.
            search_folders (list[str] | None): Folders searched for more
                (the source's own folder when None).
            dry_run (bool): Only say what would change.

        Returns:
            AdapterResult[dict[str, Any]]: The plan (``dry_run``) or what was
            moved and updated.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="move_document is not implemented by this adapter",
        )

    @abstractmethod
    async def close_model(
        self,
        save: bool = False,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
        list_used: bool = False,
    ) -> AdapterResult[Any]:
        """Close the current model.

        Args:
            save (bool): Save it first, without a dialog. Defaults to False.
            overwrite_modified_references (bool): Let that save overwrite the
                user's modified files an assembly uses; without it such a
                save fails with a ``confirmation_required`` error listing
                them in ``data.files``. Defaults to False.
            list_documents (bool): Also return the documents still open in
                ``metadata["open_documents"]`` (see ``open_model``).
            list_used (bool): Also return the files a closed assembly held as
                components in ``metadata["used_documents"]``, for
                ``close_leftover_documents``.

        Returns:
            AdapterResult[Any]: The result produced by the operation.
        """
        pass

    async def save_file(
        self,
        file_path: str | None = None,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[Any]:
        """Save the active model to the existing path or the provided path.

        Saves never show a SolidWorks dialog. An assembly's modified parts are
        saved with it when they are new or this session wrote them; the user's
        own modified files need ``overwrite_modified_references``, and without
        it the save writes nothing and returns a ``confirmation_required``
        error listing them in ``data.files``.

        Args:
            file_path (str | None): Path to the target file. Defaults to None.
            overwrite_modified_references (bool): See above. Defaults to False.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (see ``open_model``).

        Returns:
            AdapterResult[Any]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="save_file is not implemented by this adapter",
        )

    @abstractmethod
    async def get_model_info(self) -> AdapterResult[dict[str, Any]]:
        """Get metadata for the active model.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def list_features(
        self, include_suppressed: bool = False, max_assembly_depth: int = 2
    ) -> AdapterResult[list[dict[str, Any]]]:
        """List model features from the feature tree.

        For a Part document, returns that document's own feature list,
        unchanged from prior behavior. For an Assembly document, returns a
        single flat list containing the assembly's own top-level features
        plus every resolved component's features, recursing into
        sub-assemblies up to ``max_assembly_depth``. Every descriptor gains
        ``component``, ``component_path``, and ``component_parent`` keys:
        ``None`` for a document's own features (Part features, or an Assembly's
        top-level features), or the owning component's name/path for a
        component-derived feature. ``component_parent`` is the immediate parent
        component name when the component is nested inside a sub-assembly,
        otherwise ``None``. A component that cannot be resolved (suppressed,
        lightweight-and-unloaded, missing file) is represented by one descriptor
        with ``type: "UnresolvedComponent"`` instead of being silently dropped.

        Args:
            include_suppressed (bool): The include suppressed value. Defaults to False.
                Applied independently to the assembly's own features and to
                each component's features.
            max_assembly_depth (int): How many levels of components to
                list. Defaults to 2. Ignored for Part documents. 0 lists the
                assembly's own features only. A sub-assembly beyond the
                configured depth still appears in the result as a single
                descriptor (name + path), not expanded.

        Returns:
            AdapterResult[list[dict[str, Any]]]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def list_configurations(self) -> AdapterResult[list[str]]:
        """List configuration names for the active model.

        Returns:
            AdapterResult[list[str]]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_part(
        self,
        name: str | None = None,
        units: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new part document.

        Args:
            name (str | None): The name value. Defaults to None.
            units (str | None): The units value. Defaults to None.
            template (str | None): Template file path. Defaults to None.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (see ``open_model``).

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_assembly(
        self,
        name: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new assembly document.

        Args:
            name (str | None): The name value. Defaults to None.
            template (str | None): Template file path. Defaults to None.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (see ``open_model``).

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_drawing(
        self, name: str | None = None, template: str | None = None
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new drawing document.

        Args:
            name (str | None): The name value. Defaults to None.
            template (str | None): Template file path. Defaults to None.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        pass

    # Feature Operations
    @abstractmethod
    async def create_extrusion(
        self, params: ExtrusionParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create an extrusion feature.

        Args:
            params (ExtrusionParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_revolve(
        self, params: RevolveParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create a revolve feature.

        Args:
            params (RevolveParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_sweep(
        self, params: SweepParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create a sweep feature.

        Args:
            params (SweepParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def create_loft(
        self, params: LoftParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create a loft feature.

        Args:
            params (LoftParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        pass

    # Sketch Operations
    @abstractmethod
    async def create_sketch(self, plane: str) -> AdapterResult[str]:
        """Create a new sketch on the specified plane.

        Args:
            plane (str): The plane value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def add_line(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add a line to the current sketch.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def add_circle(
        self, center_x: float, center_y: float, radius: float
    ) -> AdapterResult[str]:
        """Add a circle to the current sketch.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            radius (float): The radius value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def add_rectangle(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add a rectangle to the current sketch.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        pass

    async def add_arc(
        self,
        center_x: float,
        center_y: float,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        direction: str = "ccw",
    ) -> AdapterResult[str]:
        """Add an arc to the current sketch.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            start_x (float): The start x value.
            start_y (float): The start y value.
            end_x (float): The end x value.
            end_y (float): The end y value.
            direction (str): ``"ccw"`` (default) or ``"cw"``, from start to end
                as seen looking at the sketch.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_arc is not implemented by this adapter",
        )

    async def add_sketch_outlines(
        self, outlines: list[dict[str, Any]]
    ) -> AdapterResult[dict[str, Any]]:
        """Draw whole outlines of lines and arcs in the open sketch, in one call.

        Args:
            outlines (list[dict[str, Any]]): Each ``{"segments": [...],
                "construction": bool}``. A segment is ``{"type": "line",
                "start": [x, y], "end": [x, y]}`` or ``{"type": "arc",
                "center": [x, y], "start": [x, y], "end": [x, y],
                "direction": "ccw" | "cw"}``, in mm.

        Returns:
            AdapterResult[dict[str, Any]]: ``outlines`` (each with the segment
            ``ids``), ``segment_count``, ``line_count`` and ``arc_count``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_sketch_outlines is not implemented by this adapter",
        )

    async def add_sketch_entities(
        self, items: list[dict[str, Any]], rollback_on_error: bool = True
    ) -> AdapterResult[dict[str, Any]]:
        """Draw lines, circles, rectangles, arcs and centrelines in one operation.

        Args:
            items (list[dict[str, Any]]): The entities, in order. Each is
                ``{"tool": "add_circle", "center_x": 0, "center_y": 0,
                "radius": 5}``: a single-entity tool (``add_line``,
                ``add_circle``, ``add_rectangle``, ``add_arc``,
                ``add_centerline``) with its adapter method's parameters in
                mm, plus optional ``construction``, ``direction`` (an arc's)
                and ``label`` (how messages name it).
            rollback_on_error (bool): When an item fails, delete what this
                call drew. False keeps the items drawn before it, as
                separate calls would.

        Returns:
            AdapterResult[dict[str, Any]]: ``items``, one ``{"index",
            "tool", "id", "execution_time"}`` per item, and ``count``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_sketch_entities is not implemented by this adapter",
        )

    async def add_sketch_text(
        self,
        text: str,
        x: float = 0.0,
        y: float = 0.0,
        height: float | None = None,
        font: str | None = None,
        angle: float = 0.0,
        bold: bool = False,
        italic: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Write text in the open sketch, for an extrude or cut to raise or sink.

        Args:
            text (str): The text.
            x (float): Where the text starts, sketch x in mm. Defaults to 0.0.
            y (float): Where the text starts, sketch y in mm. Defaults to 0.0.
            height (float | None): Character height in mm; None keeps the
                document's.
            font (str | None): Font name; None keeps the document's.
            angle (float): Degrees counter-clockwise from sketch x. Defaults to 0.0.
            bold (bool): Bold characters. Defaults to False.
            italic (bool): Italic characters. Defaults to False.

        Returns:
            AdapterResult[dict[str, Any]]: The text's ``id`` and what SolidWorks
            reads back (``text``, ``position_mm``, ``font``, ``height_mm``).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_sketch_text is not implemented by this adapter",
        )

    async def set_sketch_construction(
        self, entity_ids: list[str], construction: bool = True
    ) -> AdapterResult[dict[str, Any]]:
        """Make entities in the open sketch construction (or normal) geometry.

        Args:
            entity_ids (list[str]): Ids returned by the ``add_*`` calls.
            construction (bool): True for construction geometry.

        Returns:
            AdapterResult[dict[str, Any]]: ``entity_ids``, ``segment_count``
            and ``construction``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_sketch_construction is not implemented by this adapter",
        )

    async def add_spline(self, points: list[dict[str, float]]) -> AdapterResult[str]:
        """Add a spline through the provided points.

        Args:
            points (list[dict[str, float]]): The points value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_spline is not implemented by this adapter",
        )

    async def add_centerline(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add a centerline to the current sketch.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_centerline is not implemented by this adapter",
        )

    async def add_polygon(
        self, center_x: float, center_y: float, radius: float, sides: int
    ) -> AdapterResult[str]:
        """Add a regular polygon to the current sketch.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            radius (float): The radius value.
            sides (int): The sides value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_polygon is not implemented by this adapter",
        )

    async def add_ellipse(
        self,
        center_x: float,
        center_y: float,
        major_axis: float,
        minor_axis: float,
    ) -> AdapterResult[str]:
        """Add an ellipse to the current sketch.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            major_axis (float): The major axis value.
            minor_axis (float): The minor axis value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_ellipse is not implemented by this adapter",
        )

    async def add_sketch_constraint(
        self,
        entity1: str,
        entity2: str | None,
        relation_type: str,
        entity3: str | None = None,
    ) -> AdapterResult[str]:
        """Apply a geometric constraint between sketch entities.

        Args:
            entity1 (str): The entity1 value.
            entity2 (str | None): The entity2 value.
            relation_type (str): The relation type value.
            entity3 (str | None): Third entity ID — only used by the
                ``symmetric`` relation (the centerline of symmetry). All
                other relation types reject a non-null ``entity3``.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_sketch_constraint is not implemented by this adapter",
        )

    async def add_sketch_dimension(
        self,
        entity1: str,
        entity2: str | None,
        dimension_type: str,
        value: float,
    ) -> AdapterResult[str]:
        """Add a sketch dimension.

        Args:
            entity1 (str): The entity1 value.
            entity2 (str | None): The entity2 value.
            dimension_type (str): The dimension type value.
            value (float): The value value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_sketch_dimension is not implemented by this adapter",
        )

    async def check_sketch_fully_defined(
        self, sketch_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Check whether a sketch is fully defined.

        Args:
            sketch_name (str | None): Optional sketch name to inspect. Defaults to None.

        Returns:
            AdapterResult[dict[str, Any]]: Definition status payload.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="check_sketch_fully_defined is not implemented by this adapter",
        )

    async def sketch_linear_pattern(
        self,
        entities: list[str],
        direction_x: float,
        direction_y: float,
        spacing: float,
        count: int,
        add_dimensions: bool = True,
    ) -> AdapterResult[str]:
        """Create a linear pattern of sketch entities.

        Args:
            entities (list[str]): The entities value.
            direction_x (float): The direction x value.
            direction_y (float): The direction y value.
            spacing (float): The spacing value.
            count (int): The count value.
            add_dimensions (bool): Add the spacing and count dimensions.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="sketch_linear_pattern is not implemented by this adapter",
        )

    async def sketch_circular_pattern(
        self,
        entities: list[str],
        angle: float,
        count: int,
        center_x: float = 0.0,
        center_y: float = 0.0,
        add_dimensions: bool = True,
    ) -> AdapterResult[str]:
        """Create a circular pattern of sketch entities about a centre.

        Args:
            entities (list[str]): The entities value.
            angle (float): The angle value.
            count (int): The count value.
            center_x (float): The centre's x, sketch mm.
            center_y (float): The centre's y, sketch mm.
            add_dimensions (bool): Add the radius, angle and count dimensions.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="sketch_circular_pattern is not implemented by this adapter",
        )

    async def sketch_mirror(
        self, entities: list[str], mirror_line: str
    ) -> AdapterResult[str]:
        """Mirror sketch entities about a mirror line.

        Args:
            entities (list[str]): The entities value.
            mirror_line (str): The mirror line value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="sketch_mirror is not implemented by this adapter",
        )

    async def sketch_offset(
        self,
        entities: list[str],
        offset_distance: float,
        reverse_direction: bool,
    ) -> AdapterResult[str]:
        """Offset sketch entities.

        Args:
            entities (list[str]): The entities value.
            offset_distance (float): The offset distance value.
            reverse_direction (bool): The reverse direction value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="sketch_offset is not implemented by this adapter",
        )

    async def add_sketch_circle(
        self,
        center_x: float,
        center_y: float,
        radius: float,
        construction: bool = False,
    ) -> AdapterResult[str]:
        """Alias for add_circle used by some tool flows.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            radius (float): The radius value.
            construction (bool): The construction value. Defaults to False.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self.add_circle(center_x, center_y, radius)

    async def create_cut(self, sketch_name: str, depth: float) -> AdapterResult[str]:
        """Create a cut feature from an existing sketch.

        Args:
            sketch_name (str): The sketch name value.
            depth (float): The depth value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_cut is not implemented by this adapter",
        )

    async def create_cut_extrude(
        self, params: ExtrusionParameters
    ) -> AdapterResult[Any]:
        """Create a cut-extrude feature from the active sketch.

        Cuts material from the current solid body using the active sketch profile.
        Equivalent to SolidWorks Insert > Cut > Extrude.

        Args:
            params (ExtrusionParameters): Depth and direction parameters.

        Returns:
            AdapterResult: Feature result or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_cut_extrude is not implemented by this adapter",
        )

    async def add_fillet(
        self, radius: float, edge_names: list[str]
    ) -> AdapterResult[Any]:
        """Add a fillet feature to selected edges.

        Rounds the selected edges of the current solid body with the given radius.

        Args:
            radius (float): Fillet radius in millimeters.
            edge_names (list[str]): List of edge names to fillet.

        Returns:
            AdapterResult: Feature result or error. A feature's ``properties``
            may hold ``geometry_before`` / ``geometry_after`` (geometry
            summaries), ``edges_selected``, ``selection_other``,
            ``edges_held`` and ``features_below_bar``; ``add_chamfer``'s too.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_fillet is not implemented by this adapter",
        )

    async def add_chamfer(
        self,
        distance: float,
        edge_names: list[str],
        angle: float = 45.0,
        flip: bool = False,
    ) -> AdapterResult[Any]:
        """Add an angle-distance chamfer to the named or selected edges.

        At the default 45 degrees both legs equal ``distance``.

        Args:
            distance (float): Chamfer distance in millimeters, along one face.
            edge_names (list[str]): List of edge names to chamfer.
            angle (float): Chamfer angle in degrees. Defaults to 45.
            flip (bool): Measure ``distance`` along the other face.

        Returns:
            AdapterResult: Feature result or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_chamfer is not implemented by this adapter",
        )

    async def get_selected_entities(self) -> AdapterResult[list[dict[str, Any]]]:
        """Report the faces/edges/vertices currently selected in the live UI.

        Lets an agent see exactly what the user has clicked on in SolidWorks
        (e.g. "chamfer THIS face") instead of inferring it from a screenshot.

        Returns:
            AdapterResult[list[dict[str, Any]]]: One descriptor per selected
            entity. See the PyWin32 adapter's implementation for the field
            set (varies by entity type).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_selected_entities is not implemented by this adapter",
        )

    async def select_feature(
        self, feature_name: str, append: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Select a named feature, sketch, plane or component.

        Args:
            feature_name (str): The feature name, optionally ``@document``
                qualified.
            append (bool): Add to the current selection instead of replacing
                it. Defaults to False.

        Returns:
            AdapterResult[dict[str, Any]]: On success ``selected`` (True),
            ``feature_name``, ``selected_name``, ``entity_type`` and
            ``selection_count``. ERROR when nothing could be selected - never
            SUCCESS with ``selected: False``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="select_feature is not implemented by this adapter",
        )

    async def select_face_edges(
        self,
        point: list[float] | None = None,
        side: str | None = None,
        plane: str | None = None,
        edge_type: str = "all",
        append: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Multi-select every edge bounding one face of the active part.

        Exactly one of ``point``/``side``/``plane`` identifies the face.

        Args:
            point (list[float] | None): ``[x, y, z]`` in mm on the face.
            side (str | None): ``+X``..``-Z`` or ``top/bottom/front/back/
                right/left``; the furthest planar face facing that way.
            plane (str | None): Reference plane name; the body face(s) lying
                on it.
            edge_type (str): ``all``, ``linear`` or ``circular``.
            append (bool): Add to the current selection. Defaults to False.

        Returns:
            AdapterResult[dict[str, Any]]: ``face`` (or ``faces``), ``edges``
            (one descriptor per selected edge) and ``selection_count``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="select_face_edges is not implemented by this adapter",
        )

    async def rebuild_model(
        self, top_level_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Force a rebuild and report per-feature rebuild errors.

        Args:
            top_level_only (bool): Rebuild only the top level of an assembly.
                Defaults to False (full rebuild).

        Returns:
            AdapterResult[dict[str, Any]]: ``rebuilt``, ``top_level_only``,
            ``errors`` (one entry per failing feature with ``feature``,
            ``type``, ``code``, ``code_name``, ``severity``, ``description``,
            ``parents``, ``hint``), ``error_count`` and ``warning_count``.
            ERROR (still carrying ``data``) when any error-severity entry
            remains.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="rebuild_model is not implemented by this adapter",
        )

    async def select_edges(
        self, query: dict[str, Any], append: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Multi-select the active part's edges that match a rule.

        Args:
            query (dict[str, Any]): At most one source - ``feature`` (the
                edges of the faces it made), ``face_point`` (mm), ``side``,
                ``plane``, ``between_faces`` (two points, mm: the edges both
                faces bound) or ``edge_ids`` (persistent ids); none means every
                edge - ``body`` (one body's edges), and the filters
                ``edge_type``, ``parallel_to`` (``"x"``/``"y"``/``"z"`` or a
                direction), ``parallel_tolerance_deg``, ``inside_box`` (two
                corners, mm), ``min_length`` and ``max_length`` (mm) and
                ``convexity``. ``with_ids`` asks for an id per edge;
                ``scan_whole_part`` lifts the scan limit on a rule with no
                source.
            append (bool): Add to the current selection instead of replacing it.

        Returns:
            AdapterResult[dict[str, Any]]: ``source``, ``matched`` (the count
            left after each rule), ``edges`` (up to 50 described),
            ``selected_edges``, ``selection_count``, ``read`` (what was read)
            and, with ``with_ids``, ``edge_ids``. ERROR when no edge matches,
            naming the rule that removed them, or when a rule with no source
            would read more edges than the scan limit (nothing selected;
            ``data`` has ``edges_to_read`` and ``estimated_s``).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="select_edges is not implemented by this adapter",
        )

    async def query_geometry(
        self,
        point_mm: list[float],
        radius_mm: float = 2.0,
        kinds: str = "both",
        limit: int = 10,
        read_all: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """List the active part's faces and edges near a point, nearest first.

        Args:
            point_mm (list[float]): ``[x, y, z]`` in the part's mm.
            radius_mm (float): How far from the point, mm.
            kinds (str): ``faces``, ``edges`` or ``both``.
            limit (int): The most faces, and the most edges, listed.
            read_all (bool): Read every face box near the point (kept until
                the next rebuild) instead of starting from SolidWorks' picks.

        Returns:
            AdapterResult[dict[str, Any]]: ``method``, ``complete``, ``faces``
            and ``faces_found``, ``edges`` and ``edges_found``, and ``read``;
            the selection is left as it was.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="query_geometry is not implemented by this adapter",
        )

    async def set_visibility(
        self,
        names: list[str] | None = None,
        types: list[str] | None = None,
        visible: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Show or hide reference geometry and sketches in the active document.

        Args:
            names (list[str] | None): Planes, axes, points, coordinate systems
                and sketches by their tree names.
            types (list[str] | None): Every entity of these types: ``planes``,
                ``axes``, ``temporary_axes``, ``origins``,
                ``coordinate_systems``, ``points``, ``sketches``.
            visible (bool): Show (True) or hide (False).

        Returns:
            AdapterResult[dict[str, Any]]: ``visible``, ``features`` (name,
            type and state per name) and ``types`` (each type's ``before`` and
            ``after``, so it can be put back).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_visibility is not implemented by this adapter",
        )

    async def check_wall_thickness(
        self,
        min_wall_mm: float = 0.8,
        max_rays: int = 5000,
        exclude_boxes_mm: list[list[float]] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the active part's wall thickness, for 3D printing.

        Args:
            min_wall_mm (float): The thinnest wall the printer can make.
            max_rays (int): The most rays to cast.
            exclude_boxes_mm (list[list[float]] | None): Regions meant to be
                thin, each ``[x1, y1, z1, x2, y2, z2]`` in model mm; points
                inside are left out of the verdict and reported under
                ``excluded``.

        Returns:
            AdapterResult[dict[str, Any]]: ``min_thickness_mm``, ``at_mm``,
            ``normal``, ``below_minimum``, ``thin_spots``, ``ok``,
            ``samples``, ``measured``, ``bodies`` and ``faces``; with boxes,
            also ``excluded``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="check_wall_thickness is not implemented by this adapter",
        )

    async def check_printability(
        self,
        build_direction: str | list[float] | None,
        support_angle_deg: float = 45.0,
        min_bridge_mm: float = 5.0,
        orientations: int = 0,
        min_feature_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Check the active part for printing in one orientation.

        Args:
            build_direction (str | list[float] | None): The direction the part
                grows from the build plate: ``x``, ``-z`` ... or a vector; None
                to check in the best of ``orientations``.
            support_angle_deg (float): Down-facing surfaces under this angle
                from horizontal need supports.
            min_bridge_mm (float): Only longer bridges are listed.
            orientations (int): How many build directions to try (0: none).
            min_feature_mm (float | None): Report regions thinner than this.

        Returns:
            AdapterResult[dict[str, Any]]: ``down_facing``, ``islands``,
            ``bridges``, ``suction_cups``, ``ok``, ``triangles`` and ``mesh``;
            ``orientations`` and ``thin_features`` when asked.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="check_printability is not implemented by this adapter",
        )

    async def run_api_snippet(
        self, code: str, timeout_s: float = 60.0, compile_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Compile a C# snippet against the SolidWorks API and run it on the running SolidWorks.

        See ``solidworks.api_snippets``: the snippet runs in its own Windows
        PowerShell process, attached with ``GetActiveObject``, or by process id
        to the SolidWorks ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` bound the server to.

        Args:
            code (str): The snippet: classes declaring
                ``static object Run(SldWorks app)``, that method, or its body.
            timeout_s (float): Seconds before its process is killed.
            compile_only (bool): Compile and find ``Run`` only.

        Returns:
            AdapterResult[dict[str, Any]]: ``result``, ``result_type``,
            ``stdout``, ``stderr``, ``stage`` and, on failure, what failed.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="run_api_snippet is not implemented by this adapter",
        )

    async def edit_feature(
        self, name: str, changes: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Change an existing feature's parameters in place.

        Args:
            name (str): The feature's tree name.
            changes (dict[str, Any]): ``depth`` (mm), ``end_condition``,
                ``reverse_direction``, ``angle`` (degrees) or ``radius`` (mm);
                for a fillet or chamfer ``edges: "selection"`` or
                ``edge_rules`` (a ``select_edges`` query), which replace its
                edges; for an offset plane ``offset`` (mm) and ``flip``.

        Returns:
            AdapterResult[dict[str, Any]]: ``feature``, ``type``, ``before`` and
            ``after``; with new edges also ``edges_before``, ``edges_given``
            and ``edges_after``, and ``measured_change`` when the volume reads;
            for a plane ``origin_mm`` in ``before`` and ``after``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="edit_feature is not implemented by this adapter",
        )

    async def set_rollback(
        self, before: str | None = None, after: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Move the rollback bar before or after a feature, or (neither) to the end.

        Args:
            before (str | None): Put the bar just above this feature.
            after (str | None): Put the bar just below this feature.

        Returns:
            AdapterResult[dict[str, Any]]: ``position``, ``rolled_back`` and
            ``rebuild`` (the rebuild errors and warnings after the move, shaped
            like ``rebuild_model``'s, or None when unread).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_rollback is not implemented by this adapter",
        )

    async def edit_sketch(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Open an existing sketch for editing, with an id for each segment.

        Args:
            name (str): The sketch's tree name.

        Returns:
            AdapterResult[dict[str, Any]]: ``sketch`` and ``segments``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="edit_sketch is not implemented by this adapter",
        )

    async def delete_sketch_entities(
        self, entity_ids: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Delete entities of the open sketch by id.

        Args:
            entity_ids (list[str]): Ids from the ``add_*`` tools or ``edit_sketch``.

        Returns:
            AdapterResult[dict[str, Any]]: ``deleted`` and ``remaining``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="delete_sketch_entities is not implemented by this adapter",
        )

    async def delete_all_sketch_entities(self) -> AdapterResult[dict[str, Any]]:
        """Delete every entity of the open sketch.

        Returns:
            AdapterResult[dict[str, Any]]: ``deleted`` (ids), ``deleted_count``,
            ``skipped`` (entities SolidWorks wouldn't select, left in the
            sketch) and ``remaining`` (ids).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="delete_all_sketch_entities is not implemented by this adapter",
        )

    async def create_reference_plane(
        self,
        reference: str,
        offset: float = 0.0,
        angle: float = 0.0,
        flip: bool = False,
        axis: str | None = None,
        face_point: list[float] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference plane offset from, angled to, or on a plane or face.

        Args:
            reference (str): Name of the reference plane.
            offset (float): Offset distance in millimetres. Defaults to 0.0.
            angle (float): Angle in degrees about ``axis``. Defaults to 0.0.
            flip (bool): Reverse the offset or angle direction. Defaults to False.
            axis (str | None): Named axis to rotate about; needed with ``angle``.
            face_point (list[float] | None): ``[x, y, z]`` mm on a flat face to
                use as the reference instead of ``reference``.

        Returns:
            AdapterResult[dict[str, Any]]: The new plane's name and parameters, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_reference_plane is not implemented by this adapter",
        )

    async def create_axis(self, reference: str) -> AdapterResult[dict[str, Any]]:
        """Create a reference axis along a principal direction.

        Args:
            reference (str): "x", "y" or "z" (case-insensitive, leading +/- stripped).

        Returns:
            AdapterResult[dict[str, Any]]: The plane pair used and feature counts, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_axis is not implemented by this adapter",
        )

    async def create_axis_through(
        self, point_mm: list[float], second_point_mm: list[float]
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference axis through two model points.

        Args:
            point_mm (list[float]): A point on the axis, ``[x, y, z]`` mm.
            second_point_mm (list[float]): Another, which sets its direction.

        Returns:
            AdapterResult[dict[str, Any]]: The axis's name, the 3D sketch it is
            built on, its direction and where SolidWorks says it runs, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_axis_through is not implemented by this adapter",
        )

    async def create_plane_through(
        self, point_mm: list[float], normal: list[float]
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference plane through a point, square to a direction.

        Args:
            point_mm (list[float]): A point on the plane, ``[x, y, z]`` mm.
            normal (list[float]): The plane's normal, any length.

        Returns:
            AdapterResult[dict[str, Any]]: The plane's name, its ``axes`` and
            whether its normal points the way asked, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_plane_through is not implemented by this adapter",
        )

    async def plane_axes(self, plane: str) -> AdapterResult[dict[str, Any]]:
        """Read a plane's sketch axes and origin without opening a sketch.

        Args:
            plane (str): A default plane's short or tree name, or a plane's name.

        Returns:
            AdapterResult[dict[str, Any]]: ``plane``, ``axes``, ``frame`` and
            ``method``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="plane_axes is not implemented by this adapter",
        )

    async def get_open_sketch_axes(self) -> AdapterResult[dict[str, Any]]:
        """Read the open sketch's axes and origin in model coordinates.

        Returns:
            AdapterResult[dict[str, Any]]: ``x``, ``y``, ``normal``,
            ``origin_mm`` (unrounded) and ``summary``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_open_sketch_axes is not implemented by this adapter",
        )

    async def create_reference_point(
        self,
        mode: str,
        x: float,
        y: float,
        z: float,
        distance: float | None = None,
        percent: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference point on the active part.

        Args:
            mode (str): "along_curve" or "face_center".
            x (float): X of a point on the target edge/face, in millimetres.
            y (float): Y of a point on the target edge/face, in millimetres.
            z (float): Z of a point on the target edge/face, in millimetres.
            distance (float | None): For "along_curve", offset from the edge
                start in millimetres.
            percent (float | None): For "along_curve", position as 0-100 of
                the edge length.

        Returns:
            AdapterResult[dict[str, Any]]: The mode and feature counts, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_reference_point is not implemented by this adapter",
        )

    async def mirror_feature(
        self,
        features: list[str],
        mirror_plane: str,
        merge: bool = True,
        mirror_bodies: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Mirror solid bodies or features about a plane.

        Args:
            features (list[str]): Body or feature names to mirror.
            mirror_plane (str): Plane name to mirror about.
            merge (bool): Merge the mirrored result with the original. Defaults to True.
            mirror_bodies (bool): Mirror whole bodies rather than features. Defaults to True.

        Returns:
            AdapterResult[dict[str, Any]]: The mirror feature's name, inputs and volume
            before/after, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="mirror_feature is not implemented by this adapter",
        )

    async def pattern_circular(
        self,
        features: list[str],
        axis: str,
        count: int,
        angle: float = 360.0,
        equal_spacing: bool = True,
        reverse_direction: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Pattern features around an axis.

        Args:
            features (list[str]): Names of the features to pattern.
            axis (str): Name of the axis to rotate about.
            count (int): Total number of instances including the original.
            angle (float): Degrees: the total spread with ``equal_spacing``
                (360 by default), else the angle between neighbours.
            equal_spacing (bool): Whether ``angle`` is the total. Defaults to True.
            reverse_direction (bool): Pattern the other way round the axis.

        Returns:
            AdapterResult[dict[str, Any]]: What was patterned and the volume
            before/after, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="pattern_circular is not implemented by this adapter",
        )

    async def pattern_linear(
        self,
        features: list[str],
        direction: str,
        count: int,
        spacing: float,
        direction2: str | None = None,
        count2: int = 1,
        spacing2: float = 0.0,
        reverse_direction: bool = False,
        reverse_direction2: bool = False,
        bodies: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Repeat features or bodies along one or two directions.

        Args:
            features (list[str]): Features (or, with ``bodies``, solid bodies)
                to pattern.
            direction (str): ``"x"``/``"-y"``..., an axis or plane name (its
                normal), or ``"x,y,z"`` mm on a straight edge.
            count (int): Instances along ``direction``, the original included.
            spacing (float): Millimetres between neighbouring instances.
            direction2 (str | None): A second direction, given the same way.
            count2 (int): Instances along ``direction2``. Defaults to 1.
            spacing2 (float): Millimetres between them. Defaults to 0.0.
            reverse_direction (bool): Go the other way along ``direction``.
            reverse_direction2 (bool): Go the other way along ``direction2``.
            bodies (bool): Pattern solid bodies instead of features.

        Returns:
            AdapterResult[dict[str, Any]]: The pattern's ``name`` and inputs, or
            error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="pattern_linear is not implemented by this adapter",
        )

    # Assembly Operations
    async def insert_component(
        self,
        file_path: str,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        fixed: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a part or sub-assembly into the active assembly.

        Args:
            file_path (str): Absolute path to the ``.sldprt`` or ``.sldasm``.
            x (float): X position in millimetres. Defaults to 0.0.
            y (float): Y position in millimetres. Defaults to 0.0.
            z (float): Z position in millimetres. Defaults to 0.0.
            fixed (bool | None): Fix (True) or float (False) it; None leaves
                SolidWorks' choice (the first component is fixed).

        Returns:
            AdapterResult[dict[str, Any]]: Component name and counts, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="insert_component is not implemented by this adapter",
        )

    async def list_components(self) -> AdapterResult[list[str]]:
        """List the top-level components of the active assembly.

        Returns:
            AdapterResult[list[str]]: Component instance names, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_components is not implemented by this adapter",
        )

    async def reset_circuit_breakers(
        self, operation: str | None = None
    ) -> AdapterResult[dict[str, list[str]]]:
        """Re-open operations a circuit breaker paused.

        An adapter without a circuit breaker has nothing paused; the breaker
        and the connection pool override this.

        Args:
            operation: The operation to reset; ``None`` resets every one.

        Returns:
            AdapterResult[dict[str, list[str]]]: ``reset``, the operations that were paused.
        """
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data={"reset": []})

    async def set_window_state(self, state: str) -> AdapterResult[dict[str, Any]]:
        """Minimize or restore the SolidWorks window.

        Args:
            state: ``minimize`` or ``restore``.

        Returns:
            AdapterResult[dict[str, Any]]: ``window_state`` afterwards
            (``minimized``, ``normal``, ``maximized``, ``hidden`` or
            ``unknown``).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_window_state is not available with this adapter",
        )

    async def get_model_geometry_summary(self) -> AdapterResult[dict[str, Any]]:
        """Summarise the active part or assembly without changing it.

        Must not rebuild the model, modify it, or clear the selection, so
        callers can read it around a feature call. Values the adapter cannot
        determine are ``None``, never guessed.

        Returns:
            AdapterResult[dict[str, Any]]: ``document_type`` (``"part"`` or
            ``"assembly"``), ``volume_mm3``, ``bounding_box_mm`` (``min``,
            ``max`` and ``size`` as ``[x, y, z]``), ``bounding_box_method``
            (how the box was measured: the solid bodies' extreme points,
            ``"extreme_points"`` for a part and ``"component_extreme_points"``
            for an assembly's shown components, else SolidWorks' own looser
            ``"part_box"`` or ``"assembly_box"``), ``solid_body_count``, and
            for assemblies ``component_count`` and ``mate_count``. Error when
            there is no active part or assembly.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_model_geometry_summary is not implemented by this adapter",
        )

    async def get_application_info(self) -> AdapterResult[dict[str, Any]]:
        """Describe the connected SolidWorks without changing anything.

        Only file names leave the adapter, never full paths, so the result
        can be pasted into a public report. A value that cannot be read is
        ``None``, never guessed.

        Returns:
            AdapterResult[dict[str, Any]]: ``revision`` (e.g. ``"34.4.0"``),
            ``language`` (e.g. ``"english"``) and ``templates``: for each of
            ``part``, ``assembly`` and ``drawing``, the default template's
            ``file_name`` and whether the file ``exists``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_application_info is not implemented by this adapter",
        )

    async def set_component_state(
        self,
        component: str,
        fixed: bool | None = None,
        flexible: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Fix or float a component, and make a sub-assembly rigid or flexible.

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            fixed (bool | None): True fixes it, False floats it.
            flexible (bool | None): True flexible, False rigid.

        Returns:
            AdapterResult[dict[str, Any]]: The state before and after, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_component_state is not implemented by this adapter",
        )

    async def set_component_visibility(
        self, components: list[str], visible: bool
    ) -> AdapterResult[dict[str, Any]]:
        """Hide or show components of the active assembly.

        Args:
            components (list[str]): Component names, as ``list_components``
                reports them.
            visible (bool): Show (True) or hide (False).

        Returns:
            AdapterResult[dict[str, Any]]: ``visible`` and ``components``, one
            ``{name, before, after, method}`` each, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_component_visibility is not implemented by this adapter",
        )

    async def replace_component(
        self,
        component: str,
        file_path: str,
        configuration: str | None = None,
        all_instances: bool = False,
        reattach_mates: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Replace a top-level component of the active assembly with another file.

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            file_path (str): The ``.sldprt`` or ``.sldasm`` that takes its place.
            configuration (str | None): The new file's configuration; None
                matches by name.
            all_instances (bool): Replace every instance of the old file.
            reattach_mates (bool): Let SolidWorks reattach its mates.

        Returns:
            AdapterResult[dict[str, Any]]: ``replaced``, ``component``,
            ``new_components``, ``mate_errors``, ``mates_removed`` and
            ``mates``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="replace_component is not implemented by this adapter",
        )

    async def get_appearance(
        self, component: str | None = None, body: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Read the colour of the active part, one of its bodies, or a component.

        Args:
            component (str | None): A component of the active assembly; None
                there lists every top-level component.
            body (str | None): A solid body of the active part.

        Returns:
            AdapterResult[dict[str, Any]]: ``scope``, ``rgb``, ``hex``,
            ``transparency``, ``lighting`` and ``source``; or ``components``.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_appearance is not implemented by this adapter",
        )

    async def set_appearance(
        self,
        rgb: list[int] | None = None,
        transparency: float | None = None,
        preset: str | None = None,
        component: str | None = None,
        body: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Colour the active part, one of its bodies, or a component, and read it back.

        Args:
            rgb (list[int] | None): The colour, three whole numbers 0-255.
            transparency (float | None): 0 solid to 1 clear.
            preset (str | None): A ready look (``appearance.PRESETS``).
            component (str | None): A component of the active assembly.
            body (str | None): A solid body of the active part.

        Returns:
            AdapterResult[dict[str, Any]]: ``scope``, the values read back,
            ``before`` and ``method``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_appearance is not implemented by this adapter",
        )

    async def set_component_transform(
        self,
        component: str,
        origin_mm: list[float] | None = None,
        rotation_rows: list[list[float]] | None = None,
        fixed: bool | None = None,
        turn_axis: list[float] | None = None,
        turn_pivot_mm: list[float] | None = None,
        turn_deg: float = 0.0,
    ) -> AdapterResult[dict[str, Any]]:
        """Place a component of the active assembly: origin, axes and fixed state.

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            origin_mm (list[float] | None): Where its origin goes, in mm;
                None keeps it.
            rotation_rows (list[list[float]] | None): Its X, Y and Z axes in
                assembly coordinates; None keeps them.
            fixed (bool | None): Fix (True) or float (False) it afterwards;
                None keeps its state.
            turn_axis (list[float] | None): After that, turn it about this
                direction (assembly coordinates).
            turn_pivot_mm (list[float] | None): A point on the turn's axis, mm.
            turn_deg (float): The turn, degrees (right-hand rule).

        Returns:
            AdapterResult[dict[str, Any]]: ``placed``, ``moved``, ``fixed``,
            ``origin_mm`` and ``rotation`` read back, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_component_transform is not implemented by this adapter",
        )

    async def add_mate(
        self,
        component_a: str,
        component_b: str,
        entity_a: str = "Front Plane",
        entity_b: str = "Front Plane",
        mate_type: str = "coincident",
        alignment: str = "aligned",
        distance: float = 0.0,
        angle: float = 0.0,
        face_a: list[float] | None = None,
        face_b: list[float] | None = None,
        flip: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Mate two components together in the active assembly.

        Args:
            component_a (str): First component instance name.
            component_b (str): Second component instance name.
            entity_a (str): Named feature on the first component. Defaults to
                "Front Plane".
            entity_b (str): Named feature on the second component. Defaults to
                "Front Plane".
            mate_type (str): Mate type, e.g. ``coincident``. Defaults to
                "coincident".
            alignment (str): ``aligned``, ``anti_aligned`` or ``closest``.
                Defaults to "aligned".
            distance (float): Distance in millimetres, for a distance mate.
                Defaults to 0.0.
            angle (float): Angle in degrees, for an angle mate. Defaults to 0.0.
            face_a (list[float] | None): A point on a face of the first
                component, in its part coordinates (mm), used instead of
                ``entity_a``.
            face_b (list[float] | None): The same for the second component.
            flip (bool): Put a distance or angle mate's component on the
                other side (the mate's ``FlipDimension``).

        Returns:
            AdapterResult[dict[str, Any]]: Mate details, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_mate is not implemented by this adapter",
        )

    # Drawing Operations
    async def create_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Place a view of a model on the active drawing sheet.

        Args:
            payload (Any): Tool payload carrying the model path, orientation,
                position in millimetres and optional view scale.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's details, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_drawing_view is not implemented by this adapter",
        )

    async def add_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add a view of a model to the active drawing sheet.

        Args:
            payload (Any): Tool payload carrying the model path, orientation,
                position in millimetres and optional view scale.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's details, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_drawing_view is not implemented by this adapter",
        )

    async def create_technical_drawing(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Lay out the standard views of a model on the active sheet.

        Args:
            payload (Any): Tool payload carrying the model path and the
                projection angle.

        Returns:
            AdapterResult[dict[str, Any]]: The view names created, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_technical_drawing is not implemented by this adapter",
        )

    async def add_note(self, payload: Any = None) -> AdapterResult[dict[str, Any]]:
        """Place a text note on the active drawing sheet.

        Args:
            payload (Any): Tool payload carrying the note text, its position in
                millimetres and an optional font size in points.

        Returns:
            AdapterResult[dict[str, Any]]: The note's details, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_note is not implemented by this adapter",
        )

    async def list_drawing_views(self) -> AdapterResult[list[str]]:
        """List the views on the active drawing.

        Returns:
            AdapterResult[list[str]]: View names, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_drawing_views is not implemented by this adapter",
        )

    async def auto_center_marks(
        self,
        view_name: str,
        mark_holes: bool = True,
        mark_fillets: bool = False,
        mark_slots: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Auto-insert centre marks on circular features in a drawing view.

        Args:
            view_name (str): Name of a view on the active drawing.
            mark_holes (bool): Mark holes / bores.
            mark_fillets (bool): Mark fillets.
            mark_slots (bool): Mark slots.

        Returns:
            AdapterResult[dict[str, Any]]: The view and before/after centre-mark
            counts, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="auto_center_marks is not implemented by this adapter",
        )

    async def save_body_as_part(
        self,
        body_name: str,
        file_path: str,
        assembly_path: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Extract one solid body from the active multibody part to a new file.

        Args:
            body_name (str): Name of a solid body in the active part.
            file_path (str): Absolute path for the new ``.sldprt``.
            assembly_path (str | None): Also make an assembly of it there;
                ``None`` makes none.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (see ``open_model``).

        Returns:
            AdapterResult[dict[str, Any]]: The body, the written path, and the
            solid-body names found, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="save_body_as_part is not implemented by this adapter",
        )

    async def import_model(
        self,
        file_path: str,
        save_path: str | None = None,
        *,
        into: str | None = None,
        overwrite: bool = False,
        stl_units: str = "mm",
        stl_kind: str = "solid",
        max_triangles: int = 200_000,
    ) -> AdapterResult[dict[str, Any]]:
        """Import a STEP, IGES, Parasolid or STL file as a saved ``.SLDPRT``.

        Args:
            file_path (str): The file to import.
            save_path (str | None): The ``.sldprt`` to write, or its folder;
                beside the file when None.
            into (str | None): None leaves the new part open and active;
                ``part`` or ``assembly`` needs that document active and
                closes the new part again, for an insert.
            overwrite (bool): Replace a ``.SLDPRT`` already there.
            stl_units (str): For STL, the unit its numbers are in.
            stl_kind (str): For STL, ``solid``, ``surface`` or ``graphics``.
            max_triangles (int): For an STL solid or surface, the most
                triangles.

        Returns:
            AdapterResult[dict[str, Any]]: The file written, its bodies and
            volume, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="import_model is not implemented by this adapter",
        )

    async def get_save_bodies(
        self, feature_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Read the active part's Save Bodies features (or one), unchanged.

        Args:
            feature_name (str | None): One feature; ``None`` reads them all.

        Returns:
            AdapterResult[dict[str, Any]]: ``features``: each one's bodies,
            files and options, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_save_bodies is not implemented by this adapter",
        )

    async def edit_save_bodies(
        self, feature_name: str, changes: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Change a Save Bodies feature's output files or options.

        Args:
            feature_name (str): The feature, e.g. ``Save Bodies1``.
            changes (dict[str, Any]): Any of ``files`` (body name to new
                path), ``assembly_path``, ``consume_body`` and
                ``copy_custom_properties``.

        Returns:
            AdapterResult[dict[str, Any]]: The feature read back, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="edit_save_bodies is not implemented by this adapter",
        )

    async def resplit_bodies(
        self, feature_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Update the existing part files the Save Bodies features write.

        Args:
            feature_name (str | None): One feature; ``None`` does them all.

        Returns:
            AdapterResult[dict[str, Any]]: Each file's status, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="resplit_bodies is not implemented by this adapter",
        )

    async def list_loaded_documents(self) -> AdapterResult[dict[str, Any]]:
        """Every loaded document, with or without a window, and the leftovers.

        Returns:
            AdapterResult[dict[str, Any]]: ``documents``, ``leftovers`` and
            ``count``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_loaded_documents is not implemented by this adapter",
        )

    async def close_leftover_documents(
        self, released: list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Close loaded documents with no window that no open document uses.

        Args:
            released: Paths a just-closed assembly held (``close_model``'s
                ``metadata["used_documents"]``), closed too when no open
                document uses them and they have no unsaved changes, even
                with a window of their own.

        Returns:
            AdapterResult[dict[str, Any]]: ``closed``, ``still_loaded``,
            ``kept_modified`` and ``in_use``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="close_leftover_documents is not implemented by this adapter",
        )

    async def list_assembly_parts(self) -> AdapterResult[dict[str, Any]]:
        """The active assembly's parts, once per file and configuration.

        Returns:
            AdapterResult[dict[str, Any]]: ``assembly`` and ``parts``, or
            error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_assembly_parts is not implemented by this adapter",
        )

    async def list_bodies(
        self, visible_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """List the solid bodies of the active part.

        Args:
            visible_only (bool): Only the visible bodies.

        Returns:
            AdapterResult[dict[str, Any]]: ``bodies`` (name, volume, box, face count)
            and ``count``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_bodies is not implemented by this adapter",
        )

    async def insert_part(
        self,
        file_path: str,
        configuration: str | None = None,
        translate_mm: list[float] | None = None,
        rotate_deg: float = 0.0,
        axis: str = "z",
        rotate_about_mm: list[float] | None = None,
        break_link: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert another part's solid bodies into the active part.

        Args:
            file_path (str): The ``.sldprt`` to insert.
            configuration (str | None): Its configuration; the active one when None.
            translate_mm (list[float] | None): Move the new bodies by this (mm).
            rotate_deg (float): Then turn them by this about ``axis``.
            axis (str): ``x``, ``y`` or ``z``.
            rotate_about_mm (list[float] | None): A point on the axis (mm).
            break_link (bool): Break the link to the inserted file.

        Returns:
            AdapterResult[dict[str, Any]]: the feature, ``bodies_added`` and their
            facts, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="insert_part is not implemented by this adapter",
        )

    async def combine_bodies(
        self, operation: str, main: str, tools: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Combine solid bodies of the active part: add, subtract or common.

        Args:
            operation (str): ``add``, ``subtract`` or ``common``.
            main (str): The main body.
            tools (list[str]): The tool bodies.

        Returns:
            AdapterResult[dict[str, Any]]: the feature, the result bodies and volumes,
            or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="combine_bodies is not implemented by this adapter",
        )

    async def move_copy_body(
        self,
        bodies: list[str],
        translate_mm: list[float] | None = None,
        rotate_deg: float = 0.0,
        axis: str = "z",
        rotate_about_mm: list[float] | None = None,
        copy: bool = False,
        copies: int = 1,
    ) -> AdapterResult[dict[str, Any]]:
        """Move or copy solid bodies of the active part.

        Args:
            bodies (list[str]): The bodies.
            translate_mm (list[float] | None): The shift (mm).
            rotate_deg (float): The turn about ``axis``.
            axis (str): ``x``, ``y`` or ``z``.
            rotate_about_mm (list[float] | None): A point on the axis (mm).
            copy (bool): Copy instead of moving.
            copies (int): How many copies.

        Returns:
            AdapterResult[dict[str, Any]]: the features, the copies and the moved
            bodies' shift, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="move_copy_body is not implemented by this adapter",
        )

    async def delete_keep_body(
        self, bodies: list[str], keep: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Delete solid bodies of the active part, or keep only them.

        Args:
            bodies (list[str]): The bodies.
            keep (bool): Keep these and delete the rest.

        Returns:
            AdapterResult[dict[str, Any]]: the feature and the bodies removed, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="delete_keep_body is not implemented by this adapter",
        )

    async def split_body(
        self,
        plane: str | None = None,
        sketch: str | None = None,
        body: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Split solid bodies of the active part along a plane or a sketch.

        Args:
            plane (str | None): The plane to split along.
            sketch (str | None): Or the sketch.
            body (str | None): Only this body.

        Returns:
            AdapterResult[dict[str, Any]]: the feature and the pieces, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="split_body is not implemented by this adapter",
        )

    async def body_clearance(
        self, body_a: str, body_b: str
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the minimum distance between two solid bodies of the active part.

        Args:
            body_a (str): One body.
            body_b (str): Another.

        Returns:
            AdapterResult[dict[str, Any]]: ``clearance_mm``, ``touching``,
            ``overlap_mm3`` and where, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="body_clearance is not implemented by this adapter",
        )

    async def make_mating_negative(
        self,
        target: str,
        tools: list[str],
        clearance_mm: float,
        directions: int = 32,
        axis: str = "y",
        method: str = "auto",
    ) -> AdapterResult[dict[str, Any]]:
        """Cut tool bodies, grown by a clearance, out of a target body.

        Args:
            target (str): The body to cut.
            tools (list[str]): The bodies whose negative is cut.
            clearance_mm (float): The gap left around them (mm).
            directions (int): Directions the copies are shifted in.
            axis (str): The axis the directions ring.
            method (str): ``auto``, ``indent`` or ``shifted_copies``.

        Returns:
            AdapterResult[dict[str, Any]]: the volume removed and the residual overlap,
            or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="make_mating_negative is not implemented by this adapter",
        )

    async def check_interference(
        self, params: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Check the active assembly for interfering components.

        Args:
            params (Any): Optional settings; ``coincident``, ``components``.

        Returns:
            AdapterResult[dict[str, Any]]: Interference details, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="check_interference is not implemented by this adapter",
        )

    async def measure_clearance(
        self,
        component_a: str,
        component_b: str,
        coarse: bool = False,
        timeout_s: float | None = None,
        faces: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the minimum distance between two components of the active assembly.

        The components are measured whole first (``method: components``, no
        faces); face pairs are measured when that gives no distance, or with
        ``faces``.

        Args:
            component_a (str): An instance name, as ``list_components`` gives it.
            component_b (str): Another one.
            coarse (bool): Measure only the nearest few face pairs by box, and
                give the bound the rest guarantee.
            timeout_s (float | None): Stop measuring face pairs after this
                many seconds, with the best found so far.
            faces (bool): Measure face pairs, naming the nearest faces,
                without measuring the components whole first.

        Returns:
            AdapterResult[dict[str, Any]]: ``clearance_mm``, ``touching``,
            ``point_a_mm``, ``point_b_mm``, ``face_a``, ``face_b``,
            ``pairs_checked``, ``complete``, ``at_least_mm`` and ``method``,
            or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="measure_clearance is not implemented by this adapter",
        )

    async def rotation_clearance(
        self,
        moving: str,
        other: str,
        axis: list[float],
        pivot_mm: list[float] | None = None,
        range_deg: list[float] | None = None,
        step_deg: float = 5.0,
        tolerance_deg: float = 0.1,
    ) -> AdapterResult[dict[str, Any]]:
        """Turn a body (part) or component (assembly) through an angle range.

        Args:
            moving (str): The body or component that turns.
            other (str): The one it must clear.
            axis (list[float]): The turn's axis direction (unit vector).
            pivot_mm (list[float] | None): A point on the axis, mm; the origin.
            range_deg (list[float] | None): ``[from, to]``, 0 inside it.
            step_deg (float): The coarse step.
            tolerance_deg (float): How finely contacts and minima are found.

        Returns:
            AdapterResult[dict[str, Any]]: ``min_clearance_mm`` and where,
            ``positive`` and ``negative`` first contacts, and the samples, or
            error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="rotation_clearance is not implemented by this adapter",
        )

    async def linear_travel(
        self,
        moving: str,
        direction: list[float],
        others: list[str] | None = None,
        axis_frame: str = "assembly",
        range_mm: list[float] | None = None,
        step_mm: float = 1.0,
        tolerance_mm: float = 0.01,
    ) -> AdapterResult[dict[str, Any]]:
        """Slide a body (part) or component (assembly) along a direction.

        Args:
            moving (str): The body or component that slides.
            direction (list[float]): The direction it slides (unit vector).
            others (list[str] | None): What it must not hit; every other one.
            axis_frame (str): ``assembly``, or ``moving`` for a direction in
                the moving component's own axes.
            range_mm (list[float] | None): ``[from, to]``, 0 inside it.
            step_mm (float): The coarse step.
            tolerance_mm (float): How finely contacts are found.

        Returns:
            AdapterResult[dict[str, Any]]: ``positive`` and ``negative`` first
            contacts and what they hit, ``free_travel_mm`` and the samples,
            or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="linear_travel is not implemented by this adapter",
        )

    async def enclosed_volume(
        self,
        components: list[str] | None = None,
        box_mm: list[float] | None = None,
        min_volume_mm3: float = 0.01,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the cavities components (or a part's bodies) close between them.

        Args:
            components (list[str] | None): The components (or bodies); all
                shown ones when None.
            box_mm (list[float] | None): Where to look; around them when None.
            min_volume_mm3 (float): Smaller cavities are ignored.

        Returns:
            AdapterResult[dict[str, Any]]: ``closed``, ``cavities`` and
            ``total_mm3``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="enclosed_volume is not implemented by this adapter",
        )

    async def volume_by_plane(
        self,
        plane: str | None = None,
        point_mm: list[float] | None = None,
        normal: list[float] | None = None,
        bodies: list[str] | None = None,
        enclosed: bool = False,
        density_g_cm3: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the active part's volume on each side of a plane.

        Args:
            plane (str | None): A reference plane's name.
            point_mm (list[float] | None): Or a point on the plane, mm.
            normal (list[float] | None): And its normal.
            bodies (list[str] | None): Only these bodies; all when None.
            enclosed (bool): Also the space the bodies enclose on each side.
            density_g_cm3 (float | None): The density for the masses.

        Returns:
            AdapterResult[dict[str, Any]]: ``above`` and ``below`` volumes and
            masses, per body, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="volume_by_plane is not implemented by this adapter",
        )

    async def cross_section(
        self,
        plane: str | None = None,
        point_mm: list[float] | None = None,
        normal: list[float] | None = None,
        axis: list[float] | None = None,
        axis_point_mm: list[float] | None = None,
        include: list[str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """The section of the active part, or assembly, by a plane.

        Args:
            plane (str | None): A reference plane's name.
            point_mm (list[float] | None): Or a point on the plane, mm.
            normal (list[float] | None): And its normal (a unit vector).
            axis (list[float] | None): The direction of an axis for the
                outlines' radii (a unit vector); None for no radii.
            axis_point_mm (list[float] | None): A point on that axis, mm.
            include (list[str] | None): Only these bodies (part) or
                components (assembly); all when None.

        Returns:
            AdapterResult[dict[str, Any]]: The section's regions and loops,
            each loop's area, perimeter, box and radii, and the net area, or
            error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="cross_section is not implemented by this adapter",
        )

    async def set_density(
        self, density_g_cm3: float, remove_material: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Give the active part a density without a library material.

        Args:
            density_g_cm3 (float): The density, g/cm³.
            remove_material (bool): Take an assigned material off first.

        Returns:
            AdapterResult[dict[str, Any]]: The density read back and whether
            the mass properties use it, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_density is not implemented by this adapter",
        )

    # Feature Editing
    async def delete_feature(
        self, name: str, delete_absorbed: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Delete a named feature or sketch from the active model.

        Args:
            name (str): Feature or sketch name.
            delete_absorbed (bool): Delete the feature's own sketch with it.

        Returns:
            AdapterResult[dict[str, Any]]: What was deleted, with
            ``absorbed_sketches`` and ``absorbed_sketches_left``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="delete_feature is not implemented by this adapter",
        )

    async def suppress_feature(
        self,
        name: str,
        suppress: bool = True,
        configurations: str | list[str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Suppress or unsuppress a named feature, mate or component.

        Args:
            name (str): Feature, mate or component name.
            suppress (bool): True to suppress, False to unsuppress.
            configurations (str | list[str] | None): Change it only there:
                ``"this"``, ``"all"`` or names; None for the active
                configuration. Callers pass it only when given.

        Returns:
            AdapterResult[dict[str, Any]]: The resulting state, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="suppress_feature is not implemented by this adapter",
        )

    async def manage_configurations(
        self, action: str, name: str, new_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add, activate, rename or delete a configuration of the active document.

        Args:
            action (str): ``add`` (a copy of the active one, made active),
                ``activate``, ``rename`` or ``delete``.
            name (str): The configuration.
            new_name (str | None): The new name, for ``rename``.

        Returns:
            AdapterResult[dict[str, Any]]: ``action``, ``configuration``,
            ``active``, ``previously_active`` and ``configurations``, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="manage_configurations is not implemented by this adapter",
        )

    async def rename_feature(
        self, old_name: str, new_name: str
    ) -> AdapterResult[dict[str, Any]]:
        """Rename an existing feature on the feature tree.

        Args:
            old_name (str): Current feature name.
            new_name (str): New feature name.

        Returns:
            AdapterResult[dict[str, Any]]: The old and new names, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="rename_feature is not implemented by this adapter",
        )

    async def undo(self, count: int = 1) -> AdapterResult[dict[str, Any]]:
        """Undo the last operations in the active model.

        Args:
            count (int): Number of steps to undo.

        Returns:
            AdapterResult[dict[str, Any]]: Whether the tree changed, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="undo is not implemented by this adapter",
        )

    async def set_units(self, unit_system: str) -> AdapterResult[dict[str, Any]]:
        """Set the active document's linear unit system.

        Args:
            unit_system (str): One of ``mm``, ``cm``, ``m``, ``in``, ``ft``.

        Returns:
            AdapterResult[dict[str, Any]]: What was applied, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_units is not implemented by this adapter",
        )

    async def list_open_documents(self) -> AdapterResult[list[dict[str, Any]]]:
        """Enumerate every document currently open in SolidWorks.

        Returns:
            AdapterResult[list[dict[str, Any]]]: One entry per open document
            (``title``, ``path``, ``type``, ``is_active``), or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_open_documents is not implemented by this adapter",
        )

    async def activate_document(
        self, title_or_path: str, *, list_documents: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Make an already-open document the active one.

        Args:
            title_or_path (str): Title, full path, or file name of an open
                document.
            list_documents (bool): Also return the documents open afterwards
                in ``metadata["open_documents"]`` (see ``open_model``).

        Returns:
            AdapterResult[dict[str, Any]]: What was activated, or error.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="activate_document is not implemented by this adapter",
        )

    async def use_document(self, title_or_path: str) -> AdapterResult[dict[str, Any]]:
        """Make an open document the one this session works on.

        The tool boundary calls it for a tool's ``document`` argument. This
        default activates it every time; an adapter that can tell it is
        already active skips that.

        Args:
            title_or_path (str): Title, full path, or file name of an open
                document.

        Returns:
            AdapterResult[dict[str, Any]]: As ``activate_document``.
        """
        return await self.activate_document(title_or_path)

    def take_document_notice(self) -> str | None:
        """A warning about another MCP server on this session's document, once.

        Returns:
            str | None: The warning, or None (this default: never one).
        """
        return None

    def connection_problem(self) -> str | None:
        """Why the adapter isn't connected, when it knows a reason worth telling.

        The tool boundary puts it in replies that fail for want of a
        connection (``SOLIDWORKS_MCP_SOLIDWORKS_PID`` names a SolidWorks that
        isn't running, say).

        Returns:
            str | None: The reason, or None (this default: never one).
        """
        return None

    @abstractmethod
    async def exit_sketch(self) -> AdapterResult[None]:
        """Exit sketch editing mode.

        Returns:
            AdapterResult[None]: The result produced by the operation.
        """
        pass

    # Analysis Operations
    @abstractmethod
    async def get_mass_properties(self) -> AdapterResult[MassProperties]:
        """Get mass properties of the current model.

        Returns:
            AdapterResult[MassProperties]: The result produced by the operation.
        """
        pass

    # Export Operations
    @abstractmethod
    async def export_image(self, payload: dict) -> AdapterResult[dict]:
        """Export a viewport screenshot (PNG/JPG) of the current model.

        Payload keys: file_path (str): Absolute output path. width (int): Image width in pixels.
        height (int): Image height in pixels. view_orientation (str): One of "isometric",
        "front", "top", "right", "back", "bottom", "current".

        Args:
            payload (dict): The payload value.

        Returns:
            AdapterResult[dict]: The result produced by the operation.
        """
        pass

    @abstractmethod
    async def export_file(
        self, file_path: str, format_type: str
    ) -> AdapterResult[None]:
        """Export the current model to a file.

        Args:
            file_path (str): Path to the target file.
            format_type (str): The format type value.

        Returns:
            AdapterResult[None]: The result produced by the operation.
        """
        pass

    async def export_stl_with_settings(
        self, file_path: str, settings: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Export the active document to STL with these mesh settings for this file.

        SolidWorks keeps the STL options as the user's preferences; they are
        changed for the export and put back afterwards.

        Args:
            file_path (str): Path to the ``.stl`` file.
            settings (dict[str, Any]): Any of ``resolution``, ``deviation_mm``,
                ``angle_deg``, ``units`` and ``binary``.

        Returns:
            AdapterResult[dict[str, Any]]: ``file_path`` and ``mesh`` (the
            settings ``applied``, and whether the user's were ``restored``).
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="export_stl_with_settings is not implemented by this adapter",
        )

    # Dimension Operations
    @abstractmethod
    async def get_dimension(
        self, name: str, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Get the value of a dimension.

        Args:
            name (str): The name value.
            configurations (str | list[str] | None): Also read it in these
                configurations: ``"this"``, ``"all"`` or names. Callers pass
                it only when given, so an adapter without it still works.

        Returns:
            AdapterResult[dict[str, Any]]: ``value``, ``units`` and ``kind``;
            with ``configurations``, ``by_configuration``.
        """
        pass

    @abstractmethod
    async def set_dimension(
        self, name: str, value: float, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Set the value of a dimension.

        Args:
            name (str): The name value.
            value (float): The value value.
            configurations (str | list[str] | None): Set it only there:
                ``"this"``, ``"all"`` or names. Callers pass it only when
                given, so an adapter without it still works.

        Returns:
            AdapterResult[dict[str, Any]]: ``old_value``, ``new_value``, ``units``
            and ``kind``; with ``configurations``, also ``configurations``
            (those reached) and ``by_configuration``.
        """
        pass

    # Utility Methods
    def update_metrics(self, operation_time: float, success: bool) -> None:
        """Update adapter metrics.

        Args:
            operation_time (float): The operation time value.
            success (bool): The success value.

        Returns:
            None: None.
        """
        self._metrics["operations_count"] += 1
        if not success:
            self._metrics["errors_count"] += 1

        # Update average response time
        current_avg = self._metrics["average_response_time"]
        count = self._metrics["operations_count"]
        self._metrics["average_response_time"] = (
            current_avg * (count - 1) + operation_time
        ) / count

    def get_metrics(self) -> dict[str, Any]:
        """Get adapter metrics.

        Returns:
            dict[str, Any]: A dictionary containing the resulting values.
        """
        return self._metrics.copy()

    # --- Engineering-data and drawing-documentation methods ---

    async def list_model_dimensions(
        self,
        feature_name: str | None = None,
    ) -> AdapterResult[list[dict[str, Any]]]:
        """List every dimension in the active part or assembly.

        Returns:
            AdapterResult[list[dict[str, Any]]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_model_dimensions is not implemented by this adapter",
        )

    async def list_equations(self) -> AdapterResult[dict[str, Any]]:
        """List the active model's global variables and equations.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_equations is not implemented by this adapter",
        )

    async def set_equations(
        self, equations: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Add or replace equations of the active model, all or nothing.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_equations is not implemented by this adapter",
        )

    async def delete_equation(
        self, equation: str | int
    ) -> AdapterResult[dict[str, Any]]:
        """Delete one equation of the active model by its name or index.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="delete_equation is not implemented by this adapter",
        )

    async def create_thread(
        self,
        size: str,
        edge_point: list[float],
        length_mm: float,
        internal: bool = False,
        diameter_offset_mm: float | None = None,
        start_offset_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Make a modeled ISO metric thread from the circular edge at ``edge_point``.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_thread is not implemented by this adapter",
        )

    async def create_helix(
        self, params: HelixParameters
    ) -> AdapterResult[dict[str, Any]]:
        """Make a helix or spiral on a new circle sketch.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_helix is not implemented by this adapter",
        )

    async def create_hole_wizard_hole(
        self,
        kind: str,
        size: str,
        face_point: list[float],
        side: str | None = None,
        depth_mm: float | None = None,
        fit: str | None = None,
        thread: str = "cosmetic",
    ) -> AdapterResult[dict[str, Any]]:
        """Make an ISO Hole Wizard hole on the flat face at ``face_point``.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_hole_wizard_hole is not implemented by this adapter",
        )

    async def measure_entities(
        self,
        entities: list[str],
    ) -> AdapterResult[dict[str, Any]]:
        """Measure one or two selected entities.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="measure_entities is not implemented by this adapter",
        )

    async def get_material(
        self,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Read the material assigned to the active part.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_material is not implemented by this adapter",
        )

    async def set_material(
        self,
        material_name: str,
        database: str | None = None,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Assign a material to the active part.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_material is not implemented by this adapter",
        )

    async def list_available_materials(
        self,
        search: str | None = None,
    ) -> AdapterResult[list[dict[str, str]]]:
        """List materials from the configured material libraries.

        Returns:
            AdapterResult[list[dict[str, str]]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="list_available_materials is not implemented by this adapter",
        )

    async def get_custom_properties(
        self,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Read the custom properties of the active document.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="get_custom_properties is not implemented by this adapter",
        )

    async def set_custom_property(
        self,
        name: str,
        value: str,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create or overwrite one custom property.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_custom_property is not implemented by this adapter",
        )

    async def export_flat_pattern(
        self,
        file_path: str,
    ) -> AdapterResult[dict[str, Any]]:
        """Export the active sheet-metal part's flat pattern.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="export_flat_pattern is not implemented by this adapter",
        )

    async def insert_model_dimensions(
        self,
        view_name: str | None = None,
        include_hole_wizard: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Bring model dimensions into drawing views.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="insert_model_dimensions is not implemented by this adapter",
        )

    async def arrange_dimensions(
        self,
        view_name: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Move drawing dimensions so none overlaps, then verify.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="arrange_dimensions is not implemented by this adapter",
        )

    async def insert_bom_table(
        self,
        view_name: str,
        template_path: str | None = None,
        bom_type: str = "top_level_only",
        x_mm: float | None = None,
        y_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a BOM table anchored to an assembly drawing view.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="insert_bom_table is not implemented by this adapter",
        )

    async def set_sheet_scale(
        self,
        numerator: float,
        denominator: float,
    ) -> AdapterResult[dict[str, Any]]:
        """Set the active drawing sheet's scale.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="set_sheet_scale is not implemented by this adapter",
        )

    async def add_gtol(
        self,
        characteristic: str,
        tolerance: float,
        x_mm: float,
        y_mm: float,
        diameter_zone: bool = False,
        material_condition: str = "none",
        datums: list[str] | None = None,
        attach_at_mm: tuple[float, float] | None = None,
        dimension: tuple[str, str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Add a GD&T feature control frame to the active drawing.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_gtol is not implemented by this adapter",
        )

    async def add_datum_tag(
        self,
        label: str,
        attach_at_mm: tuple[float, float],
        x_mm: float,
        y_mm: float,
    ) -> AdapterResult[dict[str, Any]]:
        """Add a datum feature symbol on a drawing edge.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="add_datum_tag is not implemented by this adapter",
        )

    async def create_standard_drawing(
        self,
        model_path: str,
        output_dir: str | None = None,
        title: str | None = None,
        subtitle: str | None = None,
        drawing_number: str | None = None,
        author: str = "",
        revision: str = "A",
        company: str = "",
        drawn_date: str | None = None,
        notes: list[str] | None = None,
        include_isometric: bool = True,
        write_model_properties: bool = True,
        title_block_text_height_mm: float | None = None,
        include_bom: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Create a complete standard A3 drawing.

        Returns:
            AdapterResult[dict[str, Any]]: Error unless the adapter implements it.
        """
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="create_standard_drawing is not implemented by this adapter",
        )
