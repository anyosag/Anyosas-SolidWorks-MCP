"""Feature-domain mixin for PyWin32 SolidWorks operations."""

from __future__ import annotations

import heapq
import math
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

from .. import sw_type_info
from ..base import (
    AdapterResult,
    AdapterResultStatus,
    ExtrusionParameters,
    LoftParameters,
    RevolveParameters,
    SolidWorksFeature,
    SweepParameters,
)
from . import (
    built_check,
    cut_check,
    cut_side,
    edge_feature_check,
    limits,
    quiet,
    sketch_contours,
    sketch_regions,
)
from .com_utils import as_list
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .pattern_seeds import no_plan, plan_for
from .summary_reuse import read_summary


class SolidWorksFeaturesMixin:
    """Expose SolidWorks feature methods via mixin-local implementation helpers."""

    async def create_extrusion(
        self, params: ExtrusionParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Extrude a sketch; crossing contours are built as their union when safe.

        Args:
            params: The extrusion; see :func:`_create_extrusion_impl`.

        Returns:
            AdapterResult[SolidWorksFeature]: See :func:`_create_extrusion_impl`,
            and :func:`_union_or_explained` for a failure.
        """

        async def build(again: Any) -> AdapterResult[SolidWorksFeature]:
            return _create_extrusion_impl(self, again)

        return await _union_or_explained(
            self, _create_extrusion_impl(self, params), params, build
        )

    async def create_revolve(
        self, params: RevolveParameters
    ) -> AdapterResult[SolidWorksFeature]:
        return _create_revolve_impl(self, params)

    async def create_sweep(
        self, params: SweepParameters
    ) -> AdapterResult[SolidWorksFeature]:
        return _create_sweep_impl(self, params)

    async def create_loft(
        self, params: LoftParameters
    ) -> AdapterResult[SolidWorksFeature]:
        return _create_loft_impl(self, params)

    async def create_cut_extrude(
        self, params: ExtrusionParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Cut with a sketch; an unset direction cuts the side with more material.

        Args:
            params: The cut; see :func:`_create_cut_extrude_impl`.

        Returns:
            AdapterResult[SolidWorksFeature]: See
            :func:`_create_cut_extrude_choosing_side`, and
            :func:`_union_or_explained` for a failure.
        """

        async def build(again: Any) -> AdapterResult[SolidWorksFeature]:
            return await _create_cut_extrude_choosing_side(self, again)

        result = await _create_cut_extrude_choosing_side(self, params)
        return await _union_or_explained(self, result, params, build)

    async def add_fillet(
        self, radius: float, edge_names: list[str]
    ) -> AdapterResult[SolidWorksFeature]:
        """Fillet edges, then confirm the model's volume actually changed.

        ``IModelDoc2.FeatureFillet3`` can report success without building
        anything, so besides the feature-count check inside
        :func:`_add_fillet_impl` the volume is compared before and after,
        here in the async layer. Only a volume the summary shows unchanged
        is failure (:func:`built_check.volume_unchanged`): a share of the
        part's volume (it was 1e-7) would fail a 0.3 mm fillet along a 5 mm
        edge of a 1,000,000 mm³ part, which removes 0.097 mm³. An unreadable
        volume is not treated as failure.

        The volume is read with ``get_model_geometry_summary``, which doesn't
        rebuild: ``get_mass_properties`` starts with ``ForceRebuild3``, and a
        rebuild clears the selection (COM pitfall #23), so a fillet of the
        current selection (``select_edges``, ``select_face_edges``, empty
        ``edge_names``) found nothing selected (first live run, 2026-11-11).

        The edges it holds, and the features below the rollback bar, are
        checked by the fillet's tree name when the feature the closure read
        (``GetLastFeatureAdded``) turns out to be another one
        (:func:`_facts_by_name`).

        Args:
            radius: Fillet radius in millimetres.
            edge_names: Edge names, ``"x,y,z"`` points or ``"face:x,y,z"``
                specs; see :func:`_add_fillet_impl`.

        Returns:
            AdapterResult[SolidWorksFeature]: The fillet, with
            ``volume_before`` / ``volume_after`` and ``geometry_before`` /
            ``geometry_after`` (the summaries) in its properties when they
            could be read, and the edge facts of :func:`_edge_facts`.
            ``ERROR`` when the volume did not change.
        """
        before = await _summary_keeping_selection(self, before_feature=True)
        volume_before = _summary_volume(before)
        # FeatureFillet3 on SW 2025+ returns a number, not the feature, so the
        # new fillet's name comes from the tree (listing keeps the selection).
        tree_before = await self.list_features(include_suppressed=True)

        result = _add_fillet_impl(self, radius, edge_names)
        if result.is_success and result.data is not None:
            _name_from_tree(result.data, tree_before, await self.list_features(True))
            _facts_by_name(self, result.data)
        if not result.is_success or result.data is None or volume_before is None:
            return result

        after = await _summary_keeping_selection(self)
        result.data.properties["geometry_before"] = before
        result.data.properties["geometry_after"] = after
        volume_after = _summary_volume(after)
        if volume_after is None:
            return result
        if built_check.volume_unchanged(volume_before, volume_after):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"The fillet changed nothing (volume stayed at "
                    f"{volume_before:.3f} mm3). SolidWorks accepted the call "
                    "but filleted no edge; check that the specs name edges or "
                    "faces of the body."
                ),
            )
        result.data.properties["volume_before"] = volume_before
        result.data.properties["volume_after"] = volume_after
        return result

    async def add_chamfer(
        self,
        distance: float,
        edge_names: list[str],
        angle: float = 45.0,
        flip: bool = False,
    ) -> AdapterResult[SolidWorksFeature]:
        """Chamfer edges, and read the part before and after it.

        The summaries are read as ``add_fillet`` reads them, without a
        rebuild, so a chamfer of the current selection still finds it.

        Args:
            distance: Chamfer distance in millimetres.
            edge_names: Edge names, ``"x,y,z"`` points or ``"face:x,y,z"``
                specs; see :func:`_add_chamfer_impl`.
            angle: Chamfer angle in degrees.
            flip: Measure ``distance`` along the other face.

        Returns:
            AdapterResult[SolidWorksFeature]: The chamfer, with
            ``geometry_before`` / ``geometry_after`` in its properties when
            the volume read before it, and the edge facts of
            :func:`_edge_facts`.
        """
        before = await _summary_keeping_selection(self, before_feature=True)
        result = _add_chamfer_impl(self, distance, edge_names, angle, flip)
        if not result.is_success or result.data is None:
            return result
        if _summary_volume(before) is not None:
            result.data.properties["geometry_before"] = before
            result.data.properties["geometry_after"] = await _summary_keeping_selection(
                self
            )
        return result

    async def delete_feature(
        self, name: str, delete_absorbed: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Delete a feature and report every feature that went with it.

        Before the delete, the features it can take are read: the feature's
        dependents (``IFeature.GetChildren``, followed down) and the sketches
        they absorbed; after it, each is looked up with ``FeatureByName``,
        and those gone become ``removed_features``
        (:func:`_delete_feature_impl` with ``name_removed``). Listing the
        tree before and after cost about 6 s a delete; the tree is listed
        (once, after the delete) only when ``GetFeatureCount`` changed by a
        different number (:func:`_removed_against_tree`).

        Args:
            name: The feature or sketch to delete.
            delete_absorbed: Delete the feature's own sketch with it.

        Returns:
            AdapterResult[dict[str, Any]]: The delete's data plus
            ``removed_features`` in tree order (just ``name`` when none could
            be read), ``removed_unnamed`` when more went than could be named,
            ``absorbed_sketches`` and ``absorbed_sketches_left`` (those still
            in the tree).
        """
        result = _delete_feature_impl(self, name, delete_absorbed, name_removed=True)
        if not result.is_success:
            return result
        data = dict(result.data or {})
        removed, unnamed = await _removed_against_tree(
            self,
            list(data.get("removed_features") or []),
            data.get("features_removed"),
            name.split("@", 1)[0],
        )
        data["removed_features"] = removed
        if unnamed:
            data["removed_unnamed"] = unnamed
        data["absorbed_sketches_left"] = [
            sketch
            for sketch in data.get("absorbed_sketches") or []
            if sketch not in data["removed_features"]
        ]
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=data,
            execution_time=result.execution_time,
        )

    async def suppress_feature(
        self,
        name: str,
        suppress: bool = True,
        configurations: str | list[str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Suppress or unsuppress a feature, mate or component.

        A part's feature given no ``configurations`` goes the old way
        (:func:`_suppress_feature_impl`). In an assembly a component is found
        first (``configurations.set_suppression``); ``configurations``
        (``"this"``, ``"all"`` or names) changes it only there.

        Args:
            name: The feature, mate or component.
            suppress: True to suppress, False to unsuppress.
            configurations: Where; None for the active configuration.

        Returns:
            AdapterResult[dict[str, Any]]: ``feature``, ``requested``,
            ``suppressed``, ``was_suppressed``; with a component or
            ``configurations`` also ``kind``, ``configurations`` and
            ``by_configuration``.
        """
        from . import configurations as configs
        from .io import _doc_type

        try:
            scope = configs.read_scope(configurations)
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        kind = _doc_type(self)
        if scope is None and kind != 2:  # swDocASSEMBLY
            return _suppress_feature_impl(self, name, suppress)
        if not getattr(self, "currentModel", None):
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        return cast(
            AdapterResult[dict[str, Any]],
            self._handle_com_operation(  # type: ignore[attr-defined]
                "suppress_feature",
                lambda: configs.set_suppression(
                    self,
                    self.currentModel,  # type: ignore[attr-defined]
                    name,
                    suppress,
                    scope,
                    kind == 2,
                    lambda: _suppress_in_active(self, name, suppress),
                ),
            ),
        )

    async def edit_feature(
        self, name: str, changes: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Change an existing feature's parameters (``feature_editing``).

        New edges for a fillet or chamfer also get the part's volume before
        and after, read as ``add_fillet`` reads it: without a rebuild, which
        would clear the selection ``edges: "selection"`` takes.

        Args:
            name: The feature's tree name.
            changes: ``depth`` (mm), ``end_condition``, ``reverse_direction``,
                ``angle`` (degrees) or ``radius`` (mm); for a fillet or
                chamfer ``edges: "selection"`` or ``edge_rules`` (a
                ``select_edges`` query).

        Returns:
            AdapterResult[dict[str, Any]]: ``feature``, ``type``, ``before``
            and ``after`` (read back after the rebuild); with new edges also
            ``edges_before``, ``edges_given``, ``edges_after`` and, when the
            volume reads both times, ``measured_change``.
        """
        from .feature_editing import EDGE_CHANGES, edit_feature

        replacing = bool(EDGE_CHANGES & set(changes)) and bool(
            getattr(self, "currentModel", None)
        )
        volume_before = await _volume_keeping_selection(self) if replacing else None
        result = _feature_edit_operation(
            self,
            "edit_feature",
            lambda: edit_feature(self, name, changes, _null_callout()),
        )
        if volume_before is None or not result.is_success:
            return result
        volume_after = await _volume_keeping_selection(self)
        if volume_after is not None and isinstance(result.data, dict):
            result.data["measured_change"] = {
                "volume_before_mm3": volume_before,
                "volume_after_mm3": volume_after,
                "volume_delta_mm3": round(volume_after - volume_before, 4),
            }
        return result

    async def set_rollback(
        self, before: str | None = None, after: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Move the rollback bar before or after a feature, or to the end.

        Args:
            before: Put the bar just above this feature.
            after: Put the bar just below this feature.

        Returns:
            AdapterResult[dict[str, Any]]: ``position`` and ``rolled_back``.
        """
        from .feature_editing import set_rollback

        return _feature_edit_operation(
            self, "set_rollback", lambda: set_rollback(self, before, after)
        )

    async def get_feature_definition(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Read a feature's parameters without editing it (``inspection``).

        Args:
            name: The feature's tree name.

        Returns:
            AdapterResult[dict[str, Any]]: ``feature``, ``type``,
            ``suppressed``, ``known_type``, ``parameters``, ``dimensions``,
            and ``sketch`` or ``note`` when they apply.
        """
        from .inspection import feature_definition

        return _feature_edit_operation(
            self,
            "get_feature_definition",
            lambda: feature_definition(self, name),
        )

    async def get_sketch(
        self, name: str, detail: str = "full"
    ) -> AdapterResult[dict[str, Any]]:
        """Read a sketch's plane and segments without opening it (``inspection``).

        Args:
            name: The sketch's tree name.
            detail: ``"full"`` or ``"summary"`` (``inspection.read_sketch``).

        Returns:
            AdapterResult[dict[str, Any]]: ``sketch``, ``kind``, ``plane``,
            ``references``, ``axes``, ``segments`` and ``segment_counts``;
            a summary's counts, circles, dimensions, relations and state.
        """
        from .inspection import read_sketch

        return _feature_edit_operation(
            self, "get_sketch", lambda: read_sketch(self, name, detail)
        )

    async def rename_feature(
        self, old_name: str, new_name: str
    ) -> AdapterResult[dict[str, Any]]:
        """Rename a feature on the active model's tree.

        Args:
            old_name: The feature's current name.
            new_name: The name to give it.

        Returns:
            AdapterResult[dict[str, Any]]: Delegates to
            :func:`_rename_feature_impl`; see it for the payload shape.
        """
        return _rename_feature_impl(self, old_name, new_name)

    async def undo(self, count: int = 1) -> AdapterResult[dict[str, Any]]:
        return _undo_impl(self, count)

    async def create_reference_plane(
        self,
        reference: str,
        offset: float = 0.0,
        angle: float = 0.0,
        flip: bool = False,
        axis: str | None = None,
        face_point: list[float] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        return _create_reference_plane_impl(
            self, reference, offset, angle, flip, axis, face_point
        )

    async def create_axis(self, reference: str) -> AdapterResult[dict[str, Any]]:
        return _create_axis_impl(self, reference)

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
            mode: ``"along_curve"`` or ``"face_center"``.
            x: X of a point on the target edge/face, in millimetres.
            y: Y of a point on the target edge/face, in millimetres.
            z: Z of a point on the target edge/face, in millimetres.
            distance: For ``along_curve``, offset from the edge start in mm.
            percent: For ``along_curve``, position as 0-100 of edge length.

        Returns:
            AdapterResult[dict[str, Any]]: Delegates to
            :func:`_create_reference_point_impl`; see it for the payload shape.
        """
        return _create_reference_point_impl(self, mode, x, y, z, distance, percent)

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

        ``FeatureCircularPattern5`` returns a Feature object whether or not it
        produced anything, so :func:`built_check.refusal` decides: SolidWorks'
        error code on the new pattern, then any change in the part's volume,
        then (the volume unread) the pattern's faces. The change is no longer
        weighed against the part: no change beyond 0.01 % of its volume was
        "nothing", and a correct ring of 0.5 mm wells on a 27,000 mm³ part
        changed it by less (MMPLA_Base_v38, 2026-12-15).

        Instances landing off the parent body are silently dropped by
        SolidWorks, so the volume changes by less than ``count - 1`` times
        the seed. That is correct behaviour, not a failure - only no change
        at all means the pattern did nothing.

        The volume is read with the summary read, which neither rebuilds nor
        clears the selection, not ``get_mass_properties`` (a rebuild and the
        whole model's mass properties, twice a call). Inside
        ``execute_workflow`` the read before is the last feature's read
        after (``summary_reuse``), and this read after the next one's before.

        Args:
            features: Names of the features to pattern.
            axis: Name of the axis to rotate about, e.g. ``"Axis1"`` from
                ``create_axis``.
            count: Total number of instances including the original.
            angle: Degrees. With ``equal_spacing`` the total angle the
                instances are spread over (360 by default); without it the
                angle between neighbouring instances - SolidWorks reads its
                ``Spacing`` argument both ways.
            equal_spacing: Whether ``angle`` is the total (True) or the step.
            reverse_direction: Pattern the other way round the axis.

        Returns:
            AdapterResult[dict[str, Any]]: What was patterned, ``faces_made``
            (and ``rebuild_issue`` for a warning), and the volume before,
            after and its change (None when unread). ``ERROR`` when nothing
            could be selected or the pattern built nothing.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        before = await _summary_keeping_selection(self, before_feature=True)
        result = _pattern_circular_impl(
            self, features, axis, count, angle, equal_spacing, reverse_direction
        )
        if not result.is_success:
            return result
        return await _checked_build(
            self,
            result,
            before,
            built_check.Wording(
                what="circular pattern",
                nothing="The circular pattern produced no geometry",
                advice=(
                    f"Check that '{axis}' is a real axis in the tree and that "
                    "the instances land on the parent body."
                ),
                unknown="whether any instances were created",
            ),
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
        """Repeat features or bodies along one or two directions (``patterns``).

        It reads no volume itself: the tool measures the part before and
        after with the summary read, which keeps the selection and doesn't
        rebuild, and fails when the change rounds to 0 (no share of the
        part's volume, which failed small seeds in :meth:`pattern_circular`).

        Returns:
            AdapterResult[dict[str, Any]]: See :func:`patterns.pattern_linear`.
        """
        from .patterns import pattern_linear

        return pattern_linear(
            self,
            features,
            direction,
            count,
            spacing,
            direction2,
            count2,
            spacing2,
            reverse_direction,
            reverse_direction2,
            bodies,
        )

    async def mirror_feature(
        self,
        features: list[str],
        mirror_plane: str,
        merge: bool = True,
        mirror_bodies: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Mirror solid bodies or features about a plane.

        ``InsertMirrorFeature`` returns a Feature object even when it mirrored
        nothing, so :func:`built_check.refusal` decides, as for
        :meth:`pattern_circular`: SolidWorks' error code, then any change in
        the part's volume (a mirrored cut lowers it, a mirrored boss or body
        raises it), then (the volume unread) the mirror's faces. No change
        beyond 0.1 % of the part's volume was "nothing", which failed every
        mirrored feature smaller than that, such as a 0.5 mm well on a
        27,000 mm³ part.

        The volume is read with the summary read (no rebuild, the selection
        kept; inside ``execute_workflow`` the read before is the last
        feature's read after). ``CreateMassProperty().Volume`` read inline
        would return ``None`` while a plane is selected.

        Args:
            features: Names of the bodies (or features) to mirror. For a body
                mirror these are the names as they appear under Solid Bodies,
                which for a lofted wing is the loft's own name.
            mirror_plane: Plane to mirror about, e.g. ``"Right Plane"``.
            merge: Merge the mirrored result with the original.
            mirror_bodies: Mirror whole solid bodies rather than features.
                Defaults to ``True``, which is what works for anything built
                from a loft or sweep: SolidWorks only resolves a *feature*
                mirror when the feature's own sketch sits on the mirror plane,
                so a wing lofted between stations offset from the centreline
                cannot be feature-mirrored. Measured on SW 2025: body mirroring
                a 1819569 mm^3 wing about the Right Plane gave 3636460 mm^3.

        Returns:
            AdapterResult[dict[str, Any]]: What was mirrored, ``faces_made``
            (and ``rebuild_issue`` for a warning), and the volume before,
            after and its change (None when unread). ``ERROR`` when nothing
            was selected, the call failed, or the mirror built nothing.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        before = await _summary_keeping_selection(self, before_feature=True)
        result = _mirror_feature_impl(
            self, features, mirror_plane, merge, mirror_bodies
        )
        if not result.is_success:
            return result
        return await _checked_build(
            self,
            result,
            before,
            built_check.Wording(
                what="mirror",
                nothing="The mirror produced no new geometry",
                advice=(
                    "With mirror_bodies=False this happens whenever the "
                    "feature's own sketch does not sit on the mirror plane; try "
                    "mirror_bodies=True to mirror the solid body instead."
                ),
                unknown="whether any geometry was produced",
            ),
        )


async def _checked_build(
    adapter: Any,
    result: AdapterResult[dict[str, Any]],
    before: dict[str, Any] | None,
    wording: built_check.Wording,
) -> AdapterResult[dict[str, Any]]:
    """A new pattern's or mirror's result with the volume, or why it built nothing.

    :func:`built_check.refusal` decides: SolidWorks' error code, then any
    change in the part's volume, then (the volume unread) the feature's
    faces. The part is read after the feature with the summary read (no
    rebuild), unless SolidWorks failed it or the volume before didn't read.

    Args:
        adapter: A connected adapter.
        result: The pattern or mirror call's successful result.
        before: The part's summary before the call, or None.
        wording: How the feature says it built nothing.

    Returns:
        AdapterResult[dict[str, Any]]: ``result`` with the volumes
        (:func:`_with_volume_change`), or ``ERROR`` when it built nothing.
    """
    data = dict(result.data or {})
    volume_before = _summary_volume(before)
    volume_after = None
    if volume_before is not None and not built_check.failed(data):
        volume_after = _summary_volume(await _summary_keeping_selection(adapter))
    error = built_check.refusal(data, volume_before, volume_after, wording)
    if error is not None:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=error,
            execution_time=result.execution_time,
        )
    return _with_volume_change(
        AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=data,
            execution_time=result.execution_time,
        ),
        volume_before,
        volume_after,
    )


def _with_volume_change(
    result: AdapterResult[dict[str, Any]],
    before: float | None,
    after: float | None,
) -> AdapterResult[dict[str, Any]]:
    """A pattern or mirror's result, with the volume it changed.

    Args:
        result: The feature call's successful result.
        before: The part's volume before, in mm³ (None when unread).
        after: The part's volume after, in mm³ (None when unread).

    Returns:
        AdapterResult[dict[str, Any]]: ``result``'s data plus
        ``volume_before``, ``volume_after``, ``volume_change`` (negative for a
        cut) and ``volume_ratio``; the last two None unless both were read
        (the ratio also for no volume before).
    """
    data = dict(result.data or {})
    data["volume_before"] = before
    data["volume_after"] = after
    data["volume_change"] = None
    data["volume_ratio"] = None
    if before is not None and after is not None:
        data["volume_change"] = round(after - before, built_check.VOLUME_DECIMALS)
        data["volume_ratio"] = round(after / before, 6) if before else None
    return AdapterResult(
        status=AdapterResultStatus.SUCCESS,
        data=data,
        execution_time=result.execution_time,
    )


#: ``end_condition`` spellings accepted by ``create_extrusion``, keyed by the
#: name with case, spaces, ``_`` and ``-`` removed.
_EXTRUSION_END_CONDITIONS = {
    "blind": ("Blind", "swEndCondBlind"),
    "midplane": ("MidPlane", "swEndCondMidPlane"),
    "throughall": ("ThroughAll", "swEndCondThroughAll"),
    "uptonext": ("UpToNext", "swEndCondUpToNext"),
}


#: ``swThinWallType_e`` for each ``thin_side``.
_THIN_SIDES: dict[str, int] = {"one_side": 0, "other_side": 1, "mid_plane": 2}

#: ``swStartConditions_e.swStartOffset``: the feature starts on a plane offset
#: from the sketch plane by ``StartOffset`` (``swStartSketchPlane`` is 0).
_START_OFFSET = 3


def _start_condition(adapter: Any, offset_mm: float) -> tuple[int, float, bool]:
    """``T0``, ``StartOffset`` and ``FlipStartOffset`` for an extrude or a cut.

    ``FeatureExtrusion3``, ``FeatureExtrusionThin2`` and ``FeatureCut4`` take
    the start the same way: ``T0`` (``swStartConditions_e``), a positive
    offset in metres, and a flag for its side. Before ``start_offset`` the
    Dipper build made about 32 reference planes only to start features at a
    depth.

    Args:
        adapter: Adapter whose ``constants`` may hold ``swStartSketchPlane``.
        offset_mm: Signed offset in mm: positive along the sketch normal,
            negative against it (``FlipStartOffset``); 0 starts on the plane.

    Returns:
        tuple[int, float, bool]: ``(T0, StartOffset in metres, FlipStartOffset)``.
    """
    if not offset_mm:
        return adapter.constants.get("swStartSketchPlane", 0), 0.0, False
    return _START_OFFSET, abs(float(offset_mm)) / 1000.0, float(offset_mm) < 0.0


def _extrusion_end_condition(
    adapter: Any, end_condition: str, both_directions: bool
) -> tuple[str, int]:
    """Resolve a boss extrusion's first-direction end condition.

    ``both_directions=True`` means mid-plane whatever ``end_condition`` says,
    which is what the thin-wall branch always did. Before this was shared,
    the solid branch passed ``swEndCondBlind`` unconditionally, so a
    "both directions" extrusion silently came out one-sided.

    Args:
        adapter: Adapter whose ``constants`` hold the ``swEndCond*`` values.
        end_condition: Requested condition, e.g. ``"Blind"`` or ``"Mid Plane"``.
        both_directions: Extrude symmetrically about the sketch plane.

    Returns:
        tuple[str, int]: The canonical name and its ``swEndCondition_e`` value.

    Raises:
        ValueError: When ``end_condition`` is not one this call supports.
    """
    if both_directions:
        key = "midplane"
    else:
        key = "".join(c for c in end_condition.lower() if c not in " _-") or "blind"
    if key not in _EXTRUSION_END_CONDITIONS:
        supported = ", ".join(name for name, _ in _EXTRUSION_END_CONDITIONS.values())
        raise ValueError(
            f"Unsupported extrusion end_condition {end_condition!r}; "
            f"use one of: {supported}"
        )
    name, constant = _EXTRUSION_END_CONDITIONS[key]
    return name, adapter.constants[constant]


def _create_extrusion_impl(
    adapter: Any, params: ExtrusionParameters
) -> AdapterResult[SolidWorksFeature]:
    """Create a boss-extrude feature from the active sketch profile.

    Attempts the modern ``FeatureExtrusion3`` COM call first; falls back to the
    legacy ``FeatureExtrusion2`` signature when the newer overload is absent.
    When ``params.thin_feature`` is truthy, the thin-wall variants
    (``FeatureExtrusionThin2`` / ``FeatureExtruThin2``) are used instead.

    All depth and thickness values are provided in millimetres and converted
    to metres internally.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` instance.  Must have a
            non-``None`` ``currentModel`` and a valid ``FeatureManager``.
        params: Extrusion parameter bag.  Relevant fields:
            - ``depth`` (float): Extrude depth in mm.
            - ``draft_angle`` (float): Draft angle in degrees.  Default 0.
            - ``reverse_direction`` (bool): Flip the extrusion direction.
            - ``thin_feature`` (bool): Produce a thin-wall body.
            - ``thin_thickness`` (float | None): Wall thickness in mm when
              ``thin_feature`` is ``True``.
            - ``merge_result`` (bool): Merge with existing bodies.  Default
              ``True``.
            - ``both_directions`` (bool): Extrude symmetrically in both
              directions from the sketch plane (mid-plane): ``depth`` is the
              total thickness, half on each side.
            - ``end_condition`` (str): ``"Blind"`` (default), ``"MidPlane"``,
              ``"ThroughAll"`` or ``"UpToNext"`` - see
              :func:`_extrusion_end_condition`.
            - ``auto_fillet_corners`` (bool): Round sharp thin-wall corners.
            - ``fillet_corners_radius`` (float): Corner fillet radius in mm.
            - ``start_offset`` (float): Start this many mm off the sketch
              plane (:func:`_start_condition`).
            - ``draft_outward`` (bool): ``Ddir1``; False is SolidWorks'
              default inward draft (pitfall #53: a 3 deg draft on a 40 x 20 x
              10 mm block came out 7689 mm³ with it False, and
              ``GetDraftOutward`` read False). The API help says the reverse
              (True for inward); the measurement is what counts here.
            - ``regions`` (str | None): ``"all"`` extrudes every region of
              the sketch (``sketch_regions.select_all``), which SolidWorks
              unions.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Extrusion"``.  On failure,
        ``status`` is ``ERROR`` and ``error`` contains a descriptive message.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when the COM
            call returns ``None`` for the created feature object.

    Example::

        from solidworks_mcp.adapters.base import ExtrusionParameters
        from solidworks_mcp.adapters import pywin32_feature_ops

        params = ExtrusionParameters(depth=25.0, draft_angle=2.0)
        result = pywin32_feature_ops.create_extrusion(adapter, params)
        print(result.data.name)  # e.g. "Boss-Extrude1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    def _extrusion_operation() -> SolidWorksFeature:
        """Inner COM closure that builds and returns the extrusion feature.

        Normalises ``params`` into a ``SimpleNamespace`` so every attribute
        access is guaranteed safe regardless of the dataclass version.  Picks
        the thin-wall or solid branch, then tries the modern API first before
        falling back to the legacy one.

        Returns:
            SolidWorksFeature: Populated feature descriptor on success.

        Raises:
            Exception: If both API variants return ``None``.
        """
        normalized = SimpleNamespace(
            depth=float(getattr(params, "depth", 0.0)),
            draft_angle=float(getattr(params, "draft_angle", 0.0)),
            reverse_direction=bool(getattr(params, "reverse_direction", False)),
            thin_feature=bool(getattr(params, "thin_feature", False)),
            thin_thickness=getattr(params, "thin_thickness", None),
            merge_result=bool(getattr(params, "merge_result", True)),
            both_directions=bool(getattr(params, "both_directions", False)),
            auto_fillet_corners=bool(getattr(params, "auto_fillet_corners", False)),
            fillet_corners_radius=float(getattr(params, "fillet_corners_radius", 0.0)),
            thin_side=str(getattr(params, "thin_side", "one_side") or "one_side"),
            start_offset=float(getattr(params, "start_offset", 0.0) or 0.0),
            draft_outward=bool(getattr(params, "draft_outward", False)),
        )
        if normalized.thin_side not in _THIN_SIDES:
            raise ValueError(
                f"Unsupported thin_side {normalized.thin_side!r}; use one of: "
                + ", ".join(_THIN_SIDES)
            )
        # A named sketch is found and selected first; without a name the
        # sketch exit_sketch just closed is still selected, as before. Its
        # regions need its name, so with regions the last one is resolved.
        requested = getattr(params, "sketch_name", None) or None
        regions = getattr(params, "regions", None) == "all"
        sketch_used = (
            _resolve_profile_sketch(adapter, requested, purpose="extrude")
            if requested or regions
            else None
        )
        picked = (
            sketch_regions.select_all(adapter, str(sketch_used)) if regions else None
        )
        feature_manager = adapter.currentModel.FeatureManager
        t0, start_m, flip_start = _start_condition(adapter, normalized.start_offset)
        draft_dir = normalized.draft_outward  # Ddir1: True drafts outward
        end_name, t1 = _extrusion_end_condition(
            adapter,
            str(getattr(params, "end_condition", "Blind") or "Blind"),
            normalized.both_directions,
        )

        try:
            if normalized.thin_feature and normalized.thin_thickness:
                try:
                    feature = feature_manager.FeatureExtrusionThin2(
                        True,
                        False,
                        normalized.reverse_direction,
                        t1,
                        adapter.constants["swEndCondBlind"],
                        normalized.depth / 1000.0,
                        0.0,
                        bool(normalized.draft_angle),  # Dchk1: a draft only when on
                        False,  # Dchk2
                        draft_dir,  # Ddir1
                        False,  # Ddir2
                        math.radians(normalized.draft_angle),
                        0.0,
                        False,
                        False,
                        False,
                        False,
                        normalized.merge_result,
                        normalized.thin_thickness / 1000.0,
                        normalized.thin_thickness / 1000.0,
                        0.0,  # EndThk
                        # RevThinDir: swThinWallType_e
                        _THIN_SIDES[normalized.thin_side],
                        0,  # CapEnds
                        normalized.auto_fillet_corners,
                        normalized.fillet_corners_radius / 1000.0,
                        False,
                        True,
                        t0,
                        start_m,  # StartOffset
                        flip_start,  # FlipStartOffset
                    )
                except Exception:
                    feature = feature_manager.FeatureExtruThin2(
                        normalized.depth / 1000.0,
                        0.0,
                        False,
                        math.radians(normalized.draft_angle),
                        0.0,
                        False,
                        False,
                        normalized.merge_result,
                        False,
                        True,
                        normalized.thin_thickness / 1000.0,
                        normalized.thin_thickness / 1000.0,
                        False,
                        False,
                        False,
                        adapter.constants["swEndCondBlind"],
                        adapter.constants["swEndCondBlind"],
                    )
            else:
                try:
                    feature = feature_manager.FeatureExtrusion3(
                        True,
                        False,
                        normalized.reverse_direction,
                        t1,
                        adapter.constants["swEndCondBlind"],
                        normalized.depth / 1000.0,
                        0.0,
                        bool(normalized.draft_angle),  # Dchk1: a draft only when on
                        False,  # Dchk2
                        draft_dir,  # Ddir1
                        False,  # Ddir2
                        math.radians(normalized.draft_angle),
                        0.0,
                        False,
                        False,
                        False,
                        False,
                        normalized.merge_result,
                        False,
                        True,
                        t0,
                        start_m,  # StartOffset
                        flip_start,  # FlipStartOffset
                    )
                except Exception:
                    feature = feature_manager.FeatureExtrusion2(
                        True,
                        False,
                        normalized.reverse_direction,
                        t1,
                        adapter.constants["swEndCondBlind"],
                        normalized.depth / 1000.0,
                        0.0,
                        bool(normalized.draft_angle),  # Dchk1: a draft only when on
                        False,  # Dchk2
                        draft_dir,  # Ddir1
                        False,  # Ddir2
                        math.radians(normalized.draft_angle),
                        0.0,
                        False,
                        False,
                        False,
                        False,
                        normalized.merge_result,
                        False,
                        True,
                        t0,
                        start_m,  # StartOffset
                        flip_start,  # FlipStartOffset
                    )

        finally:
            if regions:
                sketch_regions.end(adapter)

        if not feature:
            raise Exception("Failed to create extrusion feature")

        return SolidWorksFeature(
            name=feature.Name,
            type="Extrusion",
            id=adapter._get_feature_id(feature),
            parameters={
                "depth": normalized.depth,
                "draft_angle": normalized.draft_angle,
                "reverse_direction": normalized.reverse_direction,
                "thin_feature": normalized.thin_feature,
                "thin_thickness": normalized.thin_thickness,
                "thin_side": normalized.thin_side if normalized.thin_feature else None,
                "both_directions": normalized.both_directions,
                "end_condition": end_name,
                "sketch_name": sketch_used,
                "start_offset": normalized.start_offset,
                "draft_outward": normalized.draft_outward,
                "regions": "all" if regions else None,
                "regions_selected": picked,
            },
            properties={"created": datetime.now().isoformat()},
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("create_extrusion", _extrusion_operation),
    )


def _select_revolve_inputs(adapter: Any, params: RevolveParameters) -> str | None:
    """Select a revolve's sketch and axis when they are named.

    With neither named, nothing is selected: the sketch ``exit_sketch`` just
    closed and its centreline are used, as before. A named axis needs the
    sketch selected first (mark 0), then the axis appended with mark 4, the
    mark ``FeatureRevolve2`` reads the axis from.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        params: The revolve's parameters.

    Returns:
        str | None: The sketch's tree name, or ``None`` when none was named.

    Raises:
        Exception: The sketch or the axis isn't in the model.
    """
    sketch_name = getattr(params, "sketch_name", None)
    axis = getattr(params, "axis_entity", None)
    if not sketch_name and not axis:
        return None
    sketch = _resolve_profile_sketch(adapter, sketch_name, purpose="revolve")
    if axis:
        selected = adapter._attempt(
            lambda: adapter.currentModel.Extension.SelectByID2(
                axis, "AXIS", 0.0, 0.0, 0.0, True, 4, _null_callout(), 0
            ),
            default=False,
        )
        if not selected:
            raise Exception(
                f"Axis '{axis}' is not a reference axis in the model. Create one "
                "with create_axis, or draw the axis in the sketch with "
                "add_centerline and leave axis_entity out."
            )
    return sketch


def _create_revolve_impl(
    adapter: Any, params: RevolveParameters
) -> AdapterResult[SolidWorksFeature]:
    """Create a revolve feature from the active sketch profile around a centre axis.

    Uses ``FeatureRevolve2`` from the SolidWorks COM API.  The sketch must
    already contain a centre-line that SolidWorks will use as the rotation axis.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        params: Revolve parameter bag.  Relevant fields:
            - ``angle`` (float): Revolve angle in degrees.  Use 360 for a
              full revolution.
            - ``reverse_direction`` (bool): Flip the revolve direction.
            - ``both_directions`` (bool): Revolve symmetrically in both
              directions.
            - ``thin_feature`` (bool): Produce a thin-wall body.
            - ``thin_thickness`` (float | None): Wall thickness in mm.
            - ``merge_result`` (bool): Merge with existing bodies.
            - ``cut`` (bool): ``IsCut``: remove the revolved profile from the
              part (a groove, a conical seat) instead of adding it. The
              Dipper build made each conical groove from two drafted
              cut-extrudes for want of this. A cut is never thin.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Revolve"`` (or
        ``"Cut-Revolve"``).  On failure, ``status`` is ``ERROR``; a cut that
        SolidWorks built nothing from says "built no feature".

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when
            ``FeatureRevolve2`` returns ``None``.

    Example::

        from solidworks_mcp.adapters.base import RevolveParameters
        from solidworks_mcp.adapters import pywin32_feature_ops

        params = RevolveParameters(angle=360.0, merge_result=True)
        result = pywin32_feature_ops.create_revolve(adapter, params)
        print(result.data.name)  # e.g. "Revolve1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    def _revolve_operation() -> SolidWorksFeature:
        """Inner COM closure that builds and returns the revolve feature.

        Converts the degree angle to radians and invokes ``FeatureRevolve2``.

        Returns:
            SolidWorksFeature: Populated feature descriptor on success.

        Raises:
            Exception: If ``FeatureRevolve2`` returns ``None``.
        """
        sketch_used = _select_revolve_inputs(adapter, params)
        is_cut = bool(getattr(params, "cut", False))

        # Detect SW major version for FeatureRevolve2 API choice
        revolve_sw_major = 0
        if getattr(adapter, "swApp", None):
            rev = adapter._attempt(
                lambda: adapter._get_attr_or_call(adapter.swApp, "RevisionNumber"),
                default="0",
            )
            try:
                revolve_sw_major = int(str(rev).split(".")[0])
            except (ValueError, IndexError):
                revolve_sw_major = 0

        import math

        if revolve_sw_major == 33:
            # IFeatureManager.FeatureRevolve2 - exact 20-parameter signature
            # read from the live gen_py type library for SW 2025:
            #   SingleDir, IsSolid, IsThin, IsCut, ReverseDir,
            #   BothDirectionUpToSameEntity, Dir1Type, Dir2Type,
            #   Dir1Angle(rad), Dir2Angle(rad), OffsetReverse1, OffsetReverse2,
            #   OffsetDistance1, OffsetDistance2, ThinType,
            #   ThinThickness1(m), ThinThickness2(m), Merge,
            #   UseFeatScope, UseAutoSelect
            # This call passed 19 arguments and put Merge where ThinType
            # belongs, so SolidWorks rejected every revolve with
            # "Parameter not optional".
            feature_manager = adapter.currentModel.FeatureManager
            is_thin = bool(params.thin_feature and params.thin_thickness) and not is_cut
            feature = feature_manager.FeatureRevolve2(
                not params.both_directions,  # SingleDir
                True,  # IsSolid
                is_thin,  # IsThin
                is_cut,  # IsCut
                params.reverse_direction,  # ReverseDir
                False,  # BothDirectionUpToSameEntity
                0,  # Dir1Type (swEndCondBlind)
                0,  # Dir2Type
                params.angle * math.pi / 180.0,  # Dir1Angle (rad)
                (params.angle * math.pi / 180.0)
                if params.both_directions
                else 0.0,  # Dir2Angle
                False,  # OffsetReverse1
                False,  # OffsetReverse2
                0.0,  # OffsetDistance1
                0.0,  # OffsetDistance2
                0,  # ThinType
                (params.thin_thickness or 0.0) / 1000.0,  # ThinThickness1
                0.0,  # ThinThickness2
                params.merge_result,  # Merge
                False,  # UseFeatScope
                True,  # UseAutoSelect
            )
        else:
            feature_manager = adapter.currentModel.FeatureManager
            feature = feature_manager.FeatureRevolve2(
                not params.both_directions,
                True,
                params.thin_feature and not is_cut,  # IsThin
                is_cut,  # IsCut
                params.reverse_direction,
                False,
                adapter.constants["swEndCondBlind"],
                adapter.constants["swEndCondBlind"],
                math.radians(params.angle),
                math.radians(params.angle) if params.both_directions else 0.0,
                False,
                False,
                0.0,
                0.0,
                0,
                (params.thin_thickness or 0.0) / 1000.0,
                0.0,
                params.merge_result,
                False,
                True,
            )

        if not feature and is_cut and revolve_sw_major != 33:
            # Named as a cut that built nothing, which the classifier reads as
            # feature_not_built. (SW 2025 may return nothing for a revolve it
            # built, so there the tool's volume check has to tell.)
            sketch = sketch_used or getattr(adapter, "_last_sketch_name", None)
            raise Exception(
                f"SolidWorks built no feature from sketch '{sketch}': the "
                "cut-revolve removed no material. Check that the profile is "
                "closed, lies on one side of the axis, and overlaps the solid "
                "body."
            )
        # IModelDoc2.FeatureRevolve2 returns None (void) on SW 2025
        if not feature and revolve_sw_major != 33:
            raise Exception("Failed to create revolve feature")

        kind = "Cut-Revolve" if is_cut else "Revolve"
        return SolidWorksFeature(
            name=feature.Name if feature else f"{kind}-Auto",
            type=kind,
            id=adapter._get_feature_id(feature) if feature else "revolve_auto",
            parameters={
                "angle": params.angle,
                "reverse_direction": params.reverse_direction,
                "both_directions": params.both_directions,
                "thin_feature": params.thin_feature and not is_cut,
                "thin_thickness": params.thin_thickness,
                "sketch_name": sketch_used,
                "axis_entity": getattr(params, "axis_entity", None),
                "cut": is_cut,
            },
            properties={"created": datetime.now().isoformat()},
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("create_revolve", _revolve_operation),
    )


def _select_named_feature(
    adapter: Any,
    name: str,
    mark: int,
    append: bool,
) -> bool:
    """Select a named feature under a specific selection mark via ``Select2``.

    Sweep and loft rely on selection marks to tell SolidWorks which selection
    is the profile (1), guide curve (2), or sweep path (4).  We resolve the
    feature with ``IModelDoc2::FeatureByName`` and select it with
    ``IFeature::Select2(append, mark)`` — the same proven path the rest of the
    adapter uses for plane/sketch selection.  ``IModelDocExtension::SelectByID2``
    is avoided deliberately: late-bound ``SelectByID2`` raises
    ``Type mismatch`` on some SolidWorks builds, whereas ``FeatureByName`` +
    ``Select2`` is reliable, works for sketches *and* reference curves such as
    a helix, and needs no entity-type string.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        name: Feature name (e.g. ``"Sketch1"`` or ``"Helix/Spiral1"``).  Any
            ``@document`` qualifier is stripped before lookup.
        mark: Selection mark — 1=profile, 2=guide curve, 4=sweep path.
        append: ``True`` to add to the current selection set, ``False`` to
            replace it.

    Returns:
        bool: ``True`` when the feature was found and selected.
    """
    bare = name.split("@", 1)[0]
    feature = adapter._attempt(
        lambda: adapter.currentModel.FeatureByName(bare), default=None
    )
    if not feature:
        return False
    return bool(adapter._attempt(lambda: feature.Select2(append, mark), default=False))


def _flag_feature_methods(obj: Any, interface: str) -> None:
    """Best-effort method flagging for a COM object via ``sw_type_info``.

    Flagging tells pywin32 late binding to resolve names like ``GetTypeName2``
    / ``GetNextFeature`` / ``FirstFeature`` as methods.  No-ops on plain test
    doubles (and any environment without the gen_py wrapper).

    Args:
        obj: The COM object (or test double) to flag.
        interface: SolidWorks interface name (e.g. ``"IFeature"``).
    """
    sw_type_info.flag_methods(obj, interface)


def _flag_feature_members(obj: Any, *names: str) -> None:
    """Flag only the named members on ``obj``.

    Cheaper than :func:`_flag_feature_methods` inside a loop: flagging a
    whole interface (``IFeature`` is ~100 names, ~27 ms) costs a fixed price
    per object, and ``sw_type_info``'s flag cache is keyed by ``id(obj)``, so
    a walk over fresh dispatches — one per feature — never hits it. Flagging
    just the handful of members about to be read avoids that cost.

    Args:
        obj: The COM object (or test double) to flag.
        *names: Member names about to be read.
    """
    sw_type_info.flag_members(obj, *names)


#: Members read while walking the feature tree in ``_profile_feature_names``.
_TREE_WALK_MEMBERS = ("GetTypeName2", "GetNextFeature", "Name")


def _read_member(obj: Any, name: str) -> Any:
    """Read a COM member that pywin32 may expose as a property *or* a method.

    Late-bound pywin32 dispatches are inconsistent: an unflagged zero-arg
    accessor may come back as a bound method (needing a call) *or* as the
    already-resolved value — and when that value is itself a COM object it is
    also callable, so a naive "call if callable" check wrongly invokes its
    default dispatch (``Member not found``).  This helper calls the member and
    falls back to the raw member if the call raises, so it yields the value in
    every case (flagged method, unflagged method, property-returning-object,
    or plain test double).

    Args:
        obj: The COM object (or test double) to read from.
        name: Member name.

    Returns:
        Any: The member's value, or ``None`` when the attribute is absent.
    """
    member = getattr(obj, name, None)
    if not callable(member):
        return member
    try:
        return member()
    except Exception:
        return member


def _profile_feature_names(adapter: Any) -> list[str]:
    """Return sketch (``ProfileFeature``) names in feature-tree order.

    Walks ``FirstFeature`` -> ``GetNextFeature`` reading ``GetTypeName2`` and
    collecting features whose type is ``"ProfileFeature"`` (a 2D/3D sketch).
    Mirrors the tree walk used by :func:`_create_cut_extrude_impl`, but flags
    each feature for ``IFeature`` and reads members through
    :func:`_read_member` so it is robust to pywin32's method-vs-property
    late-binding ambiguity.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.

    Returns:
        list[str]: Bare sketch names, earliest first.  Empty when the walk
        finds no sketches or the tree is inaccessible.
    """
    names: list[str] = []
    try:
        _flag_feature_methods(adapter.currentModel, "IModelDoc2")
        feat = _read_member(adapter.currentModel, "FirstFeature")
        # Bound the walk so a misbehaving GetNextFeature can't spin forever.
        for _ in range(5000):
            if not feat:
                break
            _flag_feature_members(feat, *_TREE_WALK_MEMBERS)
            try:
                if _read_member(feat, "GetTypeName2") == "ProfileFeature":
                    names.append(str(_read_member(feat, "Name")))
            except Exception:
                pass
            try:
                feat = _read_member(feat, "GetNextFeature")
            except Exception:
                break
    except Exception:
        pass
    return names


def _create_sweep_impl(
    adapter: Any, params: SweepParameters
) -> AdapterResult[SolidWorksFeature]:
    """Create a swept boss/protrusion from a profile sketch along a path sketch.

    Uses ``IFeatureManager::InsertProtrusionSwept4``.  Two sketches are
    required in the active part: a closed **profile** sketch and an open
    **path** sketch named by ``params.path``.  The path is selected under
    mark 4 and the profile under mark 1, per the SolidWorks selection-mark
    contract for sweeps.

    Because :class:`SweepParameters` only names the path, the profile is
    inferred as the first ``ProfileFeature`` sketch in the feature tree whose
    name is **not** the path.  In the common "draw profile, draw path, sweep"
    workflow this is unambiguous (exactly two sketches exist).

    With ``circular_profile_diameter`` there is no profile sketch: only the
    path is selected (mark 4) and ``CircularProfile`` sweeps a circle of
    that diameter along it, as the API help's circular-profile cut-sweep
    example does with ``InsertCutSwept5``. The path may be a curve feature
    (a helix) as well as a sketch.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        params: Sweep parameter bag.  Relevant fields:
            - ``path`` (str): Name of the path sketch (e.g. ``"Sketch2"``).
            - ``twist_along_path`` (bool): Apply a constant twist along the
              path.
            - ``twist_angle`` (float): Twist angle in **degrees** (used only
              when ``twist_along_path`` is true).
            - ``merge_result`` (bool): Merge with existing bodies.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Sweep"``.  On failure,
        ``status`` is ``ERROR`` with a descriptive message.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when the
            profile/path cannot be selected or the COM call returns ``None``.

    Example::

        from solidworks_mcp.adapters.base import SweepParameters

        params = SweepParameters(path="Sketch2", merge_result=True)
        result = await adapter.create_sweep(params)
        print(result.data.name)  # e.g. "Sweep1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    if not getattr(params, "path", None):
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="Sweep requires a 'path' sketch name",
        )
    circle = getattr(params, "circular_profile_diameter", None)
    if circle is not None and not float(circle) > 0:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                "Invalid request: circular_profile_diameter must be positive, "
                f"not {circle}"
            ),
        )

    def _sweep_operation() -> SolidWorksFeature:
        """Inner COM closure that selects profile + path and runs the sweep.

        Returns:
            SolidWorksFeature: Populated feature descriptor on success.

        Raises:
            Exception: When selections fail or ``InsertProtrusionSwept4``
                returns ``None``.
        """
        import math

        feature_manager = adapter.currentModel.FeatureManager

        profile_name: str | None = None
        path_name = str(params.path)
        if circle is not None:
            adapter._attempt(
                lambda: adapter.currentModel.ClearSelection2(True), default=None
            )
            if not _select_named_feature(adapter, path_name, 4, False):
                raise Exception(f"Failed to select sweep path: {path_name}")
        else:
            path_name, profile_name = _select_profile_and_path(adapter, params.path)

        twist = bool(getattr(params, "twist_along_path", False))
        twist_angle_deg = float(getattr(params, "twist_angle", 0.0))
        # swTwistControlType_e: 0 = follow path, 8 = constant twist along path.
        twist_ctrl = 8 if twist else 0
        twist_angle_rad = math.radians(twist_angle_deg) if twist else 0.0

        feature = feature_manager.InsertProtrusionSwept4(
            False,  # Propagate to next tangent edge
            False,  # Alignment (go through end faces)
            twist_ctrl,  # TwistCtrlOption (swTwistControlType_e)
            False,  # KeepTangency
            False,  # BAdvancedSmoothing
            0,  # StartMatchingType (swTangencyType_e)
            0,  # EndMatchingType
            False,  # IsThinBody
            0.0,  # Thickness1
            0.0,  # Thickness2
            0,  # ThinType (swThinWallType_e)
            0,  # PathAlign
            bool(getattr(params, "merge_result", True)),  # Merge
            True,  # UseFeatScope
            True,  # UseAutoSelect
            twist_angle_rad,  # TwistAngle (radians)
            True,  # BMergeSmoothFaces
            circle is not None,  # CircularProfile
            float(circle or 0.0) / 1000.0,  # CircularProfileDiameter (m)
            0,  # Direction (swSweepDirection1)
        )

        if not feature:
            raise Exception(
                "Failed to create sweep feature"
                + (
                    f" (a Ø{float(circle):g} mm circle along {path_name}: is the "
                    "circle wider than the path's tightest bend allows?)"
                    if circle is not None
                    else ""
                )
            )

        parameters: dict[str, Any] = {
            "profile": profile_name,
            "path": path_name,
            "twist_along_path": twist,
            "twist_angle": twist_angle_deg,
            "merge_result": bool(getattr(params, "merge_result", True)),
        }
        if circle is not None:
            parameters["circular_profile_diameter"] = float(circle)
        return SolidWorksFeature(
            name=feature.Name,
            type="Sweep",
            id=adapter._get_feature_id(feature),
            parameters=parameters,
            properties={"created": datetime.now().isoformat()},
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("create_sweep", _sweep_operation),
    )


def _select_profile_and_path(adapter: Any, path: str) -> tuple[str, str]:
    """Select a sweep's profile sketch (mark 1) and its path (mark 4).

    The path name is resolved against the tree's sketches so the comparison
    is on bare names. The profile is the most recently created sketch that
    isn't the path: that handles both a sketch path (the profile is drawn
    first, so it is the only other sketch) and a helix or curve path (the
    helix's base-circle sketch precedes the profile in the tree, so the
    first other sketch would wrongly be the base circle).

    Returns:
        tuple[str, str]: The path's and the profile's names.

    Raises:
        Exception: No profile sketch, or a selection failed.
    """
    sketch_names = _profile_feature_names(adapter)
    path_name = path
    for name in sketch_names:
        if name == path or name.lower() == path.lower():
            path_name = name
            break

    profile_name = None
    last = getattr(adapter, "_last_sketch_name", None)
    if last and last != path_name and last in sketch_names:
        profile_name = last
    if profile_name is None:
        profile_name = next(
            (name for name in reversed(sketch_names) if name != path_name), None
        )
    if profile_name is None:
        raise Exception(
            "Sweep needs a profile sketch distinct from the path "
            f"'{path}'. Sketches found: {sketch_names or 'none'}"
        )

    adapter._attempt(lambda: adapter.currentModel.ClearSelection2(True), default=None)

    if not _select_named_feature(adapter, profile_name, 1, False):
        raise Exception(f"Failed to select sweep profile sketch: {profile_name}")
    if not _select_named_feature(adapter, path_name, 4, True):
        raise Exception(f"Failed to select sweep path: {path_name}")
    return path_name, profile_name


def _create_loft_impl(
    adapter: Any, params: LoftParameters
) -> AdapterResult[SolidWorksFeature]:
    """Create a lofted boss/protrusion between two or more profile sketches.

    Uses ``IFeatureManager::InsertProtrusionBlend2``.  Each profile named in
    ``params.profiles`` is selected under mark 1 (in order — the selection
    order determines the loft direction), and any ``params.guide_curves`` are
    selected under mark 2.  Because a solid is produced, every profile must be
    a closed contour.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        params: Loft parameter bag.  Relevant fields:
            - ``profiles`` (list[str]): Ordered profile sketch names; at least
              two are required.
            - ``guide_curves`` (list[str] | None): Optional guide curve names.
            - ``start_tangent`` / ``end_tangent`` (str | None): ``"normal"``
              tangency at the start/end profile, anything else / ``None`` ->
              no tangency.
            - ``merge_result`` (bool): Merge with existing bodies.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Loft"``.  On failure,
        ``status`` is ``ERROR`` with a descriptive message.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when a profile
            cannot be selected or the COM call returns ``None``.

    Example::

        from solidworks_mcp.adapters.base import LoftParameters

        params = LoftParameters(profiles=["Sketch1", "Sketch2"])
        result = await adapter.create_loft(params)
        print(result.data.name)  # e.g. "Loft1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    profiles = list(getattr(params, "profiles", None) or [])
    if len(profiles) < 2:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="Loft requires at least 2 profile sketches",
        )

    def _loft_operation() -> SolidWorksFeature:
        """Inner COM closure that selects profiles/guides and runs the loft.

        Returns:
            SolidWorksFeature: Populated feature descriptor on success.

        Raises:
            Exception: When a profile selection fails or
                ``InsertProtrusionBlend2`` returns ``None``.
        """
        guide_curves = list(getattr(params, "guide_curves", None) or [])

        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )

        # Profiles under mark 1, in order. First replaces the selection set,
        # the rest append so SW sees them as an ordered profile group.
        for index, profile in enumerate(profiles):
            if not _select_named_feature(adapter, profile, 1, append=index > 0):
                raise Exception(f"Failed to select loft profile sketch: {profile}")

        # Optional guide curves under mark 2 (a sketch or a reference curve).
        for guide in guide_curves:
            if not _select_named_feature(adapter, guide, 2, append=True):
                raise Exception(f"Failed to select loft guide curve: {guide}")

        # swTangencyType_e: 0 = none, 1 = tangent to profile normal.
        def _tangency(value: str | None) -> int:
            return 1 if str(value or "").strip().lower() == "normal" else 0

        start_match = _tangency(getattr(params, "start_tangent", None))
        end_match = _tangency(getattr(params, "end_tangent", None))

        feature_manager = adapter.currentModel.FeatureManager
        feature = feature_manager.InsertProtrusionBlend2(
            False,  # Closed loft
            True,  # KeepTangency
            False,  # ForceNonRational
            1.0,  # TessToleranceFactor
            start_match,  # StartMatchingType (swTangencyType_e)
            end_match,  # EndMatchingType
            1.0,  # StartTangentLength
            1.0,  # EndTangentLength
            True,  # StartTangentDir
            True,  # EndTangentDir
            False,  # IsThinBody
            0.0,  # Thickness1
            0.0,  # Thickness2
            0,  # ThinType
            bool(getattr(params, "merge_result", True)),  # Merge
            True,  # UseFeatScope
            True,  # UseAutoSelect
            2,  # GuideCurveInfluence (swGuideCurveInfluenceNextEdge)
        )

        if not feature:
            raise Exception("Failed to create loft feature")

        return SolidWorksFeature(
            name=feature.Name,
            type="Loft",
            id=adapter._get_feature_id(feature),
            parameters={
                "profiles": profiles,
                "guide_curves": guide_curves or None,
                "start_tangent": getattr(params, "start_tangent", None),
                "end_tangent": getattr(params, "end_tangent", None),
                "merge_result": bool(getattr(params, "merge_result", True)),
            },
            properties={"created": datetime.now().isoformat()},
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("create_loft", _loft_operation),
    )


def _resolve_profile_sketch(
    adapter: Any, sketch_name: str | None, *, purpose: str
) -> str:
    """Find the sketch a feature is built from, and select it.

    Sketch resolution never guesses: ``sketch_name`` is matched against the
    live feature tree without regard to case; without it, the sketch the
    session closed last is used only if that name is really in the tree.
    Anything else raises, listing the sketches that exist. The sketch is then
    selected with ``SelectByID2`` so the feature call never relies on
    SolidWorks' implicit active-sketch state. Runs inside the caller's
    ``_handle_com_operation`` closure.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        sketch_name: The sketch to use, or ``None`` for the last closed.
        purpose: How the error messages name the use, e.g. ``"cut from"``.

    Returns:
        str: The sketch's name as the tree spells it.

    Raises:
        Exception: The sketch isn't in the tree, or can't be selected.
    """
    # --- Sketch resolution: explicit > tracked-and-verified > clear
    # error. Never a silent guess — see the docstring above. Resolving
    # this up front (before any FeatureCut attempt) also lets every
    # failure below name the sketch it was actually targeting.
    tree_names = _profile_feature_names(adapter)

    def _match_tree_name(name: str) -> str | None:
        for real in tree_names:
            if real.lower() == name.lower():
                return real
        return None

    available = ", ".join(tree_names) if tree_names else "(none found)"
    if sketch_name:
        target_sketch = _match_tree_name(sketch_name)
        if target_sketch is None:
            raise Exception(
                f"Sketch '{sketch_name}' not found in the "
                f"feature tree. Sketches available to {purpose}: {available}"
            )
    else:
        last_tracked = getattr(adapter, "_last_sketch_name", None)
        target_sketch = _match_tree_name(last_tracked) if last_tracked else None
        if target_sketch is None:
            hint = (
                f" (the last create_sketch call returned '{last_tracked}', "
                "which does not match any real sketch in the model — "
                "SolidWorks likely didn't hand back a usable sketch "
                "object synchronously)"
                if last_tracked
                else " (no create_sketch/exit_sketch call has run this session)"
            )
            raise Exception(
                "No sketch_name given, and no reliably-tracked sketch to "
                f"{purpose}{hint}. Pass sketch_name explicitly. Sketches "
                f"available to {purpose}: {available}"
            )

    # Explicit selection before any FeatureCut attempt. SolidWorks' own
    # "implicit" active-sketch state (whatever was last open) is never
    # relied upon — that is exactly the race that made this feature
    # intermittently cut nothing while reporting no error at all.
    adapter._attempt(lambda: adapter.currentModel.ClearSelection2(True), default=None)
    # Callout must be an explicit VT_DISPATCH null, not plain None — a
    # bare None marshals as VT_NULL and SolidWorks rejects the whole call
    # with DISP_E_TYPEMISMATCH (runbook item 11). Using
    # _attempt_with_error (not _attempt) here means that error surfaces
    # in the failure message below instead of being swallowed into a
    # generic "selection failed" guess.
    select_result, select_error = adapter._attempt_with_error(
        lambda: adapter.currentModel.Extension.SelectByID2(
            target_sketch,
            "SKETCH",
            0.0,
            0.0,
            0.0,
            False,
            0,
            _null_callout(),
            0,
        )
    )
    sketch_selected = bool(select_result)
    if not sketch_selected:
        reason = (
            f" COM error: {select_error}"
            if select_error is not None
            else " SelectByID2 returned False with no COM error — the "
            "sketch may already be consumed by another feature, be "
            "suppressed, or not be a valid selectable profile."
        )
        raise Exception(
            f"Failed to select sketch '{target_sketch}' via SelectByID2." + reason
        )
    adapter._last_sketch_name = target_sketch
    return target_sketch


def _requested_cut_direction(params: Any) -> bool | None:
    """The ``reverse_direction`` a cut was given, or ``None`` when left unset.

    ``ExtrusionParameters`` defaults the field to False, so whether the caller
    set it comes from pydantic's ``model_fields_set``. Any other object counts
    as setting it when it has the attribute.

    Args:
        params: The cut's parameters.

    Returns:
        bool | None: The direction asked for, or ``None`` to let the cut choose.
    """
    fields_set = getattr(params, "model_fields_set", None)
    if isinstance(fields_set, set) and "reverse_direction" not in fields_set:
        return None
    value = getattr(params, "reverse_direction", None)
    return None if value is None else bool(value)


def _cut_end_condition(params: Any) -> tuple[bool, bool]:
    """Whether a cut goes through all one way, and whether it goes both ways.

    Args:
        params: The cut's parameters (``end_condition``, ``both_directions``).

    Returns:
        tuple[bool, bool]: ``(through_one, through_both)``; both False for a
        blind cut.
    """
    end_condition = str(getattr(params, "end_condition", None) or "Blind")
    key = end_condition.strip().lower()
    through_one = key in {"throughall", "through all", "through_all"}
    through_both = key in {
        "throughallboth",
        "through all both",
        "through_all_both",
    } or (through_one and bool(getattr(params, "both_directions", False)))
    return through_one, through_both


def _cut_mid_plane(params: Any) -> bool:
    """Whether a cut is blind mid-plane: ``depth`` in total, half each side.

    Before this, ``"MidPlane"`` fell through to a one-way blind cut, and the
    only cut both ways was Through All both ways (``ThroughAllBoth``).

    Args:
        params: The cut's parameters (``end_condition``).

    Returns:
        bool: True for ``"MidPlane"`` (any case, with or without ``_``/space).
    """
    end_condition = str(getattr(params, "end_condition", None) or "")
    return "".join(c for c in end_condition.lower() if c not in " _-") == "midplane"


#: ``reverse_direction`` (``FeatureCut4``'s ``Dir``) that cuts along the sketch
#: normal, the side ``create_extrusion`` grows into.
_ALONG_NORMAL = True


def _cut_dir(reverse: bool) -> bool:
    """``FeatureCut4``'s ``Dir`` argument for a cut's ``reverse_direction``.

    The flag goes through as it is, so recorded sessions and exported scripts
    cut as they always did. ``Dir=False`` is SolidWorks' own default for a
    cut, and it goes against the sketch normal (from a face, into the part);
    ``Dir=True`` goes along it. ``FeatureExtrusion3`` is the other way round:
    ``Dir=False`` grows a boss along the normal. So the same
    ``reverse_direction`` sends a boss and a cut to opposite sides, and a cut
    left without one starts along the normal (:data:`_ALONG_NORMAL`), where a
    boss from the same plane went.

    Args:
        reverse: The ``reverse_direction`` to cut with.

    Returns:
        bool: The ``Dir`` to pass.
    """
    return reverse


def _create_cut_extrude_impl(
    adapter: Any,
    params: ExtrusionParameters,
    *,
    reverse: bool | None = None,
    sketch_name: str | None = None,
    name: str | None = None,
) -> AdapterResult[SolidWorksFeature]:
    """Create a cut-extrude feature from an explicit or unambiguously-tracked sketch.

    Sketch resolution never guesses:

    1. ``params.sketch_name``, if given, is matched (case-insensitively)
       against the live feature tree via :func:`_profile_feature_names`. No
       match -> immediate error listing the sketches that do exist. No COM
       cut is attempted.
    2. Otherwise, ``adapter._last_sketch_name`` (set by the most recent
       ``create_sketch``/``exit_sketch`` call in this session) is used only
       if it also matches a real name in the current tree — this catches the
       case where ``create_sketch`` had to fall back to a synthetic
       ``Sketch_N`` guess (SolidWorks didn't hand back a usable sketch object
       synchronously) and that guess doesn't correspond to anything real.
    3. Otherwise: immediate error asking the caller to pass ``sketch_name``
       explicitly, listing available sketches. There is no third guess (no
       "most recent ``ProfileFeature`` in the tree", no blind ``Sketch<N>``
       enumeration) — a wrong silent guess would cut the wrong profile.

    Once resolved, the sketch is explicitly selected via ``SelectByID2``
    *before* any ``FeatureCut`` call — SolidWorks' own "implicit" active-sketch
    state (whatever was last open before this call) is never relied upon,
    since that is exactly the racy behavior that made this feature
    intermittently cut nothing.

    Two COM API variants are attempted in order of preference:

    1. ``FeatureCut4`` — most modern (SolidWorks 2015+).
    2. ``FeatureCut3`` — SolidWorks 2010–2014, and any install lacking
       ``FeatureCut4``. Same 26-parameter order as ``FeatureCut4`` minus the
       trailing ``OptimizeGeometry`` argument (confirmed against SolidWorks
       API help and live macro examples — there is no separate "legacy"
       argument order; an earlier version of this fallback invented one and
       it always raised ``DISP_E_PARAMNOTOPTIONAL`` because it was missing
       the ``NormalCut`` argument and had ``D2`` missing entirely).

    All depth values are in millimetres and converted to metres internally.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        params: Extrusion parameter bag reused for cut parameters:
            - ``depth`` (float): Cut depth in mm.
            - ``draft_angle`` (float): Draft angle in degrees.
            - ``reverse_direction`` (bool): ``Dir`` as given (see
              :func:`_cut_dir`): True cuts along the sketch normal, False
              against it. Left unset (not in ``model_fields_set``), a
              one-direction cut starts along the normal. Either way, if
              that side builds nothing it is cut once the other way, and
              ``parameters.direction_flipped`` says so. Comparing the two
              sides when both cut is
              :func:`_create_cut_extrude_choosing_side`'s job.
            - ``end_condition`` (str): ``"Blind"`` (default),
              ``"ThroughAll"`` / ``"through_all"``, or ``"ThroughAllBoth"`` /
              ``"through_all_both"`` (through all in both directions, cut as a
              double-ended Through All feature), or ``"MidPlane"`` (blind,
              ``depth`` in total, half each side; no side to choose).
            - ``both_directions`` (bool): With ``"ThroughAll"``, cut through
              all in both directions (same as ``"ThroughAllBoth"``).
            - ``start_offset`` (float): Start the cut this many mm off the
              sketch plane (:func:`_start_condition`).
            - ``draft_outward`` (bool): ``Ddir1``, as for a boss.
            - ``feature_scope`` (bool): Limit cut to selected bodies.
            - ``auto_select`` (bool): Auto-select bodies in scope.
            - ``sketch_name`` (str | None): Sketch to cut from. See sketch
              resolution above.
            - ``regions`` (str | None): ``"all"`` cuts every region of the
              sketch (``sketch_regions.select_all``), which SolidWorks
              unions; reselected before each variant.
        reverse: Cut exactly this way, whatever ``params`` says, and never
            the other way.
        sketch_name: The sketch to cut from, in place of
            ``params.sketch_name``.
        name: Rename the new cut to this when SolidWorks named it otherwise,
            so a cut rebuilt after trying the other side keeps its first name.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Cut-Extrude"``; its
        ``parameters`` say which way it cut (``reverse_direction``),
        ``direction_flipped`` and ``direction_choice``.  On
        failure, ``status`` is ``ERROR`` and ``error`` explains exactly
        which stage failed: sketch-not-found (with the list of sketches that
        do exist), sketch-selection-failed (the resolved name plus why
        ``SelectByID2`` was rejected), or every ``FeatureCut`` COM variant's
        own error text — and, when every COM call returned falsy without
        raising at all, an explicit note that the profile likely isn't a
        valid closed loop intersecting solid geometry, rather than a bare
        "failed" with no diagnostic content.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` for every
            failure stage described above.

    Example::

        from solidworks_mcp.adapters.base import ExtrusionParameters
        from solidworks_mcp.adapters import pywin32_feature_ops

        params = ExtrusionParameters(depth=10.0, end_condition="ThroughAll")
        result = pywin32_feature_ops.create_cut_extrude(adapter, params)
        print(result.data.name)  # e.g. "Cut-Extrude1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    def _cut_operation() -> SolidWorksFeature:
        """Inner COM closure that locates the active sketch and performs the cut.

        Normalises ``params``, selects the sketch profile, then tries each
        end-condition form against ``FeatureCut4`` and then ``FeatureCut3``.

        Returns:
            SolidWorksFeature: Populated feature descriptor on success.

        Raises:
            Exception: When all COM cut variants return ``None``.
        """
        # None: the caller left the direction to the cut.
        requested = reverse if reverse is not None else _requested_cut_direction(params)
        normalized = SimpleNamespace(
            depth=float(getattr(params, "depth", 0.0)),
            draft_angle=float(getattr(params, "draft_angle", 0.0)),
            feature_scope=bool(getattr(params, "feature_scope", False)),
            auto_select=bool(getattr(params, "auto_select", True)),
            sketch_name=sketch_name or getattr(params, "sketch_name", None) or None,
            start_offset=float(getattr(params, "start_offset", 0.0) or 0.0),
            draft_outward=bool(getattr(params, "draft_outward", False)),
        )
        feature_manager = adapter.currentModel.FeatureManager

        target_sketch = _resolve_profile_sketch(
            adapter, normalized.sketch_name, purpose="cut from"
        )
        regions = getattr(params, "regions", None) == "all"
        picked = sketch_regions.select_all(adapter, target_sketch) if regions else None

        blind = adapter.constants["swEndCondBlind"]
        through_all = adapter.constants["swEndCondThroughAll"]
        depth_m = normalized.depth / 1000.0
        through_one, through_both = _cut_end_condition(params)
        mid_plane = _cut_mid_plane(params)

        t0, start_m, flip_start = _start_condition(adapter, normalized.start_offset)
        feature = None
        fallback_errors: list[str] = []

        # Detect the SW major version: it picks OptimizeGeometry below.
        sw_major = 0
        if getattr(adapter, "swApp", None):
            rev = adapter._attempt(
                lambda: adapter._get_attr_or_call(adapter.swApp, "RevisionNumber"),
                default="0",
            )
            try:
                sw_major = int(str(rev).split(".")[0])
            except (ValueError, IndexError):
                sw_major = 0

        # (label, Sd, T1, T2, reverse_direction) forms to try, in order. Sd is
        # True for a single-ended cut, False to also cut Direction 2 with T2.
        # ``wanted`` is the side asked for: the caller's, else along the normal.
        if through_both or requested is not None:
            wanted = bool(requested)
        else:
            wanted = _ALONG_NORMAL
        if through_both:
            # Through All in both directions is a double-ended cut with
            # Through All on each side. A single-ended cut with
            # T1=swEndCondThroughAllBoth (9) is accepted by the COM call but
            # SolidWorks 2026 returns no feature for it (seen live on a closed
            # Front Plane sketch), so that form is only a fallback. Both sides
            # are cut, so the direction changes nothing; Dir is passed as
            # given, as it was when this was measured.
            forms = [
                (
                    " [Sd=False, T1=T2=ThroughAll]",
                    False,
                    through_all,
                    through_all,
                    wanted,
                ),
                (
                    " [Sd=True, T1=ThroughAllBoth]",
                    True,
                    adapter.constants["swEndCondThroughAllBoth"],
                    blind,
                    wanted,
                ),
            ]
        elif mid_plane:
            # Blind both ways, ``depth`` in total: one single-ended call with
            # T1=swEndCondMidPlane, as a mid-plane boss is made. Both sides
            # are cut, so there is no side to choose and none to flip to.
            forms = [
                (
                    " [MidPlane]",
                    True,
                    adapter.constants.get("swEndCondMidPlane", 6),
                    blind,
                    wanted,
                )
            ]
        else:
            # One direction (Blind or Through All) is single-ended: Sd means
            # "single direction" (#193). The side asked for is cut first; left
            # unset, that is along the sketch normal, where create_extrusion
            # grows. Only when it finds no material is the other side tried,
            # which is what the SolidWorks UI does: from a face, or from the
            # plane of one, a side can point out of the part. A side forced
            # with ``reverse`` is never flipped. When both sides cut,
            # _create_cut_extrude_choosing_side measures which removes more.
            t1 = through_all if through_one else blind
            forms = [("", True, t1, blind, wanted)]
            if reverse is None:
                forms.append((" [direction flipped]", True, t1, blind, not wanted))

        def _cut_args(sd: bool, t1: int, t2: int, dir_: bool) -> list[Any]:
            """Build the 26 arguments ``FeatureCut3`` and ``FeatureCut4`` share.

            Signature: Sd, Flip, Dir, T1, T2, D1, D2, Dchk1, Dchk2, Ddir1, Ddir2,
            Dang1, Dang2, OffsetReverse1, OffsetReverse2, TranslateSurface1,
            TranslateSurface2, NormalCut, UseFeatScope, UseAutoSelect,
            AssemblyFeatureScope, AutoSelectComponents, PropagateFeatureToParts,
            T0, StartOffset, FlipStartOffset. ``FeatureCut4`` appends
            OptimizeGeometry.

            Args:
                sd: ``True`` for a single-ended cut.
                t1: Direction 1 end condition.
                t2: Direction 2 end condition (used only when ``sd`` is False).
                dir_: Reverse Direction 1.

            Returns:
                list[Any]: Positional arguments in COM order.
            """
            return [
                sd,  # Sd
                False,  # Flip (True would cut outside the profile)
                dir_,  # Dir
                t1,  # T1
                t2,  # T2
                depth_m,  # D1
                0.0,  # D2
                bool(normalized.draft_angle),  # Dchk1: a draft only when on
                False,  # Dchk2
                normalized.draft_outward,  # Ddir1: True drafts outward (#53)
                False,  # Ddir2
                math.radians(normalized.draft_angle),  # Dang1
                0.0,  # Dang2
                False,
                False,
                False,
                False,  # OffsetRev1/2, TranslateSurf1/2
                False,  # NormalCut
                normalized.feature_scope,  # UseFeatScope
                normalized.auto_select,  # UseAutoSelect
                False,  # AssemblyFeatureScope
                False,  # AutoSelectComponents
                False,  # PropagateFeatureToParts
                t0,  # T0
                start_m,  # StartOffset
                flip_start,  # FlipStartOffset
            ]

        # 1. FeatureCut4 (SW 2015+): 27 params, the 27th being
        # OptimizeGeometry (verified True on SW 2025, False on SW 2026). PFeat
        # is an OUT param (PARAMFLAG_FOUT|FRETVAL), never passed by the caller.
        # 2. FeatureCut3 (SW 2010+, and any install lacking FeatureCut4).
        optimize_geometry = sw_major == 33
        first_call = True
        used_reverse = wanted
        # A side that may be flipped from is a trial: no error sound for it.
        trial = quiet.sounds_off(adapter) if len(forms) > 1 else nullcontext()
        try:
            with trial:
                for label, sd, t1, t2, form_reverse in forms:
                    used_reverse = form_reverse
                    args = _cut_args(sd, t1, t2, _cut_dir(form_reverse))
                    calls = (
                        (
                            "FeatureCut4",
                            lambda a=args: feature_manager.FeatureCut4(
                                *a, optimize_geometry
                            ),
                        ),
                        ("FeatureCut3", lambda a=args: feature_manager.FeatureCut3(*a)),
                    )
                    for api_name, call in calls:
                        if not first_call and regions:
                            sketch_regions.select_all(adapter, target_sketch)
                        elif not first_call:
                            # The sketch is already explicitly selected (above) — no
                            # guessing here. A failed FeatureCut can drop it, so
                            # reselect the same sketch before the next variant.
                            adapter._attempt(
                                lambda: adapter.currentModel.Extension.SelectByID2(
                                    target_sketch,
                                    "SKETCH",
                                    0.0,
                                    0.0,
                                    0.0,
                                    False,
                                    0,
                                    _null_callout(),
                                    0,
                                ),
                                default=False,
                            )
                        first_call = False
                        feature, cut_error = adapter._attempt_with_error(call)
                        if cut_error is not None:
                            fallback_errors.append(f"{api_name}{label}: {cut_error}")
                        if feature:
                            break
                    if feature:
                        break

        finally:
            if regions:
                sketch_regions.end(adapter)

        if not feature:
            if fallback_errors:
                raise Exception(
                    f"Failed to create cut extrude feature from sketch "
                    f"'{target_sketch}' (SolidWorks major version {sw_major}). "
                    + " | ".join(fallback_errors)
                )
            # Name what was tried so the caller doesn't retry the same thing.
            tried = "; ".join(
                label.strip(" []")
                if through_both or mid_plane
                else ("along" if form_reverse else "against") + " the sketch normal"
                for label, _sd, _t1, _t2, form_reverse in forms
            )
            raise Exception(
                f"SolidWorks built no feature from sketch '{target_sketch}' "
                f"(tried: {tried}; SolidWorks major version {sw_major}). The "
                "profile removed no material. Check that the "
                "sketch is a closed profile, that it overlaps the solid body "
                f"within the {normalized.depth:g} mm depth (or use "
                "end_condition 'ThroughAll'), and that no other feature has "
                "already used the sketch."
            )

        feature_name = feature.Name
        if name and feature_name != name:
            # SolidWorks numbers a cut rebuilt after the other side was tried
            # past the deleted trial; it keeps the name the first cut had.
            _, rename_error = adapter._attempt_with_error(
                lambda: setattr(feature, "Name", name)
            )
            if rename_error is None:
                feature_name = adapter._attempt(lambda: feature.Name, default=name)

        # A blind cut's floor area, to tell whether its depth went into the
        # material (cut_check; the tool compares it with the volume removed).
        # Its floor looks back at the sketch, so the side it cut says which.
        # Not for a mid-plane cut or one started off the plane: a closed
        # pocket's ceiling faces along the normal too, and would count twice.
        floor_mm2 = None
        sketch_feature = adapter._attempt(
            lambda: adapter.currentModel.FeatureByName(target_sketch)
        )
        if (
            not (through_one or through_both or mid_plane)
            and not normalized.draft_angle
            and not normalized.start_offset
            and sketch_feature is not None
        ):
            floor_mm2 = cut_check.measure_floor(
                adapter, feature, sketch_feature, used_reverse == _ALONG_NORMAL
            )
        # Which way it cut in the model, for the message ("cut toward -Y").
        toward = cut_check.cut_toward(
            cut_check.sketch_normal(adapter, sketch_feature)
            if sketch_feature is not None
            else None,
            used_reverse == _ALONG_NORMAL,
            both=through_both or mid_plane,
        )

        flipped = used_reverse != wanted
        if through_both:
            choice = "both_directions"
        elif mid_plane:
            choice = "mid_plane"
        elif requested is not None:
            choice = "flipped" if flipped else "requested"
        elif flipped:
            choice = "only_side_with_material"
        else:
            # Along the normal built; whether the other side removes more is
            # measured by _create_cut_extrude_choosing_side.
            choice = "not_compared"
        return SolidWorksFeature(
            name=feature_name,
            type="Cut-Extrude",
            id=adapter._get_feature_id(feature),
            parameters={
                "depth": normalized.depth,
                "draft_angle": normalized.draft_angle,
                # The reverse_direction that cuts the side it cut: True along
                # the sketch normal (where create_extrusion grows), False
                # against it.
                "reverse_direction": used_reverse,
                "sketch_name": target_sketch,
                # True when the side cut is not the side asked for: the
                # caller's, or along the sketch normal when none was (#193).
                "direction_flipped": flipped,
                # How the side was picked; see _create_cut_extrude_choosing_side.
                "direction_choice": choice,
                "floor_area_mm2": floor_mm2,
                # The side cut in model terms: "-Y" and its unit vector.
                "cut_toward": toward[0] if toward else None,
                "cut_direction": toward[1] if toward else None,
                "mid_plane": mid_plane,
                "start_offset": normalized.start_offset,
                "draft_outward": normalized.draft_outward,
                "regions": "all" if regions else None,
                "regions_selected": picked,
            },
            properties={"created": datetime.now().isoformat()},
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("create_cut_extrude", _cut_operation),
    )


def _name_from_tree(
    feature: SolidWorksFeature,
    before: AdapterResult[list[dict[str, Any]]],
    after: AdapterResult[list[dict[str, Any]]],
) -> None:
    """Give a feature reported by its generic name the name the tree shows.

    Args:
        feature: The new feature, named "Fillet" when SolidWorks gave no
            feature object back.
        before: ``list_features`` before it was made.
        after: ``list_features`` after.
    """
    if feature.name != feature.type or not (before.is_success and after.is_success):
        return
    old = {str(f.get("name")) for f in before.data or []}
    new = [
        str(f.get("name")) for f in after.data or [] if str(f.get("name")) not in old
    ]
    if len(new) == 1:
        feature.name = new[0]


async def _summary_keeping_selection(
    adapter: Any, before_feature: bool = False
) -> dict[str, Any] | None:
    """The part's geometry summary, read without a rebuild so the selection survives.

    Args:
        adapter: A connected adapter.
        before_feature: The read before the fillet or chamfer. Inside
            ``execute_workflow`` it may be the last feature's after summary,
            and read nothing (``summary_reuse``).

    Returns:
        dict[str, Any] | None: ``get_model_geometry_summary``'s data, or None
        when it can't be read.
    """
    summary = await read_summary(adapter, before_feature=before_feature)
    data = summary.data if summary.is_success else None
    return data if isinstance(data, dict) else None


def _summary_volume(summary: dict[str, Any] | None) -> float | None:
    """A summary's volume in mm³, or None when it holds none."""
    volume = summary.get("volume_mm3") if isinstance(summary, dict) else None
    return float(volume) if isinstance(volume, int | float) else None


async def _volume_keeping_selection(adapter: Any) -> float | None:
    """The part's volume in mm³ without a rebuild, so the selection survives.

    Returns:
        float | None: The volume, or None when it can't be read.
    """
    return _summary_volume(await _summary_keeping_selection(adapter))


def _edge_facts(
    adapter: Any, selected: dict[str, int] | None, returned: Any
) -> dict[str, Any]:
    """What a new fillet or chamfer took, for its properties (``edge_feature_check``).

    Args:
        adapter: A connected adapter with a ``currentModel``.
        selected: :func:`edge_feature_check.selection_counts`, read just
            before the feature call.
        returned: What the feature call returned.

    Returns:
        dict[str, Any]: ``edges_selected``, ``selection_other``,
        ``checked_feature``, ``edges_held`` and ``features_below_bar``; each
        None when it can't be read.
    """
    feature = edge_feature_check.newest_feature(adapter, returned)
    return {
        "edges_selected": selected["edges"] if selected else None,
        "selection_other": selected["other"] if selected else None,
        **edge_feature_check.feature_facts(adapter, feature),
    }


def _with_all_regions(params: Any, sketch_name: str) -> Any:
    """``params`` for the same feature built from every region of ``sketch_name``."""
    update = {"regions": "all", "sketch_name": sketch_name}
    if hasattr(params, "model_copy"):
        return params.model_copy(update=update)
    return SimpleNamespace(**{**vars(params), **update})


async def _union_or_explained(
    adapter: Any,
    result: AdapterResult[SolidWorksFeature],
    params: Any,
    build: Any,
) -> AdapterResult[SolidWorksFeature]:
    """Say why an extrude or a cut built nothing when its contours cross, or build their union.

    The Dipper's overlapping rings gave a bare "Failed to create extrusion
    feature". After a failure the sketch (``params.sketch_name``, else the
    one closed last) is read (``sketch_contours.union_check_in``). When its
    contours cross, the error names them, and the classifier gives it its
    ``error_type``. When every segment belongs to a closed contour and none
    lies inside another, the feature is built again from every region
    (``regions: "all"``), which is then exactly their union; the feature's
    ``parameters`` carry ``regions_note`` for the reply's ``warning``.

    Args:
        adapter: A connected adapter.
        result: The extrude's or cut's result.
        params: Its parameters.
        build: Builds the same feature again from parameters (awaitable).

    Returns:
        AdapterResult[SolidWorksFeature]: ``result``, its error extended when
        contours cross; or the feature built from every region.
    """
    from .com_utils import strip_op_prefix

    if result.is_success or not getattr(adapter, "currentModel", None):
        return result
    name = getattr(params, "sketch_name", None) or getattr(
        adapter, "_last_sketch_name", None
    )
    if not isinstance(name, str) or not name:
        return result
    read = adapter._handle_com_operation(
        "read_sketch_contours", lambda: sketch_contours.union_check_in(adapter, name)
    )
    found = read.data if read.is_success and isinstance(read.data, dict) else {}
    crossing = found.get("crossing") or []
    if not crossing:
        return result
    result.error = f"{result.error}. {sketch_contours.message(name, crossing)}"
    if getattr(params, "regions", None) == "all":
        return result
    refusal = found.get("refusal")
    if refusal:
        result.error += f" Building every region was not tried: {refusal}."
        return result
    retry = await build(_with_all_regions(params, name))
    if not retry.is_success:
        why = strip_op_prefix(retry.error, "create_extrusion")
        why = strip_op_prefix(why, "create_cut_extrude")
        result.error += f" Building every region as one failed too: {why}"
        return result
    if retry.data is not None:
        retry.data.parameters = {
            **(retry.data.parameters or {}),
            "regions_note": sketch_regions.note(name, crossing),
        }
    return retry


def _facts_by_name(adapter: Any, feature: SolidWorksFeature) -> None:
    """Read a new fillet's edge facts again by name when they were another feature's.

    ``GetLastFeatureAdded`` is not proven on SolidWorks 2026; the tree's new
    name is. Facts read from a feature of another name are dropped when the
    named one can't be read either, so no warning comes from the wrong one.

    Args:
        adapter: A connected adapter with a ``currentModel``.
        feature: The fillet, named from the tree.
    """
    properties = feature.properties
    checked = properties.get("checked_feature")
    if feature.name == feature.type or checked == feature.name:
        return
    result = adapter._handle_com_operation(
        "read_new_feature",
        lambda: edge_feature_check.feature_facts(
            adapter, adapter.currentModel.FeatureByName(feature.name)
        ),
    )
    facts = result.data if result.is_success and isinstance(result.data, dict) else {}
    if facts.get("checked_feature") != feature.name:
        facts = {
            "checked_feature": None,
            "edges_held": None,
            "features_below_bar": None,
        }
    properties.update(facts)


#: Two volumes a cut removed count as the same within this fraction.
_SAME_REMOVAL = 1e-6


def _removes_more(removed: float, other: float) -> bool:
    """Whether a cut that removed ``removed`` mm³ took more than ``other`` mm³.

    Args:
        removed: Volume one side's cut removed, in mm³.
        other: Volume the other side's cut removed, in mm³.

    Returns:
        bool: True when ``removed`` is larger beyond :data:`_SAME_REMOVAL`.
    """
    return removed - other > _SAME_REMOVAL * max(abs(removed), abs(other), 1.0)


async def _part_volume(adapter: Any) -> float | None:
    """The active part's volume in mm³, or ``None`` when it can't be read.

    Args:
        adapter: A connected adapter.

    Returns:
        float | None: The volume ``get_mass_properties`` reads.
    """
    result = await adapter.get_mass_properties()
    volume = getattr(result.data, "volume", None) if result.is_success else None
    return float(volume) if isinstance(volume, (int, float)) else None


def _with_choice(
    result: AdapterResult[SolidWorksFeature],
    choice: str,
    removed: dict[str, float] | None = None,
    note: str | None = None,
) -> AdapterResult[SolidWorksFeature]:
    """Record how a cut whose direction was left unset got its side.

    Args:
        result: The successful cut that stays in the part.
        choice: Its ``direction_choice``.
        removed: What each side removed in mm³ (``along_normal``,
            ``against_normal``), when both were measured.
        note: Why the sides were not compared, when they weren't.

    Returns:
        AdapterResult[SolidWorksFeature]: ``result``, its parameters updated.
        ``direction_flipped`` is True when it cut against the sketch normal.
    """
    feature = cast(SolidWorksFeature, result.data)
    parameters = dict(feature.parameters or {})
    # The side wanted was along the normal, whatever the trial forced.
    along = parameters.get("reverse_direction") == _ALONG_NORMAL
    parameters["direction_flipped"] = not along
    parameters["direction_choice"] = choice
    if removed is not None:
        parameters["volume_removed_mm3"] = removed
    if note is not None:
        parameters["direction_note"] = note
    feature.parameters = parameters
    return result


async def _create_cut_extrude_choosing_side(
    adapter: Any, params: ExtrusionParameters
) -> AdapterResult[SolidWorksFeature]:
    """Cut, and for a one-way cut left without a direction, pick the side.

    A ``reverse_direction`` the caller set is cut as it always was (that
    side, and the other only when it builds nothing), and a cut through all
    both ways or a mid-plane cut has no side to pick: they go straight to
    :func:`_create_cut_extrude_impl`. Otherwise the cut goes along the sketch
    normal first, the side ``create_extrusion`` grows into. If that builds
    nothing, only the other side has material and the impl has cut it
    (``only_side_with_material``). If it builds, the part's volume says what
    it removed; it is deleted, the other side is cut and measured, and the
    side that removed more stays (``more_material``), the first one rebuilt
    under its first name when it wins. Equal amounts keep the sketch normal
    side (``equal_material``).

    Keeping the first side that built anything took a sliver: a cut sketched
    on the offset plane a boss had just grown from went away from the boss,
    where a little material was, and removed 1.13 mm³ instead of 9.05 mm³.

    When the volume can't be read, or a trial cut can't be deleted, the first
    side that built stays as it is (``not_compared``, with a
    ``direction_note``).

    Before any trial, the bodies' boxes are read (:func:`_side_from_geometry`):
    when all the material lies on one side of the sketch plane, the cut goes
    that way once (``from_geometry``), with no trial. The side without
    material is a rebuild error, and SolidWorks played its error sound for
    every trial although the trial was deleted. The trial that remains, for a
    sketch inside the part, runs with the event sounds off
    (:func:`quiet.sounds_off`).

    Args:
        adapter: A connected adapter.
        params: The cut; see :func:`_create_cut_extrude_impl`.

    Returns:
        AdapterResult[SolidWorksFeature]: The cut that stays. Its parameters
        add ``direction_choice`` and, when both sides were measured,
        ``volume_removed_mm3``. ``ERROR`` when no side could be cut, or when
        the first side could not be cut again after the other was tried.
    """
    _through_one, through_both = _cut_end_condition(params)
    if (
        not adapter.currentModel
        or through_both
        or _cut_mid_plane(params)
        or _requested_cut_direction(params) is not None
    ):
        return _create_cut_extrude_impl(adapter, params)

    side = _side_from_geometry(adapter, params)
    if side is not None:
        cut = _create_cut_extrude_impl(adapter, params, reverse=side)
        return _with_choice(cut, "from_geometry") if cut.is_success else cut

    with quiet.sounds_off(adapter, own_operation=True):
        return await _cut_by_trial(adapter, params)


def _side_from_geometry(adapter: Any, params: Any) -> bool | None:
    """The ``reverse`` that cuts toward all the material, when it is on one side.

    Only for a cut that starts on its sketch plane: one started off it
    (``start_offset``) can have material on both sides of where it starts.

    Args:
        adapter: A connected adapter with a ``currentModel``.
        params: The cut.

    Returns:
        bool | None: :data:`_ALONG_NORMAL` or its opposite; None when the part
        straddles the plane, the sketch is unnamed, or anything can't be read
        (:func:`cut_side.material_side`).
    """
    if float(getattr(params, "start_offset", 0.0) or 0.0):
        return None
    name = getattr(params, "sketch_name", None) or getattr(
        adapter, "_last_sketch_name", None
    )
    if not isinstance(name, str) or not name:
        return None
    read = adapter._handle_com_operation(
        "read_cut_side", lambda: cut_side.material_side(adapter, name)
    )
    along = read.data if read.is_success else None
    if along is None:
        return None
    return _ALONG_NORMAL if along else not _ALONG_NORMAL


async def _cut_by_trial(
    adapter: Any, params: ExtrusionParameters
) -> AdapterResult[SolidWorksFeature]:
    """Cut both sides in turn and keep the one that removes more.

    See :func:`_create_cut_extrude_choosing_side`; its caller mutes the
    event sounds around it.
    """
    before = await _part_volume(adapter)
    first = _create_cut_extrude_impl(adapter, params)
    if not first.is_success or first.data is None:
        return first
    applied = first.data.parameters or {}
    if applied.get("direction_flipped"):
        return first
    after = await _part_volume(adapter) if before is not None else None
    if before is None or after is None:
        return _with_choice(
            first, "not_compared", note="the part's volume could not be read"
        )

    along = before - after
    sketch = applied.get("sketch_name")
    name = first.data.name
    deleted = _delete_feature_impl(adapter, name)
    if not deleted.is_success:
        return _with_choice(
            first,
            "not_compared",
            note=f"the cut could not be deleted to try the other side: {deleted.error}",
        )

    other = _create_cut_extrude_impl(
        adapter, params, reverse=not _ALONG_NORMAL, sketch_name=sketch, name=name
    )
    # The other side building nothing means it has no material.
    removed: dict[str, float] | None = {"along_normal": along, "against_normal": 0.0}
    choice = "only_side_with_material"
    note: str | None = None
    if other.is_success and other.data is not None:
        after_other = await _part_volume(adapter)
        if after_other is None:
            removed = None
            choice, note = "not_compared", "the part's volume could not be read"
        else:
            against = before - after_other
            removed = {"along_normal": along, "against_normal": against}
            if _removes_more(against, along):
                return _with_choice(other, "more_material", removed)
            choice = (
                "more_material" if _removes_more(along, against) else "equal_material"
            )
        undone = _delete_feature_impl(adapter, other.data.name)
        if not undone.is_success:
            return _with_choice(
                other,
                "not_compared",
                removed,
                note=f"the cut against the sketch normal could not be deleted "
                f"to cut along it again: {undone.error}",
            )

    again = _create_cut_extrude_impl(
        adapter, params, reverse=_ALONG_NORMAL, sketch_name=sketch, name=name
    )
    if not again.is_success:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"The cut along the sketch normal removed {along:.4g} mm3, but "
                "after the other side was tried it could not be cut again, so "
                f"the part has no cut from '{sketch}': {again.error}"
            ),
            execution_time=again.execution_time,
        )
    return _with_choice(again, choice, removed, note)


def _parse_edge_spec(
    edge_name: str,
) -> tuple[str, float, float, float, str]:
    """Parse an edge/face specification string into (name, x, y, z, entity_type).

    Supports three formats:
    - ``"Edge<1>"`` — name-based EDGE selection (x=y=z=0.0, SW looks up by
      topology name)
    - ``"x,y,z"`` — coordinate-based EDGE selection (name="", coordinate hint
      in metres)
    - ``"face:x,y,z"`` (case-insensitive prefix) — coordinate-based FACE
      selection. Selecting a whole face and handing it to
      ``InsertFeatureChamfer``/``FeatureFillet3`` chamfers/fillets every
      edge bounding that face in one call. It is the robust way to reach a
      hole's rim: the rim is one edge of the face the hole opens onto, and
      a point well inside that face is clear of every boundary, whereas an
      edge point has to land on the rim itself.

    Every coordinate pick must lie within ``_PICK_TOLERANCE_M`` of the edge
    or face it resolves to. (A 2026-09-18 note here said an edge pick aimed
    at a hole rim landed on a 30 mm outer edge; the test's point was on that
    outer edge, because it assumed the wrong height axis. See #199.)
    """
    prefix, _, rest = edge_name.partition(":")
    if prefix.strip().lower() == "face":
        parts = rest.split(",")
        if len(parts) == 3:
            try:
                x, y, z = float(parts[0]), float(parts[1]), float(parts[2])
                return "", x, y, z, "FACE"
            except ValueError:
                pass
        return rest, 0.0, 0.0, 0.0, "FACE"

    parts = edge_name.split(",")
    if len(parts) == 3:
        try:
            x, y, z = float(parts[0]), float(parts[1]), float(parts[2])
            return "", x, y, z, "EDGE"
        except ValueError:
            pass
    return edge_name, 0.0, 0.0, 0.0, "EDGE"


#: A coordinate pick must lie this close to the edge/face it resolves to.
#: Generous enough for a rounded midpoint, far below any real feature size,
#: so a point that is not on any edge fails instead of grabbing a neighbour.
_PICK_TOLERANCE_M = 5e-4

#: SolidWorks' own pick at a point (``SelectByID2``) is kept when the edge it
#: selects passes this close to the point. Two different edges that close to
#: one point meet there (a vertex), where either is the point's edge; an edge
#: picked through the view instead (a front edge hiding the one meant) lies a
#: wall's thickness away and is undone.
_DIRECT_PICK_TOLERANCE_M = 5e-5

#: Every cached bounding box is grown by this much on each side, so an edge
#: or face lying a little outside the box read for it (a tolerant edge, a
#: rounded face box) is never ruled out. It only costs a few more measurements.
_BOX_PAD_M = 1e-4

#: How many picks a picker must expect before it reads a bounding box for
#: every entity of a body. Without boxes each pick measures every entity, one
#: ``GetClosestPointOn`` each; a line edge's box takes about twenty round
#: trips (its curve, two vertices and their points, plus pywin32's type
#: lookups on each new dispatch), so for edges that pays only for many picks.
#: A face's box is two, and far cheaper for SolidWorks to answer than a
#: closest point on a spline face, so faces always get theirs. (Edges of a
#: body whose faces can be read don't need edge boxes: see
#: :class:`_BodyEntityPicker`.)
_INDEX_MIN_PICKS = {"GetEdges": 20, "GetFaces": 1}

#: ``((xmin, ymin, zmin), (xmax, ymax, zmax))`` in metres.
_Box = tuple[tuple[float, ...], tuple[float, ...]]


class _PickBody:
    """One solid body for a picker: its box, entity lists and their boxes."""

    def __init__(self, body: Any, box: _Box | None) -> None:
        self.body = body
        self.box = box
        self.entities: dict[str, list[Any]] = {}
        self.boxes: dict[str, list[_Box | None]] = {}


class _BodyEntityPicker:
    """Find the body edge or face nearest a point, by true closest distance.

    ``SelectByID2("", "EDGE", x, y, z, ...)`` picks along the view direction
    through the point, so on a 12 mm plate seen from the front an edge at
    z=-6 is hidden behind the matching edge at z=+6 and the front one is
    selected instead - silently. This measures the distance from the point
    to the closest point *on* each candidate edge (or face)
    (``IEdge`` / ``IFace2.GetClosestPointOn``), which does not depend on the
    view, vertices or midpoints.

    Measuring every edge was what made one coordinate chamfer take 46 s and
    110 s on the Lid, a part with about 23 text bodies' worth of edges. So
    the candidates are pruned by boxes first, and only those that can lie
    within :data:`_PICK_TOLERANCE_M` of the point are measured (a pick
    further away is refused anyway):

    * with more than one body, a body whose box (``IBody2.GetBodyBox``) is
      further away is left out whole;
    * an edge is looked for among the edges (``IFace2.GetEdges``) of the
      faces whose box (``IFace2.GetBox``) is within reach, an edge shared by
      two faces measured once. A body whose faces can't be read has its
      edges (``IBody2.GetEdges``) measured as before.

    Every edge lies on the faces it bounds, and a box is never closer than
    what it holds, so the nearest edge within the tolerance is always among
    the candidates. Lists and boxes are read once per picker, so a fillet
    over many points costs one walk. A picker told to expect many edge picks
    (``picks``, at least :data:`_INDEX_MIN_PICKS`) also reads a box for each
    edge of a body without faces, and measures nearest box first, stopping
    at the first box further than the best distance found. On a tie the
    first candidate wins: body order, then face order on a body with faces.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        picks: How many picks the caller will make, per getter
            (``"GetEdges"`` / ``"GetFaces"``). Defaults to one of each.

    Attributes:
        pruned: Whether the last :meth:`nearest` left out bodies or faces by
            their boxes, so a miss is "nothing within the tolerance".
    """

    def __init__(self, adapter: Any, picks: dict[str, int] | None = None) -> None:
        self._adapter = adapter
        self._picks = dict(picks or {})
        self._bodies: list[_PickBody] | None = None
        # id(face) -> its edges; the faces stay held by their body's list.
        self._face_edges: dict[int, list[Any]] = {}
        # id -> (object, names flagged on it). Holding the object stops its
        # id from passing to another dispatch while the picker lives.
        self._flagged: dict[int, tuple[Any, set[str]]] = {}
        self._select_data: dict[int, Any] = {}
        self._rebuilt = False
        self.pruned = False
        self.direct_picks = 0
        self._manager: Any = None

    def rebuild(self) -> None:
        """Run ``ForceRebuild3(True)``, once per picker (pitfall #13).

        A rebuild makes recent features' edges resolvable, and clears the
        selection (pitfall #23), so it must come before anything is selected.
        """
        if not self._rebuilt:
            self._rebuilt = True
            model = self._adapter.currentModel
            self._adapter._attempt(lambda: model.ForceRebuild3(True), default=None)

    def nearest(
        self, getter: str, point: tuple[float, float, float]
    ) -> tuple[Any, float] | None:
        """Return ``(entity, distance_m)`` for the closest candidate.

        Candidates (:meth:`_candidates`) are measured nearest box first (in
        their order when there are no boxes), and the search stops at the
        first box further away than the best distance measured: nothing in
        it can be closer.

        Returns:
            tuple[Any, float] | None: The nearest entity and its distance;
            ``(None, inf)`` when boxes ruled out every entity that could lie
            within :data:`_PICK_TOLERANCE_M`; ``None`` when nothing could be
            read or measured at all.
        """
        candidates = self._candidates(getter, point)
        best: tuple[Any, float] | None = None
        best_index = 0
        for index in sorted(range(len(candidates)), key=lambda i: candidates[i][1]):
            entity, bound = candidates[index]
            if best is not None and bound > best[1]:
                break
            distance = self._distance(entity, point)
            if distance is None:
                continue
            # A tie goes to the first candidate, as it does when every
            # candidate is measured in order.
            if best is None or (distance, index) < (best[1], best_index):
                best, best_index = (entity, distance), index
        if best is None and self.pruned:
            return None, math.inf
        return best

    def _body_list(self) -> list[_PickBody]:
        """The part's solid bodies, each with its box when there are several."""
        if self._bodies is None:
            model = self._adapter.currentModel
            _flag(self._adapter, model, "GetBodies2")
            bodies = as_list(
                _attempt(self._adapter, lambda: model.GetBodies2(0, False))
            )
            # A body's box only pays when there is another body to rule out.
            self._bodies = [
                _PickBody(
                    body, _body_box(self._adapter, body) if len(bodies) > 1 else None
                )
                for body in bodies
            ]
        return self._bodies

    def _of(self, body: _PickBody, getter: str) -> list[Any]:
        """A body's ``GetEdges()`` or ``GetFaces()``, read once."""
        if getter not in body.entities:
            _flag(self._adapter, body.body, getter)
            body.entities[getter] = as_list(
                _attempt(self._adapter, lambda: getattr(body.body, getter)())
            )
        return body.entities[getter]

    def _candidates(
        self, getter: str, point: tuple[float, float, float]
    ) -> list[tuple[Any, float]]:
        """``(entity, box distance)`` for every entity that may be in reach.

        Sets :attr:`pruned` when a body's or a face's box ruled it out.
        """
        self.pruned = False
        found: list[tuple[Any, float]] = []
        for body in self._body_list():
            if _box_distance(body.box, point) > _PICK_TOLERANCE_M:
                self.pruned = True
                continue
            if getter == "GetEdges":
                faces = self._of(body, "GetFaces")
                if faces:
                    found.extend((e, 0.0) for e in self._edges_near(body, faces, point))
                    continue
            entities = self._of(body, getter)
            found.extend(
                zip(entities, self._lower_bounds(body, getter, point), strict=True)
            )
        return found

    def _edges_near(
        self, body: _PickBody, faces: list[Any], point: tuple[float, float, float]
    ) -> list[Any]:
        """The edges of the body's faces whose box is within reach, each once.

        An edge bounds two faces, and SolidWorks hands back a new wrapper for
        it from each; ``same_com_object`` (no call to SolidWorks) tells.
        """
        near: list[Any] = []
        for face, box in zip(faces, self._boxes_of(body, "GetFaces"), strict=True):
            if _box_distance(box, point) > _PICK_TOLERANCE_M:
                self.pruned = True
                continue
            for edge in self._edges_of(face):
                if not any(sw_type_info.same_com_object(edge, seen) for seen in near):
                    near.append(edge)
        return near

    def _edges_of(self, face: Any) -> list[Any]:
        """A face's ``GetEdges()``, read once."""
        if id(face) not in self._face_edges:
            _flag(self._adapter, face, "GetEdges")
            self._face_edges[id(face)] = as_list(
                _attempt(self._adapter, lambda: face.GetEdges())
            )
        return self._face_edges[id(face)]

    def pick_edge_at(
        self, point: tuple[float, float, float], append: bool, mark: int = 0
    ) -> bool:
        """Try SolidWorks' own pick at ``point``; keep it if the edge is there.

        On a merged body (a plate with letters cut in it) one face carries
        every letter's edges, so its box rules nothing out and the search
        reads hundreds of boxes and edges: 6 s for one pick (probe,
        2026-11-16). ``SelectByID2("", "EDGE", x, y, z)`` is one call, but it
        picks through the view (the class docstring), so its edge is kept only
        when it passes within :data:`_DIRECT_PICK_TOLERANCE_M` of the point.
        Otherwise that pick is taken back (``ISelectionMgr.DeSelect2``) and
        the caller searches as before.

        Returns:
            bool: True when the edge at the point is selected under ``mark``;
            False when the caller should search (the selection is as it was).

        Raises:
            RuntimeError: A rejected pick could not be taken back.
        """
        adapter = self._adapter
        model = adapter.currentModel
        manager = self._selection_manager()
        if manager is None:
            return False
        self._flag_once(manager, "GetSelectedObjectCount2")
        self._flag_once(manager, "GetSelectedObject6")
        if not append:
            _attempt(adapter, lambda: model.ClearSelection2(True))
        before = self._selected_count(manager)
        if before is None:
            return False
        x, y, z = point
        picked = _attempt(
            adapter,
            lambda: model.Extension.SelectByID2(
                "", "EDGE", x, y, z, True, mark, _null_callout(), 0
            ),
            False,
        )
        after = self._selected_count(manager) if picked else before
        if after is None or after <= before:
            return False
        edge = _attempt(adapter, lambda: manager.GetSelectedObject6(after, -1))
        # None (unreadable) measures as None, and the pick is taken back.
        distance = self._distance(edge, point)
        if (
            after == before + 1
            and distance is not None
            and distance <= _DIRECT_PICK_TOLERANCE_M
        ):
            self.direct_picks += 1
            return True
        self._take_back(manager, before, after)
        return False

    def _selection_manager(self) -> Any:
        """The model's ``ISelectionMgr``, read once per picker."""
        if self._manager is None:
            model = self._adapter.currentModel
            self._manager = _attempt(self._adapter, lambda: model.SelectionManager)
        return self._manager

    def _selected_count(self, manager: Any) -> int | None:
        """How many objects are selected, or None when it can't be read."""
        count = _attempt(self._adapter, lambda: manager.GetSelectedObjectCount2(-1))
        if isinstance(count, bool) or not isinstance(count, int):
            return None
        return count

    def _take_back(self, manager: Any, before: int, after: int) -> None:
        """Deselect what a trial pick added, from the last one back.

        Raises:
            RuntimeError: The selection didn't go back to ``before`` objects.
        """
        self._flag_once(manager, "DeSelect2")
        for index in range(after, before, -1):
            _attempt(self._adapter, lambda i=index: manager.DeSelect2(i, -1))
        if self._selected_count(manager) != before:
            raise RuntimeError(
                "A trial pick with SelectByID2 could not be taken back, so the "
                "selection may hold an edge that was not asked for."
            )

    def select(self, entity: Any, append: bool, mark: int = 0) -> bool:
        """Select ``entity`` with ``IEntity.Select4`` under ``mark``."""
        select_data = self._selection_data(mark)
        if select_data is None:
            return False
        self._flag_once(entity, "Select4")
        return bool(
            _attempt(self._adapter, lambda: entity.Select4(append, select_data), False)
        )

    def _lower_bounds(
        self, body: _PickBody, getter: str, point: tuple[float, float, float]
    ) -> list[float]:
        """Each of a body's entities' box distance from ``point``; 0 without boxes."""
        if self._picks.get(getter, 1) < _INDEX_MIN_PICKS[getter]:
            return [0.0] * len(self._of(body, getter))
        return [_box_distance(box, point) for box in self._boxes_of(body, getter)]

    def _boxes_of(self, body: _PickBody, getter: str) -> list[_Box | None]:
        """A box for each of a body's edges or faces, read once."""
        if getter not in body.boxes:
            read = _face_box if getter == "GetFaces" else _edge_box
            boxes = []
            for entity in self._of(body, getter):
                limits.check("reading edge and face boxes")
                boxes.append(read(self._adapter, entity))
            body.boxes[getter] = boxes
        return body.boxes[getter]

    def _distance(self, entity: Any, point: tuple[float, float, float]) -> float | None:
        """Distance from ``point`` to the closest point on ``entity``, or None."""
        limits.check("measuring edges")
        self._flag_once(entity, "GetClosestPointOn")
        closest = _attempt(
            self._adapter, lambda: list(entity.GetClosestPointOn(*point))
        )
        if not closest or len(closest) < 3:
            return None
        return math.dist([float(c) for c in closest[:3]], point)

    def _flag_once(self, obj: Any, name: str) -> None:
        """Flag ``name`` on ``obj`` unless this picker already has.

        Each flag is a ``GetIDsOfNames`` round trip, and it stays on the
        dispatch, so one per entity is enough however many picks measure it.
        """
        held, names = self._flagged.setdefault(id(obj), (obj, set()))
        if name not in names:
            names.add(name)
            _flag(self._adapter, held, name)

    def _selection_data(self, mark: int) -> Any:
        """One ``SelectData`` per mark, reused for every entity (pitfall #24)."""
        if mark not in self._select_data:
            sel_mgr = self._selection_manager()
            _flag(self._adapter, sel_mgr, "CreateSelectData")
            select_data = _attempt(self._adapter, lambda: sel_mgr.CreateSelectData())
            if select_data is None:
                return None
            if mark:
                _attempt(self._adapter, lambda: setattr(select_data, "Mark", mark))
            self._select_data[mark] = select_data
        return self._select_data[mark]


def _padded(lo: list[float], hi: list[float]) -> _Box:
    """The box from ``lo`` to ``hi``, grown by :data:`_BOX_PAD_M` each side."""
    return (
        tuple(c - _BOX_PAD_M for c in lo),
        tuple(c + _BOX_PAD_M for c in hi),
    )


def _box_distance(box: _Box | None, point: tuple[float, float, float]) -> float:
    """Distance from ``point`` to ``box``: 0 inside it, or with no box."""
    if box is None:
        return 0.0
    lo, hi = box
    gaps = (max(a - p, 0.0, p - b) for a, b, p in zip(lo, hi, point, strict=True))
    return math.sqrt(sum(gap * gap for gap in gaps))


def _edge_box(adapter: Any, edge: Any) -> _Box | None:
    """A box holding ``edge``, or ``None`` when no bound is known.

    A line lies between its two vertices, an arc (or a full circle, which
    has no vertices) inside its whole circle. Any other curve, or geometry
    that cannot be read, gets no box and is always measured. These are the
    reads ``face_selection.describe_edge`` makes (pitfall #24).
    """
    _flag(adapter, edge, "GetCurve")
    curve = _attempt(adapter, lambda: edge.GetCurve())
    if curve is None:
        return None
    _flag(adapter, curve, "IsLine", "IsCircle")
    if _attempt(adapter, lambda: curve.IsLine(), False):
        return _line_box(adapter, edge)
    if _attempt(adapter, lambda: curve.IsCircle(), False):
        return _circle_box(_attempt(adapter, lambda: list(curve.CircleParams)))
    return None


def _line_box(adapter: Any, edge: Any) -> _Box | None:
    """The box spanned by a straight edge's start and end vertex."""
    _flag(adapter, edge, "GetStartVertex", "GetEndVertex")
    ends: list[list[float]] = []
    for getter in ("GetStartVertex", "GetEndVertex"):
        vertex = _attempt(adapter, lambda g=getter: getattr(edge, g)())
        _flag(adapter, vertex, "GetPoint")
        point = _attempt(adapter, lambda v=vertex: list(v.GetPoint()))
        if not point or len(point) < 3:
            return None
        ends.append([float(c) for c in point[:3]])
    start, end = ends
    return _padded(
        [min(a, b) for a, b in zip(start, end, strict=True)],
        [max(a, b) for a, b in zip(start, end, strict=True)],
    )


def _circle_box(params: list[Any] | None) -> _Box | None:
    """The box of a whole circle, from ``ICurve.CircleParams``.

    ``params`` is ``[cx, cy, cz, ax, ay, az, radius]`` in metres. Along each
    axis the circle reaches ``radius * sqrt(1 - n_i**2)`` from its centre,
    ``n`` being its unit axis; a zero axis gives the radius every way.
    """
    if not params or len(params) < 7:
        return None
    center = [float(c) for c in params[0:3]]
    axis = [float(c) for c in params[3:6]]
    radius = abs(float(params[6]))
    length = math.hypot(*axis) or 1.0
    half = [radius * math.sqrt(max(0.0, 1.0 - (a / length) ** 2)) for a in axis]
    return _padded(
        [c - h for c, h in zip(center, half, strict=True)],
        [c + h for c, h in zip(center, half, strict=True)],
    )


def _corner_box(raw: Any) -> _Box | None:
    """A padded box from two opposite corners ``[x1, y1, z1, x2, y2, z2]``."""
    if not raw or len(raw) < 6:
        return None
    corners = [float(c) for c in raw[:6]]
    return _padded(
        [min(corners[i], corners[i + 3]) for i in range(3)],
        [max(corners[i], corners[i + 3]) for i in range(3)],
    )


def _face_box(adapter: Any, face: Any) -> _Box | None:
    """The box ``IFace2.GetBox`` gives for ``face`` (two opposite corners)."""
    _flag(adapter, face, "GetBox")
    return _corner_box(_attempt(adapter, lambda: list(face.GetBox())))


def _body_box(adapter: Any, body: Any) -> _Box | None:
    """The box ``IBody2.GetBodyBox`` gives for ``body`` (two opposite corners)."""
    _flag(adapter, body, "GetBodyBox")
    return _corner_box(_attempt(adapter, lambda: list(body.GetBodyBox())))


def _no_entity_at(kind: str, point: tuple[float, float, float], distance: float) -> str:
    """The error for a coordinate pick that lands on no edge or face.

    ``distance`` is the nearest measured, or ``inf`` when boxes ruled out
    everything within :data:`_PICK_TOLERANCE_M` (nothing else was measured).
    """
    x, y, z = point
    where = f"({x * 1000:g}, {y * 1000:g}, {z * 1000:g}) mm"
    if math.isinf(distance):
        reach = f"none comes within {_PICK_TOLERANCE_M * 1000:g} mm of it"
    else:
        reach = f"the nearest is {distance * 1000:.3f} mm away"
    return (
        f"No {kind} passes through {where}; {reach}. Give a point on the {kind} itself."
    )


def _select_by_view_pick(
    adapter: Any,
    x: float,
    y: float,
    z: float,
    append: bool,
    mark: int,
    entity_type: str,
) -> bool:
    """Fallback pick through ``SelectByID2`` when no body geometry is readable.

    Tries the point plus small radial/Y offsets. View-dependent (see
    :class:`_BodyEntityPicker`), so only used when the body walk found
    nothing to measure.
    """
    model = adapter.currentModel
    r = math.sqrt(x**2 + z**2)
    if r > 0:
        candidates = [
            (x, y, z),
            (x * 0.999, y, z * 0.999),
            (x * 1.001, y, z * 1.001),
            (x * 0.997, y, z * 0.997),
            (x * 1.003, y, z * 1.003),
            (x, y * 0.999, z),
            (x, y * 1.001, z),
        ]
    else:
        candidates = [(x, y, z), (x, y * 0.999, z), (x, y * 1.001, z)]

    for cx, cy, cz in candidates:
        try:
            selected = bool(
                model.Extension.SelectByID2(
                    "", entity_type, cx, cy, cz, append, mark, _null_callout(), 0
                )
            )
        except Exception:
            selected = False
        if selected:
            return True
    return False


def _select_edge_by_coord(
    adapter: Any,
    x: float,
    y: float,
    z: float,
    append: bool,
    mark: int = 0,
    entity_type: str = "EDGE",
    picker: _BodyEntityPicker | None = None,
) -> bool:
    """Select the edge (or face) nearest to (x, y, z) in metres.

    Rebuilds (once per picker) before the first entity in the selection set
    so that recent features are fully tessellated and selectable, then
    resolves the point with :class:`_BodyEntityPicker` - the entity whose
    closest point is nearest, independent of the view. Only when no body
    edge/face can be read at all does it fall back to the view-dependent
    ``SelectByID2`` pick.

    ``entity_type`` is normally ``"EDGE"``, but pass ``"FACE"`` to select a
    whole face instead. Any other type (``"VERTEX"`` from
    ``measure_entities``) goes straight to the ``SelectByID2`` pick: a vertex
    lies on its edges at distance 0, so the edge walk would select an edge
    in its place.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        x: X in metres.
        y: Y in metres.
        z: Z in metres.
        append: Add to the current selection instead of replacing it.
        mark: Selection mark.
        entity_type: ``"EDGE"``, ``"FACE"``, or another ``SelectByID2``
            type such as ``"VERTEX"``.
        picker: Reuse a picker (its body walk, boxes and rebuild) across
            several picks.

    Returns:
        bool: True if an entity was selected; False otherwise.

    Raises:
        LookupError: When the nearest entity is further than
            ``_PICK_TOLERANCE_M`` from the point - picking it anyway would
            silently act on the wrong edge.
    """
    picker = picker or _BodyEntityPicker(adapter)

    # Rebuild to tessellate geometry from recent features before the first
    # entity in the selection set (when append=False this is the first one).
    if not append:
        picker.rebuild()

    # Only edges and faces are walked on the body; anything else (a vertex)
    # keeps the SelectByID2 pick, which honours the requested type.
    if entity_type not in ("EDGE", "FACE"):
        return _select_by_view_pick(adapter, x, y, z, append, mark, entity_type)

    # SolidWorks' own pick first: kept only when its edge is at the point.
    if entity_type == "EDGE" and picker.pick_edge_at((x, y, z), append, mark):
        return True

    getter = "GetFaces" if entity_type == "FACE" else "GetEdges"
    nearest = picker.nearest(getter, (x, y, z))
    if nearest is None:
        return _select_by_view_pick(adapter, x, y, z, append, mark, entity_type)

    entity, distance = nearest
    if distance > _PICK_TOLERANCE_M:
        raise LookupError(_no_entity_at(entity_type.lower(), (x, y, z), distance))
    return picker.select(entity, append, mark)


def _select_face_edges_by_coord(
    adapter: Any,
    x: float,
    y: float,
    z: float,
    append: bool,
    picker: _BodyEntityPicker,
) -> bool:
    """Select every edge bounding the face through (x, y, z) in metres.

    ``IModelDoc2.FeatureFillet3`` (SW 2025+) given a selected *face* returns
    success but builds nothing - no feature, no volume change (seen live on
    SW 2026). Expanding the face to its edges first gives it what it can
    fillet.

    Returns:
        bool: True when the face was found and all of its edges selected.

    Raises:
        LookupError: When no face lies within ``_PICK_TOLERANCE_M``.
    """
    if not append:
        picker.rebuild()
    nearest = picker.nearest("GetFaces", (x, y, z))
    if nearest is None:
        return False
    face, distance = nearest
    if distance > _PICK_TOLERANCE_M:
        raise LookupError(_no_entity_at("face", (x, y, z), distance))
    _flag(adapter, face, "GetEdges")
    edges = as_list(_attempt(adapter, lambda: face.GetEdges()))
    if not edges:
        return False
    for index, edge in enumerate(edges):
        if not picker.select(edge, append or index > 0):
            return False
    return True


def _metres_hint(point: tuple[float, float, float], entity_type: str) -> str:
    """A note for a missed point that reads as mm: edge points are metres.

    Every other input of the server is mm, so a point given in mm lands
    metres from the part (MMPLA Lid build, 2026-12-06). Points within 1 m of
    the origin get no note: there a miss is more likely a point off the edge.
    """
    if max(abs(v) for v in point) <= 1.0:
        return ""
    prefix = "face:" if entity_type == "FACE" else ""
    metres = ",".join(f"{v / 1000:g}" for v in point)
    millimetres = ", ".join(f"{v:g}" for v in point)
    return (
        " Edge points here are in metres, not mm like other inputs: for "
        f"({millimetres}) mm give '{prefix}{metres}'."
    )


def _select_edge_specs(adapter: Any, edge_names: list[str], face_edges: bool) -> None:
    """Clear the selection, then select every spec of ``edge_names`` in order.

    Names go through ``SelectByID2``. Coordinate specs share one
    :class:`_BodyEntityPicker`, told how many picks are coming, so the body
    is walked (and, for many picks, each entity's box read) once per call
    rather than once per point, and the model is rebuilt once, before
    anything is selected. Every spec after the first appends.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        edge_names: Specs as :func:`_parse_edge_spec` reads them.
        face_edges: Select the edges bounding a ``face:x,y,z`` face (for a
            fillet: ``FeatureFillet3`` builds nothing from a face) instead of
            the face itself (for a chamfer).

    Raises:
        LookupError: For the first spec, in order, that selects nothing, or
            whose point is further than ``_PICK_TOLERANCE_M`` from every
            edge or face.
    """
    model = adapter.currentModel
    adapter._attempt(lambda: model.ClearSelection2(True), default=None)

    specs = [_parse_edge_spec(edge_name) for edge_name in edge_names]
    picks: dict[str, int] = {}
    for sel_name, _x, _y, _z, entity_type in specs:
        if sel_name == "":
            getter = "GetFaces" if entity_type == "FACE" else "GetEdges"
            picks[getter] = picks.get(getter, 0) + 1
    picker = _BodyEntityPicker(adapter, picks)
    if picks:
        picker.rebuild()

    for idx, (edge_name, spec) in enumerate(zip(edge_names, specs, strict=True)):
        limits.check(f"selecting edge {idx + 1} of {len(edge_names)}")
        sel_name, x, y, z, entity_type = spec
        append = idx > 0  # first edge starts fresh, subsequent ones append
        if sel_name == "":
            try:
                if entity_type == "FACE" and face_edges:
                    selected = _select_face_edges_by_coord(
                        adapter, x, y, z, append=append, picker=picker
                    )
                else:
                    # Coordinate-based: the body edge (or face) nearest the point.
                    selected = _select_edge_by_coord(
                        adapter,
                        x,
                        y,
                        z,
                        append=append,
                        mark=0,
                        entity_type=entity_type,
                        picker=picker,
                    )
            except LookupError as exc:
                raise LookupError(
                    f"{exc}{_metres_hint((x, y, z), entity_type)}"
                ) from exc
        else:
            selected = adapter._attempt(
                lambda sn=sel_name, _x=x, _y=y, _z=z, _ap=append, _et=entity_type: (
                    model.Extension.SelectByID2(
                        sn, _et, _x, _y, _z, _ap, 0, _null_callout(), 0
                    )
                ),
                default=False,
            )
        if not selected:
            hint = _metres_hint((x, y, z), entity_type) if sel_name == "" else ""
            raise LookupError(f"Failed to select edge: {edge_name}{hint}")


def _add_fillet_impl(
    adapter: Any, radius: float, edge_names: list[str]
) -> AdapterResult[SolidWorksFeature]:
    """Create a constant-radius fillet on one or more named edges.

    Every spec in ``edge_names`` is selected by :func:`_select_edge_specs`
    (names through ``Extension.SelectByID2``, points by the nearest body
    edge or face).  After all edges are in the selection set,
    ``FeatureFillet3`` is called to build the feature.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        radius: Fillet radius in **millimetres**.  Converted to metres
            internally before the COM call.
        edge_names: List of SolidWorks edge entity names to fillet, e.g.
            ``["Edge<1>", "Edge<2>"]``, coordinate hints in metres
            (``"x,y,z"``), or ``"face:x,y,z"`` to select a whole face and
            fillet every edge bounding it — see :func:`_parse_edge_spec`.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Fillet"``.  On failure,
        ``status`` is ``ERROR``.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when an
            edge cannot be selected or ``FeatureFillet3`` returns ``None``.

    Example::

        result = pywin32_feature_ops.add_fillet(
            adapter, radius=3.0, edge_names=["Edge<1>", "Edge<3>"]
        )
        print(result.data.name)  # e.g. "Fillet1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    def _fillet_operation() -> SolidWorksFeature:
        """Inner COM closure that selects edges and invokes FeatureFillet3.

        Returns:
            SolidWorksFeature: Populated feature descriptor.

        Raises:
            LookupError: If an edge or face entry selects nothing.
            Exception: If the feature is ``None``.
        """
        # Detect SW major version for FeatureFillet3 parameter count
        fillet_sw_major = 0
        if getattr(adapter, "swApp", None):
            rev = adapter._attempt(
                lambda: adapter._get_attr_or_call(adapter.swApp, "RevisionNumber"),
                default="0",
            )
            try:
                fillet_sw_major = int(str(rev).split(".")[0])
            except (ValueError, IndexError):
                fillet_sw_major = 0

        # Only touch the selection when edges/faces were explicitly named.
        # An empty edge_names means "use whatever is already selected" --
        # e.g. entities the user hand-picked in the live UI via
        # get_selected_entities. Clearing unconditionally here used to wipe
        # that selection out from under the caller before FeatureFillet3
        # ever ran, so a live multi-edge UI selection silently fell through
        # to "no selection" (SW's own fillet-all-edges fallback) or an
        # earlier partial/stale selection instead of what was actually
        # picked. See com-api-pitfalls.md #22.
        features_before = _feature_count(adapter)

        if edge_names:
            # A selected face makes FeatureFillet3 build nothing, so a face
            # spec selects the edges bounding it instead.
            _select_edge_specs(adapter, edge_names, face_edges=True)
        # What the fillet is given, to compare with what it holds after.
        selected = edge_feature_check.selection_counts(adapter)

        # SW 2025+ (major >= 33): IModelDoc2.FeatureFillet3 (9 params).
        # Returns a non-zero int on success — NOT an IFeature — so we look up
        # the last modified feature afterwards to get the name/id.
        # Older builds: IFeatureManager.FeatureFillet3 (15 params, returns IFeature).
        if fillet_sw_major >= 33:
            result_code = adapter.currentModel.FeatureFillet3(
                radius / 1000.0,  # R1 in meters
                True,  # Propagate (VT_BOOL)
                0,  # Ftyp (VT_I4)
                False,  # VarRadTyp (VT_BOOL — must be bool, not int)
                0,  # OverflowType (VT_I4)
                0,  # NRadii (VT_I4)
                None,  # Radii (VT_VARIANT)
                False,  # UseHelpPoint (VT_BOOL)
                False,  # UseTangentHoldLine (VT_BOOL)
            )
            if not result_code:
                raise Exception(
                    "Failed to create fillet (IModelDoc2.FeatureFillet3 returned 0)"
                )
            feature = None  # int return — retrieve feature object below
        else:
            feature_manager = adapter.currentModel.FeatureManager
            feature = feature_manager.FeatureFillet3(
                radius / 1000.0,
                0,
                0,
                0,
                0,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                0,
                False,
            )
            if not feature:
                raise Exception("Failed to create fillet")

        # IModelDoc2.FeatureFillet3 returns non-zero for a selection it then
        # builds nothing from (e.g. a bare face, seen live on SW 2026), so a
        # success code alone proves nothing: the tree must have grown. An
        # unreadable count is not evidence either way; the caller also
        # compares volume.
        features_after = _feature_count(adapter)
        if (
            features_before is not None
            and features_after is not None
            and features_after <= features_before
        ):
            raise Exception(
                "FeatureFillet3 reported success but no fillet feature was added "
                f"(feature count stayed at {features_before}); the selected "
                "edges could not be filleted at this radius."
            )

        # Resolve the feature name — FeatureFillet3 on SW 2025+ returns an int,
        # not an IFeature, so we can only report a default name here.
        feature_name = "Fillet"
        if feature is not None:
            # Not hasattr(): it only swallows AttributeError, so a stale COM
            # dispatch raising on Name would fail a fillet that was created.
            try:
                feature_name = feature.Name or "Fillet"
            except Exception:  # noqa: BLE001 - int return / stale dispatch
                pass

        return SolidWorksFeature(
            name=feature_name,
            type="Fillet",
            id=(
                adapter._attempt(lambda: adapter._get_feature_id(feature), default="")
                if feature
                else ""
            ),
            parameters={"radius": radius, "edges": edge_names},
            properties={
                "created": datetime.now().isoformat(),
                **_edge_facts(adapter, selected, feature),
            },
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("add_fillet", _fillet_operation),
    )


def _add_chamfer_impl(
    adapter: Any,
    distance: float,
    edge_names: list[str],
    angle: float = 45.0,
    flip: bool = False,
) -> AdapterResult[SolidWorksFeature]:
    """Create an angle-distance chamfer on one or more named edges.

    Every spec in ``edge_names`` is selected by :func:`_select_edge_specs`
    (names through ``Extension.SelectByID2``, points by the nearest body
    edge or face).  After all edges
    are in the selection set, ``IFeatureManager::InsertFeatureChamfer`` is
    called with ``swChamferAngleDistance`` (type ``1``; equal distance is
    16). At 45 degrees the two legs are equal, which is what this call has
    always made. ``Options`` 1 is ``swFeatureChamferFlipDirection``, kept as
    the default so existing chamfers are unchanged; ``flip`` clears it. A version-gated
    ``IModelDoc2::FeatureChamferType`` path was tried for SW 2025+ but
    live-verified to silently create an empty, zero-volume feature -- see
    the comment at its call site for how this was confirmed and why
    ``InsertFeatureChamfer`` is used unconditionally instead.

    Args:
        adapter: A fully connected ``PyWin32Adapter`` with a non-``None``
            ``currentModel``.
        distance: Chamfer distance in **millimetres**, along one face.
            Converted to metres internally.
        angle: Chamfer angle in degrees (0-90 exclusive). Defaults to 45.
        flip: Measure ``distance`` along the other face.
        edge_names: List of SolidWorks edge entity names, e.g.
            ``["Edge<2>", "Edge<5>"]``, coordinate hints in metres
            (``"x,y,z"``), or ``"face:x,y,z"`` to select a whole face and
            chamfer every edge bounding it — see :func:`_parse_edge_spec`.

    Returns:
        AdapterResult[SolidWorksFeature]: On success, ``data`` is a
        ``SolidWorksFeature`` whose ``type`` is ``"Chamfer"``.  On failure,
        ``status`` is ``ERROR``.

    Raises:
        Exception: Propagated through ``_handle_com_operation`` when an
            edge cannot be selected or ``InsertFeatureChamfer`` returns
            ``None``.

    Example::

        result = pywin32_feature_ops.add_chamfer(
            adapter, distance=2.0, edge_names=["Edge<2>"]
        )
        print(result.data.name)  # e.g. "Chamfer1"
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    def _chamfer_operation() -> SolidWorksFeature:
        """Inner COM closure that selects edges and invokes the chamfer API.

        Returns:
            SolidWorksFeature: Populated feature descriptor.

        Raises:
            LookupError: If an edge or face entry selects nothing.
            Exception: If the feature is not created.
        """
        import math

        # Only touch the selection when edges/faces were explicitly named.
        # An empty edge_names means "use whatever is already selected" --
        # see the matching comment in _add_fillet_impl / com-api-pitfalls.md #22.
        if edge_names:
            # A chamfer takes a face as it is: it chamfers the face's edges.
            _select_edge_specs(adapter, edge_names, face_edges=False)
        # What the chamfer is given, to compare with what it holds after.
        selected = edge_feature_check.selection_counts(adapter)

        fm = adapter.currentModel.FeatureManager
        _flag_feature_methods(fm, "IFeatureManager")

        # IModelDoc2.FeatureChamferType (the documented "SW 2025+" call) was
        # tried here previously, gated on RevisionNumber >= 33. Live-verified
        # (2026-09-18, SW major 34 / SW2026): it returns cleanly and a
        # "Chamfer1" feature appears in the tree, but removes zero volume --
        # a silent no-op, not a real chamfer. IFeatureManager.InsertFeatureChamfer
        # was verified on the same install to actually remove material
        # (confirmed via mass-properties volume delta), so it is used
        # unconditionally rather than version-branching to a call that has
        # never been proven to work on any SW version.
        feature_name = "Chamfer"
        feature, insert_err = adapter._attempt_with_error(
            lambda: fm.InsertFeatureChamfer(
                0 if flip else 1,  # Options: swFeatureChamferFlipDirection
                1,  # ChamferType: swChamferAngleDistance
                distance / 1000.0,  # Width in metres
                math.radians(angle),
                0.0,
                0.0,
                0.0,
                0.0,
            )
        )
        if feature and hasattr(feature, "Name"):
            feature_name = feature.Name or "Chamfer"
        elif not feature:
            raise Exception(
                f"Failed to create chamfer (InsertFeatureChamfer: {insert_err})"
            )

        return SolidWorksFeature(
            name=feature_name,
            type="Chamfer",
            id=adapter._get_feature_id(feature) if feature else "",
            parameters={
                "distance": distance,
                "angle": angle,
                "flip": flip,
                "edges": edge_names,
            },
            properties={
                "created": datetime.now().isoformat(),
                **_edge_facts(adapter, selected, feature),
            },
        )

    return cast(
        AdapterResult[SolidWorksFeature],
        adapter._handle_com_operation("add_chamfer", _chamfer_operation),
    )


def _select_feature_by_name(adapter: Any, name: str, append: bool = False) -> Any:
    """Select a feature or sketch by name and return it.

    Resolves the entity with ``IModelDoc2::FeatureByName`` and selects it with
    ``IFeature::Select2(append, 0)`` - the same path used elsewhere in this
    adapter. ``SelectByID2`` is avoided here because it needs an entity-type
    string that differs between sketches and solid features, and because its
    ``Callout`` argument raises ``Type mismatch`` unless passed an explicit
    ``VT_DISPATCH`` null. Any ``name@document`` qualifier is stripped first.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        name: Feature or sketch name, e.g. ``"Boss-Extrude1"`` or ``"Sketch1"``.
        append: Add to the current selection instead of clearing it first.
            Defaults to False.

    Returns:
        Any: The selected ``IFeature``, or ``None`` when it does not exist or
        could not be selected.
    """
    bare = name.split("@", 1)[0]
    if not append:
        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )
    feature = adapter._attempt(
        lambda: adapter.currentModel.FeatureByName(bare), default=None
    )
    if not feature:
        return None
    selected = adapter._attempt(lambda: feature.Select2(append, 0), default=False)
    return feature if selected else None


def _found_by_name(adapter: Any, name: str) -> bool:
    """Whether ``IModelDoc2.FeatureByName`` finds a feature called ``name``."""
    return bool(
        adapter._attempt(lambda: adapter.currentModel.FeatureByName(name), default=None)
    )


def _feature_count(adapter: Any) -> int | None:
    """Return how many features the active model has, or ``None``.

    Used to confirm an edit changed the tree rather than trusting a COM call
    that reports success without doing anything.

    ``IFeatureManager::GetFeatureCount`` is used rather than walking
    ``FirstFeature``/``GetNextFeature``: the walk needs each dispatch flagged
    for ``IFeature`` before ``Name`` and ``GetNextFeature`` resolve, and on
    SW 2025 it still yields nothing, while the count is a single reliable
    call. ``FeatureByPositionReverse`` was measured returning nothing usable
    on the same document.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.

    Returns:
        int | None: The feature count, or ``None`` when it cannot be read -
        which is deliberately distinct from ``0``.
    """
    manager = adapter._attempt(
        lambda: adapter.currentModel.FeatureManager, default=None
    )
    if manager is None:
        return None
    flagged = sw_type_info.flagged(manager, "IFeatureManager")
    count = adapter._attempt(lambda: flagged.GetFeatureCount(True), default=None)
    return int(count) if isinstance(count, (int, float)) else None


def _is_suppressed(adapter: Any, feature: Any) -> bool | None:
    """Return a feature's suppression state, or ``None`` when unreadable.

    ``None`` is deliberately distinct from ``False``: it means the state could
    not be read, which is not evidence that the feature is unsuppressed.

    Args:
        adapter: A connected adapter.
        feature: An ``IFeature`` dispatch.

    Returns:
        bool | None: ``True`` suppressed, ``False`` not, ``None`` unknown.
    """
    state = adapter._attempt(
        lambda: adapter._get_attr_or_call(feature, "IsSuppressed"), default=None
    )
    if isinstance(state, bool):
        return state
    if isinstance(state, (list, tuple)) and state:
        return bool(state[0])
    if isinstance(state, int):
        return bool(state)
    return None


async def _removed_against_tree(
    adapter: Any, removed: list[str], went: Any, name: str
) -> tuple[list[str], int]:
    """The features a delete took, checked against how many went.

    ``removed`` are the features the delete read beforehand and found gone
    by name. When ``GetFeatureCount`` fell by another number (``went``), the
    tree is listed once (``list_features``) and a name still in it is
    dropped; what went beyond the names is counted, since nothing is left
    to read their names from.

    Args:
        adapter: The adapter (its ``list_features``).
        removed: The names found gone, in tree order.
        went: ``features_removed``: how far the count fell; None when it
            couldn't be read, which checks nothing.
        name: The feature asked for, without ``@document``: the names when
            none could be read.

    Returns:
        tuple[list[str], int]: The names, and how many more features went
        than they name.
    """
    counted = isinstance(went, int) and not isinstance(went, bool)
    if counted and went != len(removed):
        listing = await adapter.list_features(include_suppressed=True)
        if listing.is_success:
            remaining = {
                str(f.get("name"))
                for f in listing.data or []
                if isinstance(f, dict) and not f.get("component")
            }
            removed = [n for n in removed if n not in remaining]
    named = removed or [name]
    return named, max(went - len(named), 0) if counted else 0


#: ``swDeleteSelectionOptions_e`` (read from swconst.tlb, 2026):
#: ``swDelete_Children`` deletes the features built on the selection too,
#: ``swDelete_Absorbed`` a feature's own sketch with it.
_DELETE_CHILDREN = 1
_DELETE_ABSORBED = 2


def _feature_edit_operation(
    adapter: Any, operation_name: str, operation: Any
) -> AdapterResult[dict[str, Any]]:
    """Run a ``feature_editing`` operation; its errors read as plain sentences.

    Args:
        adapter: A connected adapter.
        operation_name: For ``_handle_com_operation`` and its prefix.
        operation: The zero-argument closure doing the COM work.

    Returns:
        AdapterResult[dict[str, Any]]: Its result; ``No active model`` first
        when there is no document.
    """
    from .com_utils import strip_op_prefix

    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")
    result = cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation(operation_name, operation),
    )
    if not result.is_success:
        result.error = strip_op_prefix(result.error, operation_name)
    return result


#: ``IFeature.GetTypeName2`` of a sketch.
_SKETCH_TYPE_NAMES = frozenset({"ProfileFeature", "3DProfileFeature"})
_SUB_FEATURE_MEMBERS = ("GetFirstSubFeature", "GetNextSubFeature", "GetTypeName2")


def _absorbed_sketches(adapter: Any, feature: Any) -> list[str]:
    """The sketches a feature absorbed: its sub-features that are sketches.

    A cut's or boss's sketch sits under it in the tree; ``GetFirstSubFeature``
    and ``GetNextSubFeature`` walk those.

    Args:
        adapter: A connected adapter.
        feature: The ``IFeature`` about to be deleted.

    Returns:
        list[str]: The sketch names, in tree order; empty for a sketch or a
        feature without one.
    """
    return [name for name, _sketch in _absorbed_sketch_features(adapter, feature)]


def _absorbed_sketch_features(adapter: Any, feature: Any) -> list[tuple[str, Any]]:
    """:func:`_absorbed_sketches` with each sketch's ``IFeature``."""
    found: list[tuple[str, Any]] = []
    adapter._attempt(
        lambda: sw_type_info.flag_members(feature, *_SUB_FEATURE_MEMBERS), default=0
    )
    sub = adapter._attempt(lambda: feature.GetFirstSubFeature(), default=None)
    guard = 0
    while sub is not None and guard < 1000:
        guard += 1
        adapter._attempt(
            lambda s=sub: sw_type_info.flag_members(s, *_SUB_FEATURE_MEMBERS), default=0
        )
        kind = adapter._attempt(lambda s=sub: s.GetTypeName2(), default=None)
        name = adapter._attempt(lambda s=sub: s.Name, default=None)
        if kind in _SKETCH_TYPE_NAMES and name:
            found.append((str(name), sub))
        sub = adapter._attempt(lambda s=sub: s.GetNextSubFeature(), default=None)
    return found


#: The most features :func:`_removal_candidates` reads: a guard against a
#: tree that loops. What it leaves out shows in the count check.
_MAX_REMOVAL_CANDIDATES = 1000


def _children_of(adapter: Any, feature: Any) -> list[tuple[str, Any]]:
    """The features built on ``feature`` (``IFeature.GetChildren``), by name."""
    children = adapter._attempt(
        lambda: adapter._get_attr_or_call(feature, "GetChildren"), default=None
    )
    found = []
    for child in as_list(children):
        name = adapter._attempt(lambda c=child: c.Name, default=None)
        if name:
            found.append((str(name), child))
    return found


def _removal_candidates(
    adapter: Any, feature: Any, name: str, absorbed: list[tuple[str, Any]]
) -> list[str]:
    """The features a delete of ``feature`` can take, in the order the tree lists them.

    ``swDelete_Children`` takes the features built on it
    (``IFeature.GetChildren``), and theirs in turn; ``swDelete_Absorbed``
    the sketches each of them absorbed (sub-features), with what is built
    on those. Each is read here before the delete, which leaves nothing of
    them to read: the delete's caller looks each up by name afterwards. A
    feature comes after the features it is built on and a sketch just
    before the feature that absorbed it, as the tree lists them; features
    that don't depend on each other keep the order they were found in.

    Args:
        adapter: A connected adapter.
        feature: The ``IFeature`` about to be deleted.
        name: Its tree name.
        absorbed: Its absorbed sketches (:func:`_absorbed_sketch_features`).

    Returns:
        list[str]: ``name`` and every feature the delete may take.
    """
    found: dict[str, int] = {}
    edges: set[tuple[str, str]] = set()  # (above, below) in the tree
    pending: list[tuple[str, Any, list[tuple[str, Any]] | None]] = [
        (name, feature, absorbed)
    ]
    while pending and len(found) < _MAX_REMOVAL_CANDIDATES:
        current, handle, sketches = pending.pop()
        if current in found:
            continue
        found[current] = len(found)
        if sketches is None:
            sketches = _absorbed_sketch_features(adapter, handle)
        children = _children_of(adapter, handle)
        edges.update((sketch, current) for sketch, _handle in sketches)
        edges.update((current, child) for child, _handle in children)
        # Popped in this order: its sketches, then its children.
        for later in reversed([*sketches, *children]):
            if later[0] not in found:
                pending.append((later[0], later[1], None))
    return _tree_order(found, edges)


def _tree_order(found: dict[str, int], edges: set[tuple[str, str]]) -> list[str]:
    """``found`` with each name after those ``edges`` put above it.

    Names free to go either way keep the order they were found in; a loop
    (no real tree has one) leaves its names last, in that order.
    """
    below: dict[str, list[str]] = {n: [] for n in found}
    above = dict.fromkeys(found, 0)
    for upper, lower in edges:
        if upper in found and lower in found and upper != lower:
            below[upper].append(lower)
            above[lower] += 1
    ready = [(index, n) for n, index in found.items() if above[n] == 0]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        _index, current = heapq.heappop(ready)
        ordered.append(current)
        for lower in below[current]:
            above[lower] -= 1
            if above[lower] == 0:
                heapq.heappush(ready, (found[lower], lower))
    placed = set(ordered)
    return ordered + [n for n in found if n not in placed]


def _delete_users_of(adapter: Any, feature: Any) -> tuple[Any, Exception | None]:
    """Delete the features built from ``feature``, with their absorbed sketch.

    SolidWorks won't delete a sketch a feature still uses: ``DeleteSelection2``
    returns False even with ``swDelete_Children`` (measured on 2026). Deleting
    the features that use it (``IFeature::GetChildren``) with
    ``swDelete_Absorbed`` takes the sketch with them.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        feature: The ``IFeature`` that could not be deleted on its own.

    Returns:
        tuple[Any, Exception | None]: ``DeleteSelection2``'s return value and
        what it raised; ``(False, None)`` when nothing uses ``feature``.
    """
    children = adapter._attempt(
        lambda: adapter._get_attr_or_call(feature, "GetChildren"), default=None
    )
    names = [
        str(name)
        for child in children or ()
        if (name := adapter._attempt(lambda c=child: c.Name, default=None))
    ]
    if not names:
        return False, None
    adapter._attempt(lambda: adapter.currentModel.ClearSelection2(True), default=None)
    for child_name in names:
        _select_feature_by_name(adapter, child_name, append=True)
    return cast(
        tuple[Any, Exception | None],
        adapter._attempt_with_error(
            lambda: adapter.currentModel.Extension.DeleteSelection2(
                _DELETE_CHILDREN | _DELETE_ABSORBED
            )
        ),
    )


def _delete_feature_impl(
    adapter: Any,
    name: str,
    delete_absorbed: bool = False,
    *,
    name_removed: bool = False,
) -> AdapterResult[dict[str, Any]]:
    """Delete a named feature or sketch from the active model.

    Selects the feature, then removes it with
    ``IModelDocExtension::DeleteSelection2(swDelete_Children)``, which takes
    the features built on it too ("erase this and what depends on it"), so
    the number of features removed is reported, not assumed to be one.
    ``IModelDoc2::EditDelete`` left a sketch in place when a cut used it
    (measured on SolidWorks 2026). A feature's own sketch is "absorbed", not
    a child, so deleting a cut leaves its sketch unless ``delete_absorbed``
    adds ``swDelete_Absorbed``; either way the absorbed sketches are named
    in ``absorbed_sketches``. A sketch a feature uses can't be deleted on its
    own at all, so its users are deleted instead, taking it with them
    (:func:`_delete_users_of`).

    Success is confirmed by the feature being absent from the tree
    afterwards, not by the call's return value.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        name: Name of the feature or sketch to delete.
        delete_absorbed: Delete the feature's own sketch with it.
        name_removed: Also read what the delete can take beforehand
            (:func:`_removal_candidates`, those ``FeatureByName`` finds) and
            report, as ``removed_features``, those no longer found after it.

    Returns:
        AdapterResult[dict[str, Any]]: What was deleted and how the tree
        changed. ``ERROR`` when there is no model or the feature is absent.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")
    bare = name.split("@", 1)[0]

    def _delete_operation() -> dict[str, Any]:
        before = _feature_count(adapter)
        feature = _select_feature_by_name(adapter, name)
        if feature is None:
            raise Exception(f"Feature not found: {name}")

        sketches = _absorbed_sketch_features(adapter, feature)
        absorbed = [sketch for sketch, _handle in sketches]
        own, candidates = bare, None
        if name_removed:
            # The tree's spelling ("Boss-Extrude1" for "boss-extrude1@Part1").
            own = str(adapter._attempt(lambda: feature.Name, default=None) or bare)
            candidates = [
                candidate
                for candidate in _removal_candidates(adapter, feature, own, sketches)
                # Found by name now, so "not found" afterwards means gone (a
                # child in another document, say, is never found).
                if candidate == own or _found_by_name(adapter, candidate)
            ]
        selected = adapter._attempt(
            lambda: adapter.currentModel.SelectionManager.GetSelectedObjectCount2(-1),
            default=None,
        )
        options = _DELETE_CHILDREN | (_DELETE_ABSORBED if delete_absorbed else 0)
        deleted, error = adapter._attempt_with_error(
            lambda: adapter.currentModel.Extension.DeleteSelection2(options)
        )
        if not deleted and error is None:
            deleted, error = _delete_users_of(adapter, feature)
        adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

        # Confirm by lookup: the feature must no longer resolve by name.
        still_there = adapter._attempt(
            lambda: adapter.currentModel.FeatureByName(bare), default=None
        )
        if still_there:
            outcome = (
                f"raised {error}" if error is not None else f"returned {deleted!r}"
            )
            raise Exception(
                f"SolidWorks did not delete feature: {name} (DeleteSelection2 "
                f"{outcome} with {selected} item(s) selected)"
            )

        after = _feature_count(adapter)
        data: dict[str, Any] = {
            "deleted": name,
            "features_before": before,
            "features_after": after,
            # Deleting a parent takes its children too, so this is often
            # more than one.
            "features_removed": (
                before - after if before is not None and after is not None else None
            ),
            "absorbed_sketches": absorbed,
        }
        if candidates is not None:
            data["removed_features"] = [
                candidate
                for candidate in candidates
                if candidate == own or not _found_by_name(adapter, candidate)
            ]
        return data

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("delete_feature", _delete_operation),
    )


def _suppress_feature_impl(
    adapter: Any, name: str, suppress: bool
) -> AdapterResult[dict[str, Any]]:
    """Suppress or unsuppress a named feature in the active model.

    Suppressing rolls a feature and its children out of the model without
    deleting it - the reversible way to turn off a bad feature.

    ``EditSuppress2`` and ``EditUnsuppress2`` report through the error channel
    only, so the resulting state is read back from ``IFeature::IsSuppressed``
    rather than inferred from the call returning quietly.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        name: Feature name to toggle.
        suppress: ``True`` to suppress, ``False`` to unsuppress.

    Returns:
        AdapterResult[dict[str, Any]]: The feature and its state afterwards.
        ``suppressed`` is ``None`` when the state could not be read back,
        which is not the same as "not suppressed".

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation(
            "suppress_feature", lambda: _suppress_in_active(adapter, name, suppress)
        ),
    )


def _suppress_in_active(adapter: Any, name: str, suppress: bool) -> dict[str, Any]:
    """Select a feature and suppress or unsuppress it with ``EditSuppress2`` / ``EditUnsuppress2``.

    The body of :func:`_suppress_feature_impl`'s COM operation, also run by
    ``configurations.set_suppression`` for a feature given no configurations.

    Returns:
        dict[str, Any]: ``feature``, ``requested``, ``suppressed`` (read back;
        None when unreadable) and ``was_suppressed``.

    Raises:
        Exception: No such feature, or SolidWorks refused or kept the state.
    """
    feature = _select_feature_by_name(adapter, name)
    if feature is None:
        raise Exception(f"Feature not found: {name}")

    was = _is_suppressed(adapter, feature)
    # EditSuppress2/EditUnsuppress2 take no arguments, and late binding
    # resolves them as properties on some dispatches: calling with ()
    # performs the edit and *then* raises "'bool' object is not callable",
    # so the operation succeeds while the caller sees a failure.
    member = "EditSuppress2" if suppress else "EditUnsuppress2"
    _, err = adapter._attempt_with_error(
        lambda: adapter._get_attr_or_call(adapter.currentModel, member)
    )
    if err is not None:
        action = "suppress" if suppress else "unsuppress"
        raise Exception(f"Failed to {action} {name}: {err}")

    adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

    # Re-resolve: the dispatch held above can go stale across a rebuild.
    refreshed = adapter._attempt(
        lambda: adapter.currentModel.FeatureByName(name.split("@", 1)[0]),
        default=None,
    )
    now = _is_suppressed(adapter, refreshed) if refreshed is not None else None
    if now is not None and now != suppress:
        action = "suppressed" if suppress else "unsuppressed"
        raise Exception(
            f"{name} reports suppressed={now} after being {action}; the "
            "call was accepted but the feature state did not change."
        )

    return {
        "feature": name,
        "requested": suppress,
        "suppressed": now,
        "was_suppressed": was,
    }


def _rename_feature_impl(
    adapter: Any, old_name: str, new_name: str
) -> AdapterResult[dict[str, Any]]:
    """Rename a named feature in the active model.

    ``IFeature::Name`` is a settable property, not a method - it is assigned
    directly, never called (see the property-vs-method flagging note in the
    COM threading section of ``CLAUDE.md``). SolidWorks silently refuses a
    rename onto a name another feature already uses, so a clash is checked
    for first and the new name is read back afterwards; a mismatch is
    reported as a failure rather than a quiet success.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        old_name: The feature's current name. Any ``name@document`` qualifier
            is stripped.
        new_name: The name to give it.

    Returns:
        AdapterResult[dict[str, Any]]: ``renamed`` (bool), ``old_name`` and
        ``new_name``. ``renamed`` is ``False`` with a ``reason`` when the two
        names are the same. ``ERROR`` when there is no model, the feature is
        absent, the target name is taken, or the rename did not take.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    # Resync from ActiveDoc: the user may have switched documents in the
    # SolidWorks UI since the last tool call (issue #91).
    sync = getattr(adapter, "_sync_current_model_from_active", None)
    if callable(sync):
        adapter._attempt(sync, default=None)
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    new = new_name.split("@", 1)[0].strip()
    if not new:
        return AdapterResult(
            status=AdapterResultStatus.ERROR, error="new_name must not be empty"
        )

    def _rename_operation() -> dict[str, Any]:
        bare = old_name.split("@", 1)[0]
        feature = adapter._attempt(
            lambda: adapter.currentModel.FeatureByName(bare), default=None
        )
        if not feature:
            raise Exception(f"Feature not found: {old_name}")

        if new == bare:
            return {
                "renamed": False,
                "old_name": bare,
                "new_name": new,
                "reason": "old and new names are the same",
            }

        # SolidWorks silently ignores a rename onto an existing feature name,
        # which would otherwise look like a success. Catch it up front.
        clash = adapter._attempt(
            lambda: adapter.currentModel.FeatureByName(new), default=None
        )
        if clash:
            raise Exception(
                f"Cannot rename to {new!r}: a feature with that name already exists"
            )

        _, err = adapter._attempt_with_error(lambda: setattr(feature, "Name", new))
        if err is not None:
            raise Exception(f"Failed to rename {bare} to {new}: {err}")

        adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

        refreshed = adapter._attempt(
            lambda: adapter.currentModel.FeatureByName(new), default=None
        )
        if refreshed is None:
            raise Exception(
                f"Rename to {new} was accepted but no feature resolves by that "
                "name afterwards; the call did not take."
            )
        actual = adapter._attempt(
            lambda: adapter._get_attr_or_call(refreshed, "Name"), default=None
        )
        renamed_to = actual if isinstance(actual, str) and actual else new
        # A sketch renamed while it is the session's latest keeps being the
        # one a feature without a sketch_name uses.
        if getattr(adapter, "_last_sketch_name", None) == bare:
            adapter._last_sketch_name = renamed_to
        return {
            "renamed": True,
            "old_name": bare,
            "new_name": actual if isinstance(actual, str) and actual else new,
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("rename_feature", _rename_operation),
    )


def _undo_impl(adapter: Any, count: int) -> AdapterResult[dict[str, Any]]:
    """Undo the last ``count`` operations in the active model.

    ``IModelDoc2::EditUndo2(Steps)`` is a ``Sub`` - it returns nothing - so a
    quiet call means only that it was made, not that anything was undone.
    SolidWorks accepts an undo with an empty stack without complaint. The
    feature tree is therefore compared before and after, and the payload says
    plainly whether it changed.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        count: Number of operations to undo; values below 1 are clamped.

    Returns:
        AdapterResult[dict[str, Any]]: How many steps were requested and
        whether the feature tree actually changed.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    steps = max(1, int(count))

    def _undo_operation() -> dict[str, Any]:
        before = _feature_count(adapter)

        _, err = adapter._attempt_with_error(
            lambda: adapter.currentModel.EditUndo2(steps)
        )
        if err is not None:
            # Older builds expose only the unsuffixed overload.
            _, legacy_err = adapter._attempt_with_error(
                lambda: adapter.currentModel.EditUndo(steps)
            )
            if legacy_err is not None:
                raise Exception(f"Undo failed: {err} | legacy: {legacy_err}")

        adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)
        after = _feature_count(adapter)

        # None means the count could not be read, which is not evidence that
        # nothing happened - so tree_changed stays None rather than False.
        changed = None if before is None or after is None else before != after
        return {
            "requested_steps": steps,
            "features_before": before,
            "features_after": after,
            # False means the call was accepted and the tree is unchanged -
            # an undo with nothing left to undo. Reported rather than dressed
            # up as a success.
            "tree_changed": changed,
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("undo", _undo_operation),
    )


#: ``swRefPlaneReferenceConstraints_e`` members used by ``InsertRefPlane``.
_REF_PLANE_DISTANCE = 8
_REF_PLANE_ANGLE = 16
_REF_PLANE_COINCIDENT = 4
_REF_PLANE_OPTION_FLIP = 256

#: Plane pairs whose intersection defines each principal axis. ``InsertAxis2``
#: builds an axis from two selected planes, so "x" means the line where the
#: Top and Front planes meet.
_AXIS_PLANE_PAIRS: dict[str, tuple[str, str]] = {
    "x": ("Top Plane", "Front Plane"),
    "y": ("Front Plane", "Right Plane"),
    "z": ("Top Plane", "Right Plane"),
}

#: ``swRefPointType_e`` members used by ``IFeatureManager::InsertReferencePoint``.
_SW_REF_POINT_ALONG_CURVE = 2
_SW_REF_POINT_FACE_CENTER = 4
#: ``swRefPointAlongCurveType_e``.
_SW_REF_POINT_ALONG_CURVE_DISTANCE = 0
_SW_REF_POINT_ALONG_CURVE_PERCENT = 1


def _offset_plane_distance(offset_mm: float, base_flip: bool) -> tuple[float, int]:
    """Resolve an offset-plane Distance constraint to ``(distance_m, flip_bits)``.

    ``IFeatureManager.InsertRefPlane``'s Distance constraint takes a positive
    magnitude; the *side* of the base plane is chosen by the ``OptionFlip``
    bit, not by the sign of the distance. Passing a negative distance does
    not place the plane on the opposite side - SolidWorks clamps it to 0,
    collapsing the new plane onto the base. So a negative ``offset_mm`` must
    be converted to a positive magnitude with the flip bit toggled relative
    to the caller's ``flip`` request (a negative offset plus ``flip=True``
    cancel out).

    Credit: this fix (and the pure-helper extraction for direct unit
    coverage) ports the sign-resolution logic independently found and fixed
    by contributor @pedropaulovc in their fork (commit ``3c091fd``). See
    issue #84.

    Args:
        offset_mm: Signed offset from the base plane, in millimetres.
        base_flip: Whether the caller requested ``flip``.

    Returns:
        tuple[float, int]: A non-negative distance in metres, and the flip
        bits (``_REF_PLANE_OPTION_FLIP`` or 0) to OR into the constraint.
    """
    distance_m = float(offset_mm) / 1000.0
    flip_bits = _REF_PLANE_OPTION_FLIP if base_flip else 0
    if distance_m < 0.0:
        distance_m = -distance_m
        flip_bits ^= _REF_PLANE_OPTION_FLIP
    return distance_m, flip_bits


class _NullCalloutSentinel:
    """Stand-in for ``VARIANT(VT_DISPATCH, None)`` when pywin32 is absent.

    Never passed to a real COM call (if pywin32 isn't importable, no live
    SolidWorks call can happen either), but must still be distinguishable
    from a bare ``None`` so callers can't accidentally regress to passing
    plain ``None`` as ``SelectByID2``'s ``Callout`` argument.
    """

    def __repr__(self) -> str:
        return "<null callout: pywin32 unavailable>"


_NULL_CALLOUT_SENTINEL = _NullCalloutSentinel()


def _null_callout() -> Any:
    """Return a VT_DISPATCH null for ``SelectByID2``'s ``Callout`` parameter.

    A plain Python ``None`` marshals as ``VT_NULL``, which SolidWorks rejects
    with ``DISP_E_TYPEMISMATCH`` - measured as
    ``(-2147352571, 'Type mismatch.', None, 8)``. See runbook item 11.

    Returns:
        Any: A ``VARIANT(VT_DISPATCH, None)``, or a non-``None`` sentinel
        when pywin32 is unavailable (mock/Linux runs, where no real COM call
        will be made anyway, but the value must still never be bare ``None``).
    """
    try:
        import pythoncom
        import win32com.client as _win32com
    except ImportError:
        return _NULL_CALLOUT_SENTINEL
    return _win32com.VARIANT(pythoncom.VT_DISPATCH, None)


def _select_reference_entity(
    adapter: Any, reference: str, mark: int, append: bool
) -> bool:
    """Select a named plane or planar face under a given selection mark.

    Prefers ``FeatureByName`` + ``IFeature::Select2``, which is reliable
    across builds, and falls back to ``SelectByID2`` for planar faces that are
    not named tree features.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        reference: Plane or face name, e.g. ``"Front Plane"`` or ``"Plane1"``.
        mark: Selection mark the SolidWorks call expects for this role.
        append: Add to the current selection rather than replacing it.

    Returns:
        bool: True when the entity was selected.
    """
    if _select_named_feature(adapter, reference, mark, append=append):
        return True

    callout = _null_callout()
    for entity_type in ("PLANE", "FACE"):
        selected = adapter._attempt(
            lambda t=entity_type: adapter.currentModel.Extension.SelectByID2(
                reference, t, 0.0, 0.0, 0.0, append, mark, callout, 0
            ),
            default=False,
        )
        if selected:
            return True
    return False


def _select_face_at_point(adapter: Any, point_mm: list[float], mark: int) -> bool:
    """Select the planar face of the active part at ``point_mm`` under ``mark``.

    The face is found as ``select_face_edges`` finds it (the face whose
    closest point is within 0.01 mm), then selected with ``IEntity.Select4``
    and a ``SelectData`` carrying the mark ``InsertRefPlane`` reads.

    Args:
        adapter: A connected adapter with a part open.
        point_mm: ``[x, y, z]`` on the face, in millimetres.
        mark: Selection mark for this reference.

    Returns:
        bool: True when the face was selected.

    Raises:
        LookupError: When no face lies at the point, or the face isn't flat.
    """
    from .face_selection import FaceEdgeSelector

    selector = FaceEdgeSelector(adapter)
    face = selector.face_at_point(selector.faces(), point_mm)
    if not face.is_planar:
        raise LookupError(
            f"The face at {list(point_mm)} mm is not flat; a plane needs a flat face."
        )
    sel_mgr = adapter.currentModel.SelectionManager
    _flag(adapter, sel_mgr, "CreateSelectData")
    select_data = _attempt(adapter, lambda: sel_mgr.CreateSelectData())
    select_data.Mark = mark
    _flag(adapter, face.handle, "Select4")
    return bool(
        _attempt(adapter, lambda: face.handle.Select4(False, select_data), False)
    )


def reference_plane_refusal(
    reference: str,
    offset: float,
    angle: float,
    axis: str | None,
    face_point: list[float] | None,
) -> str | None:
    """Why a reference-plane request can't be made, or None when it can.

    Shared by the live and mock adapters so both refuse the same requests.

    Args:
        reference: Named reference plane (unused with ``face_point``).
        offset: Offset in mm.
        angle: Angle in degrees.
        axis: Axis to rotate about, for an angle.
        face_point: Point on a flat face to use as the reference.

    Returns:
        str | None: The refusal message, or None.
    """
    if not reference and face_point is None:
        return (
            "create_reference_plane requires a reference plane name or a "
            "face_point on a flat face"
        )
    if angle and not axis:
        return (
            "An angled plane needs an axis to rotate about: pass 'axis' "
            "(e.g. 'Axis1', made with create_axis)."
        )
    if not angle and not offset and face_point is None:
        return (
            "create_reference_plane requires a non-zero offset - a plane "
            "coincident with a named plane is not useful"
        )
    return None


def _create_reference_plane_impl(
    adapter: Any,
    reference: str,
    offset: float,
    angle: float,
    flip: bool,
    axis: str | None = None,
    face_point: list[float] | None = None,
) -> AdapterResult[dict[str, Any]]:
    """Create a reference plane offset from, angled to, or on a plane or face.

    Wraps ``IFeatureManager::InsertRefPlane(FirstConstraint,
    FirstConstraintAngleOrDistance, Second, value, Third, value)``. The
    reference (a named plane, or the flat face at ``face_point``) is selected
    under **mark 0**; for an angled plane, ``axis`` is selected under
    **mark 1** with the Coincident constraint, which is the second reference
    an angled plane needs (an angle constraint on one plane alone adds
    nothing, measured on SW 2025).

    ``create_sketch`` accepts a plane by its tree name, so the name returned
    here can be passed straight to it - verified live: a plane 76.2 mm off
    the Front Plane came back as ``"Plane1"``, and a circle sketched on it
    extruded to exactly the expected volume.

    Args:
        adapter: A connected ``PyWin32Adapter`` with a valid ``currentModel``.
        reference: Name of the reference plane; ignored when ``face_point``
            is given.
        offset: Offset distance in **millimetres**, converted to metres.
        angle: Angle in **degrees** about ``axis``; used instead of ``offset``
            when non-zero.
        flip: Reverse the offset or angle direction.
        axis: Named axis to rotate about (e.g. ``"Axis1"``); required with
            ``angle``.
        face_point: ``[x, y, z]`` mm on a flat face to use as the reference;
            with a zero offset the plane lies on the face.

    Returns:
        AdapterResult[dict[str, Any]]: The new plane's name and the parameters
        used. ``ERROR`` when there is no model, a reference cannot be
        selected, or no plane was added to the tree.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.

    Example::

        plane = await adapter.create_reference_plane("Top Plane", angle=40, axis="Axis1")
        await adapter.create_sketch(plane.data["name"])
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    refusal = reference_plane_refusal(reference, offset, angle, axis, face_point)
    if refusal is not None:
        return AdapterResult(status=AdapterResultStatus.ERROR, error=refusal)

    described = (
        f"the face at {list(face_point)} mm" if face_point is not None else reference
    )

    def _plane_operation() -> dict[str, Any]:
        before = _feature_count(adapter)
        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )

        if face_point is not None:
            if not _select_face_at_point(adapter, face_point, 0):
                raise Exception(f"Failed to select {described}.")
        elif not _select_reference_entity(adapter, reference, 0, append=False):
            raise Exception(
                f"Failed to select reference plane/face: {reference}. "
                "Use an existing plane name (e.g. 'Front Plane'), or face_point "
                "for a face."
            )

        if angle:
            if not _select_named_feature(adapter, str(axis), 1, append=True):
                raise Exception(
                    f"Failed to select axis '{axis}'. Use an axis in the tree, "
                    "e.g. one made with create_axis."
                )
            first = _REF_PLANE_ANGLE | (_REF_PLANE_OPTION_FLIP if flip else 0)
            value = math.radians(float(angle))
            second = _REF_PLANE_COINCIDENT
        elif offset:
            value, flip_bits = _offset_plane_distance(offset, flip)
            first = _REF_PLANE_DISTANCE | flip_bits
            second = 0
        else:
            first, value, second = _REF_PLANE_COINCIDENT, 0.0, 0

        feature_manager = sw_type_info.flagged(
            adapter.currentModel.FeatureManager, "IFeatureManager"
        )
        plane = adapter._attempt(
            lambda: feature_manager.InsertRefPlane(first, value, second, 0.0, 0, 0.0),
            default=None,
        )

        after = _feature_count(adapter)
        if before is not None and after is not None and after <= before:
            raise Exception(
                f"No reference plane was added from {described} - the "
                f"feature tree still has {after} feature(s)."
            )
        if plane is None:
            raise Exception(f"InsertRefPlane returned nothing for {described}")

        name = adapter._attempt(
            lambda: adapter._get_attr_or_call(plane, "Name"), default=None
        )
        if not name:
            # No invented fallback: a caller needs the real name to sketch on
            # the plane, and a made-up one fails later and further away.
            raise Exception(
                "The reference plane was created but its name could not be "
                "read, so it cannot be referenced by create_sketch."
            )

        # Where a sketch on it points, so its x and y needn't be guessed.
        from .reference_geometry import frame_of_named_plane

        frame = frame_of_named_plane(adapter, str(name))
        return {
            "name": str(name),
            "reference": reference if face_point is None else None,
            "face_point": list(face_point) if face_point is not None else None,
            "offset": offset or None,
            "angle": angle or None,
            "axis": axis if angle else None,
            "flip": flip,
            "axes": frame.describe() if frame is not None else None,
            "features_before": before,
            "features_after": after,
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("create_reference_plane", _plane_operation),
    )


def _create_axis_impl(adapter: Any, reference: str) -> AdapterResult[dict[str, Any]]:
    """Create a reference axis along a principal direction.

    Wraps ``IModelDoc2::InsertAxis2(AutoSize)`` - note the interface: it is on
    ``IModelDoc2``, **not** ``IFeatureManager``. It builds an axis from two
    selected planes, so an axis is requested by naming the direction and the
    matching plane pair is selected here.

    ``InsertAxis2`` returns a plain boolean rather than the axis, so success is
    confirmed by the feature count rising.

    Args:
        adapter: A connected ``PyWin32Adapter`` with a valid ``currentModel``.
        reference: ``"x"``, ``"y"`` or ``"z"``.

    Returns:
        AdapterResult[dict[str, Any]]: The planes used and how the tree
        changed. ``ERROR`` for an unknown direction or when no axis appeared.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    key = str(reference or "").strip().lower().lstrip("+-")
    if key not in _AXIS_PLANE_PAIRS:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"Unknown axis reference '{reference}'. "
                f"Use one of: {', '.join(sorted(_AXIS_PLANE_PAIRS))}."
            ),
        )

    plane_a, plane_b = _AXIS_PLANE_PAIRS[key]

    def _axis_operation() -> dict[str, Any]:
        before = _feature_count(adapter)
        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )

        for index, plane in enumerate((plane_a, plane_b)):
            if not _select_reference_entity(adapter, plane, 0, append=index > 0):
                raise Exception(f"Failed to select '{plane}' for the axis")

        adapter._attempt(lambda: adapter.currentModel.InsertAxis2(True), default=None)

        after = _feature_count(adapter)
        if before is None or after is None:
            raise Exception(
                "The feature count could not be read, so whether an axis was "
                "created is unknown."
            )
        if after <= before:
            raise Exception(
                f"No reference axis was created from {plane_a} + {plane_b}. "
                "InsertAxis2 reports only a boolean and the feature tree is "
                "unchanged."
            )

        # The new axis is the last feature; its name is what create_reference_plane's
        # `axis` takes. None if it can't be read, never invented.
        newest = adapter._attempt(
            lambda: adapter.currentModel.FeatureByPositionReverse(0), default=None
        )
        name = adapter._attempt(lambda: newest.Name, default=None) if newest else None
        return {
            "name": str(name) if name else None,
            "reference": key,
            "planes": [plane_a, plane_b],
            "features_before": before,
            "features_after": after,
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("create_axis", _axis_operation),
    )


def _create_reference_point_impl(
    adapter: Any,
    mode: str,
    x: float,
    y: float,
    z: float,
    distance: float | None,
    percent: float | None,
) -> AdapterResult[dict[str, Any]]:
    """Create a reference point on the active part.

    Two modes:

    * ``"along_curve"`` - selects the edge under the millimetre coordinate
      ``(x, y, z)`` and places a point ``distance`` mm, or ``percent``
      (0-100) of the edge length, from the edge start.
    * ``"face_center"`` - selects the face under ``(x, y, z)`` and places a
      point at its centroid.

    Coordinate selection uses ``IModelDocExtension::SelectByID2``; per this
    repo's runbook a ``ForceRebuild3`` is issued first so freshly created
    edges are tessellated, and the ``Callout`` argument is passed an explicit
    ``VT_DISPATCH`` null. ``InsertReferencePoint`` returns a Feature whether
    or not it produced anything, so the feature count is compared before and
    after.

    Args:
        adapter: A connected adapter with a valid ``currentModel``.
        mode: ``"along_curve"`` or ``"face_center"``.
        x: X of a point on the target edge/face, in millimetres.
        y: Y of a point on the target edge/face, in millimetres.
        z: Z of a point on the target edge/face, in millimetres.
        distance: For ``along_curve``, offset from the edge start in mm.
        percent: For ``along_curve``, position as 0-100 of the edge length.
            Exactly one of ``distance`` / ``percent`` is required.

    Returns:
        AdapterResult[dict[str, Any]]: The mode, the coordinate and resolved
        parameter, and how the feature tree changed. ``ERROR`` for an unknown
        mode, a bad distance/percent combination, a failed selection, or when
        no new feature appeared.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    key = str(mode or "").strip().lower()
    if key not in ("along_curve", "face_center"):
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=f"Unknown mode {mode!r}. Use 'along_curve' or 'face_center'.",
        )

    along_type = 0
    along_value = 0.0
    if key == "along_curve":
        if (distance is None) == (percent is None):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="along_curve needs exactly one of distance or percent",
            )
        if distance is not None:
            if float(distance) <= 0.0:
                return AdapterResult(
                    status=AdapterResultStatus.ERROR,
                    error="distance must be positive",
                )
            along_type = _SW_REF_POINT_ALONG_CURVE_DISTANCE
            along_value = float(distance) / 1000.0
        else:
            if not 0.0 < float(percent) < 100.0:
                return AdapterResult(
                    status=AdapterResultStatus.ERROR,
                    error="percent must be between 0 and 100 (exclusive)",
                )
            along_type = _SW_REF_POINT_ALONG_CURVE_PERCENT
            along_value = float(percent) / 100.0

    def _point_operation() -> dict[str, Any]:
        model = adapter.currentModel
        before = _feature_count(adapter)
        adapter._attempt(lambda: model.ForceRebuild3(True), default=None)
        adapter._attempt(lambda: model.ClearSelection2(True), default=None)

        entity_type = "EDGE" if key == "along_curve" else "FACE"
        callout = _null_callout()
        selected = adapter._attempt(
            lambda: model.Extension.SelectByID2(
                "",
                entity_type,
                float(x) / 1000.0,
                float(y) / 1000.0,
                float(z) / 1000.0,
                False,
                0,
                callout,
                0,
            ),
            default=False,
        )
        if not selected:
            raise Exception(
                f"No {entity_type.lower()} found at ({x}, {y}, {z}) mm - the "
                "coordinate must lie on the target entity."
            )

        manager = sw_type_info.flagged(
            adapter._attempt(lambda: model.FeatureManager, default=None),
            "IFeatureManager",
        )
        if manager is None:
            raise Exception("Part has no FeatureManager")

        if key == "along_curve":
            adapter._attempt(
                lambda: manager.InsertReferencePoint(
                    _SW_REF_POINT_ALONG_CURVE, along_type, along_value, 1
                ),
                default=None,
            )
        else:
            adapter._attempt(
                lambda: manager.InsertReferencePoint(
                    _SW_REF_POINT_FACE_CENTER, 0, 0.0, 1
                ),
                default=None,
            )

        adapter._attempt(lambda: model.EditRebuild3(), default=None)
        after = _feature_count(adapter)
        if before is None or after is None:
            raise Exception(
                "The feature count could not be read, so whether a reference "
                "point was created is unknown."
            )
        if after <= before:
            raise Exception(
                "InsertReferencePoint added no feature - the selected entity "
                "may not support a reference point in this mode."
            )
        return {
            "mode": key,
            "at_mm": [x, y, z],
            "distance_mm": distance if key == "along_curve" else None,
            "percent": percent if key == "along_curve" else None,
            "features_before": before,
            "features_after": after,
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("create_reference_point", _point_operation),
    )


#: Selection marks ``InsertMirrorFeature`` expects, per the SolidWorks API
#: reference: features 1, faces 128, bodies 256, and the mirror plane 2.
#: Wrong marks and the call reports a feature while mirroring nothing.
_MIRROR_MARK_FEATURES = 1
_MIRROR_MARK_BODIES = 256
_MIRROR_MARK_PLANE = 2


def _mirror_feature_impl(
    adapter: Any,
    features: list[str],
    mirror_plane: str,
    merge: bool,
    mirror_bodies: bool,
) -> AdapterResult[dict[str, Any]]:
    """Select the sources and the plane, then call InsertMirrorFeature.

    Wraps ``IFeatureManager::InsertMirrorFeature(BMirrorBody,
    BGeometryPattern, BMerge, BKnit)``. There is no ``...2`` overload of this
    call. Everything it acts on must be pre-selected under the right mark, so
    the marks are the whole game - see ``_MIRROR_MARK_*``.

    What the new mirror built (its faces and error code,
    :func:`built_check.facts`) is read here, and judged by the caller. Of
    features (not bodies), one that a listed pattern or mirror repeats
    already is left out first (:mod:`.pattern_seeds`).

    Args:
        adapter: A connected ``PyWin32Adapter`` with a valid ``currentModel``.
        features: Body or feature names to mirror.
        mirror_plane: Plane name to mirror about.
        merge: Merge the result with the original.
        mirror_bodies: Select and mirror whole bodies rather than features.

    Returns:
        AdapterResult[dict[str, Any]]: The mirror feature's name and inputs:
        ``mirrored`` is what was selected, and ``left_out`` (when any was)
        each ``feature`` left out with the ``patterned_by`` that repeats it;
        then :func:`built_check.facts`.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    names = [n for n in (features or []) if n]
    if not names:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="mirror_feature requires at least one body or feature name",
        )
    if not mirror_plane:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="mirror_feature requires a mirror plane name",
        )

    source_mark = _MIRROR_MARK_BODIES if mirror_bodies else _MIRROR_MARK_FEATURES
    entity_type = "SOLIDBODY" if mirror_bodies else None

    def _select_sources(used: list[str]) -> None:
        """Select ``used`` and the plane under their marks, replacing the selection."""
        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )
        callout = _null_callout()

        for index, name in enumerate(used):
            append = index > 0
            selected = False
            if entity_type is not None:
                selected = bool(
                    adapter._attempt(
                        lambda n=name, a=append: (
                            adapter.currentModel.Extension.SelectByID2(
                                n,
                                entity_type,
                                0.0,
                                0.0,
                                0.0,
                                a,
                                source_mark,
                                callout,
                                0,
                            )
                        ),
                        default=False,
                    )
                )
            if not selected:
                selected = _select_named_feature(
                    adapter, name, source_mark, append=append
                )
            if not selected:
                kind = "body" if mirror_bodies else "feature"
                raise Exception(f"Failed to select {kind} to mirror: {name}")

        if not _select_reference_entity(
            adapter, mirror_plane, _MIRROR_MARK_PLANE, append=True
        ):
            raise Exception(f"Failed to select mirror plane: {mirror_plane}")

    def _mirror_operation() -> dict[str, Any]:
        seeds = no_plan(names) if mirror_bodies else plan_for(adapter, names)
        feature_manager = sw_type_info.flagged(
            adapter.currentModel.FeatureManager, "IFeatureManager"
        )
        feature: Any = None
        used = names
        for used in seeds.attempts():
            _select_sources(used)
            feature = adapter._attempt(
                lambda: feature_manager.InsertMirrorFeature(
                    bool(mirror_bodies),  # BMirrorBody
                    False,  # BGeometryPattern - solve the whole feature
                    bool(merge),  # BMerge
                    False,  # BKnit
                ),
                default=None,
            )
            if feature is not None:
                break
        if feature is None:
            raise Exception(
                f"InsertMirrorFeature returned nothing (sources={used}, "
                f"plane={mirror_plane})." + seeds.refusal(used)
            )

        name = adapter._attempt(
            lambda: adapter._get_attr_or_call(feature, "Name"), default=None
        )
        return {
            # No invented fallback: an unreadable name is reported as None
            # rather than as the literal "Mirror", which would not resolve.
            "name": str(name) if name else None,
            "mirrored": used,
            **seeds.left_out_field(used),
            "mirror_plane": mirror_plane,
            "merge": bool(merge),
            "mirror_bodies": bool(mirror_bodies),
            **built_check.facts(adapter, feature),
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("mirror_feature", _mirror_operation),
    )


#: Selection marks ``FeatureCircularPattern5`` expects, per the SolidWorks API
#: reference: the direction axis is mark 1 and the features to pattern are
#: mark 4. These differ from the mirror marks - reusing those silently
#: produces a feature that patterns nothing.
_PATTERN_MARK_AXIS = 1
_PATTERN_MARK_FEATURES = 4


def _pattern_circular_impl(
    adapter: Any,
    features: list[str],
    axis: str,
    count: int,
    angle: float,
    equal_spacing: bool,
    reverse_direction: bool = False,
) -> AdapterResult[dict[str, Any]]:
    """Select the axis and features, then call FeatureCircularPattern5.

    This build exposes FeatureCircularPattern through ...5; v5 is used, with
    the 14 arguments it declares. ``DName`` is a direction *name string*, so
    the axis is both selected under mark 1 and named in the call.

    ``Spacing`` is the total angle when ``EqualSpacing`` is true and the
    angle between neighbouring instances when it is false (SolidWorks API
    help, ``IFeatureManager::FeatureCircularPattern5``); ``FlipDirection``
    patterns the other way round the axis.

    What the new pattern built (its faces and error code,
    :func:`built_check.facts`) is read here, and judged by the caller. A
    listed feature that a listed pattern or mirror repeats already is left
    out first (:mod:`.pattern_seeds`).

    Args:
        adapter: A connected ``PyWin32Adapter`` with a valid ``currentModel``.
        features: Feature names to pattern.
        axis: Axis name to rotate about.
        count: Total instances including the original.
        angle: Degrees: the total with ``equal_spacing``, else the step.
        equal_spacing: Whether ``angle`` is the total or the step.
        reverse_direction: Pattern the other way round the axis.

    Returns:
        AdapterResult[dict[str, Any]]: The pattern's name and inputs:
        ``patterned`` is what was selected, and ``left_out`` (when any was)
        each ``feature`` left out with the ``patterned_by`` that repeats it;
        then :func:`built_check.facts`.

    Raises:
        Exception: Propagated through ``_handle_com_operation``.
    """
    if not adapter.currentModel:
        return AdapterResult(status=AdapterResultStatus.ERROR, error="No active model")

    names = [n for n in (features or []) if n]
    if not names:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="pattern_circular requires at least one feature name",
        )
    if not axis:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="pattern_circular requires an axis name to rotate about",
        )
    if int(count) < 2:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"pattern_circular needs a count of at least 2 (got {count}); "
                "a pattern of one is just the original feature"
            ),
        )

    def _select_axis_and_features(used: list[str]) -> None:
        """Select the axis and ``used`` under their marks, replacing the selection."""
        adapter._attempt(
            lambda: adapter.currentModel.ClearSelection2(True), default=None
        )
        callout = _null_callout()

        axis_selected = bool(
            adapter._attempt(
                lambda: adapter.currentModel.Extension.SelectByID2(
                    axis, "AXIS", 0.0, 0.0, 0.0, False, _PATTERN_MARK_AXIS, callout, 0
                ),
                default=False,
            )
        )
        if not axis_selected:
            raise Exception(
                f"Failed to select axis '{axis}'. Create one with create_axis "
                "first, and pass the name it returns."
            )

        for name in used:
            selected = bool(
                adapter._attempt(
                    lambda n=name: adapter.currentModel.Extension.SelectByID2(
                        n,
                        "BODYFEATURE",
                        0.0,
                        0.0,
                        0.0,
                        True,
                        _PATTERN_MARK_FEATURES,
                        callout,
                        0,
                    ),
                    default=False,
                )
            )
            if not selected:
                selected = _select_named_feature(
                    adapter, name, _PATTERN_MARK_FEATURES, append=True
                )
            if not selected:
                raise Exception(f"Failed to select feature to pattern: {name}")

    def _pattern_operation() -> dict[str, Any]:
        import math

        seeds = plan_for(adapter, names)
        feature_manager = sw_type_info.flagged(
            adapter.currentModel.FeatureManager, "IFeatureManager"
        )
        feature: Any = None
        used = names
        for used in seeds.attempts():
            _select_axis_and_features(used)
            feature = adapter._attempt(
                lambda: feature_manager.FeatureCircularPattern5(
                    int(count),  # Number
                    math.radians(float(angle)),  # Spacing (radians)
                    bool(reverse_direction),  # FlipDirection
                    axis,  # DName
                    False,  # GeometryPattern
                    bool(equal_spacing),  # EqualSpacing
                    False,  # VaryInstance
                    False,  # SyncSubAssemblies
                    False,  # BDir2
                    False,  # BSymmetric
                    0,  # Number2
                    0.0,  # Spacing2
                    "",  # DName2
                    False,  # EqualSpacing2
                ),
                default=None,
            )
            if feature is not None:
                break
        if feature is None:
            raise Exception(
                f"FeatureCircularPattern5 returned nothing (features={used}, "
                f"axis={axis})." + seeds.refusal(used)
            )

        pattern_name = adapter._attempt(
            lambda: adapter._get_attr_or_call(feature, "Name"), default=None
        )
        return {
            "name": str(pattern_name) if pattern_name else None,
            "patterned": used,
            **seeds.left_out_field(used),
            "axis": axis,
            "count": int(count),
            "angle": float(angle),
            "equal_spacing": bool(equal_spacing),
            "reverse_direction": bool(reverse_direction),
            **built_check.facts(adapter, feature),
        }

    return cast(
        AdapterResult[dict[str, Any]],
        adapter._handle_com_operation("pattern_circular", _pattern_operation),
    )
