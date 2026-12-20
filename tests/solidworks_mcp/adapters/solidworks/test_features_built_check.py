"""``pattern_circular``, ``mirror_feature`` and ``add_fillet`` judge what was built.

MMPLA_Base_v38 (2026-12-15): rings of 6 to 24 cut wells 0.5 mm across, on a
part of about 27,000 mm³, changed its volume by less than the 0.01 % that
``pattern_circular`` took for "nothing", so every correct ring failed and
stopped its workflow. Now SolidWorks' error code on the new feature decides,
then any change the summary can show, then (the volume unread) the feature's
faces; the part is read with the summary (no rebuild), not
``get_mass_properties``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import features
from solidworks_mcp.adapters.solidworks.summary_reuse import reusing_summaries

from .fake_pattern_part import FakePatternPart
from .test_features import _build_adapter

#: MMPLA_Base_v38's volume, and after a ring of 24 wells 0.5 mm across and
#: 0.3 mm deep (23 new wells of 0.059 mm³: 0.005 % of the part).
_PART_MM3 = 27000.0
_RING_MM3 = 26998.6452


def _summary(volume: float | None) -> AdapterResult[dict[str, Any]]:
    """A part's geometry summary, as ``get_model_geometry_summary`` reads it."""
    return AdapterResult(
        status=AdapterResultStatus.SUCCESS,
        data={
            "document_type": "part",
            "volume_mm3": volume,
            "solid_body_count": 1,
            "bounding_box_method": "extreme_points",
            "bounding_box_mm": None,
        },
    )


def _part(faces_made: int | None) -> FakePatternPart:
    """A plate with a well cut and a reference axis; made features hold ``faces_made``."""
    part = FakePatternPart().add("Well_Axis", "RefAxis").add("Well")
    part.faces_made = faces_made
    return part


def _adapter(monkeypatch, part: FakePatternPart, *volumes: float | None) -> Any:
    adapter = _build_adapter(monkeypatch)
    adapter.currentModel = part
    adapter.get_mass_properties = AsyncMock()
    adapter.get_model_geometry_summary = AsyncMock(
        side_effect=[_summary(v) for v in volumes]
    )
    return adapter


async def _ring(adapter: Any) -> AdapterResult[dict[str, Any]]:
    return await adapter.pattern_circular(["Well"], "Well_Axis", 24)


async def _mirror(adapter: Any) -> AdapterResult[dict[str, Any]]:
    return await adapter.mirror_feature(["Well"], "Right Plane", True, False)


# ---- a small seed on a big part --------------------------------------------------


@pytest.mark.asyncio
async def test_a_ring_of_small_wells_on_a_big_part_succeeds(monkeypatch) -> None:
    """The field report's ring: 1.35 mm³ off 27,000 mm³ was "no geometry"."""
    adapter = _adapter(monkeypatch, _part(48), _PART_MM3, _RING_MM3)

    result = await _ring(adapter)

    assert result.is_success, result.error
    assert result.data["name"] == "CirPattern1"
    assert result.data["faces_made"] == 48
    assert result.data["volume_change"] == pytest.approx(-1.3548)
    assert "rebuild_issue" not in result.data
    adapter.get_mass_properties.assert_not_awaited()  # no rebuild, twice a call


@pytest.mark.asyncio
async def test_a_mirrored_well_on_a_big_part_succeeds(monkeypatch) -> None:
    """0.059 mm³ is far under the 0.1 % (27 mm³) the mirror took for nothing."""
    adapter = _adapter(monkeypatch, _part(2), _PART_MM3, _PART_MM3 - 0.0589)

    result = await _mirror(adapter)

    assert result.is_success, result.error
    assert result.data["faces_made"] == 2
    assert result.data["volume_change"] == pytest.approx(-0.0589)


@pytest.mark.parametrize("faces", [None, 0])
@pytest.mark.asyncio
async def test_any_volume_change_succeeds_whatever_the_faces_say(
    monkeypatch, faces: int | None
) -> None:
    """GetFaceCount on a pattern isn't proven live; a change the summary shows is."""
    adapter = _adapter(monkeypatch, _part(faces), _PART_MM3, _RING_MM3)

    result = await _ring(adapter)

    assert result.is_success, result.error
    assert result.data["faces_made"] == faces
    assert result.data["volume_ratio"] == pytest.approx(_RING_MM3 / _PART_MM3)


# ---- a pattern or mirror that made nothing ---------------------------------------


@pytest.mark.asyncio
async def test_a_ring_that_made_nothing_still_errors(monkeypatch) -> None:
    """No instance reached the body: no face, and the volume stayed."""
    adapter = _adapter(monkeypatch, _part(0), _PART_MM3, _PART_MM3)

    result = await _ring(adapter)

    assert result.is_error
    assert result.error == (
        "The circular pattern produced no geometry: SolidWorks made CirPattern1, "
        "but it holds no faces and the part's volume stayed at 27000.0000 mm3. "
        "Check that 'Well_Axis' is a real axis in the tree and that the "
        "instances land on the parent body. CirPattern1 is still in the tree: "
        "delete_feature or undo removes it."
    )
    adapter.get_mass_properties.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_mirror_that_made_nothing_still_errors(monkeypatch) -> None:
    adapter = _adapter(monkeypatch, _part(0), _PART_MM3, _PART_MM3)

    result = await _mirror(adapter)

    assert result.is_error
    assert result.error.startswith(
        "The mirror produced no new geometry: SolidWorks made Mirror1, but it "
        "holds no faces and the part's volume stayed at 27000.0000 mm3. With "
        "mirror_bodies=False"
    )


@pytest.mark.asyncio
async def test_a_suppressed_pattern_says_so(monkeypatch) -> None:
    part = _part(0)
    part.suppressed = True
    adapter = _adapter(monkeypatch, part, _PART_MM3, _PART_MM3)

    result = await _ring(adapter)

    assert "holds no faces (it is suppressed) and" in (result.error or "")


@pytest.mark.asyncio
async def test_faces_with_an_unchanged_volume_still_error(monkeypatch) -> None:
    """Instances on geometry already there (or a face count that is wrong)."""
    adapter = _adapter(monkeypatch, _part(48), _PART_MM3, _PART_MM3)

    result = await _ring(adapter)

    assert result.is_error
    assert "it holds 48 faces, but the part's volume stayed at 27000.0000 mm3: " in (
        result.error or ""
    )


@pytest.mark.asyncio
async def test_a_pattern_solidworks_failed_errors_even_with_faces(monkeypatch) -> None:
    part = _part(12)
    part.error = (71, False)
    adapter = _adapter(monkeypatch, part, _PART_MM3)

    result = await _ring(adapter)

    assert result.is_error
    assert result.error.startswith(
        "The circular pattern failed to rebuild: SolidWorks made CirPattern1 but "
        "flags it swFeatureErrorCutNotIntersectModel."
    )
    # A failed pattern needs no read after it.
    adapter.get_model_geometry_summary.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_warning_is_passed_on(monkeypatch) -> None:
    part = _part(40)
    part.error = (1, True)
    adapter = _adapter(monkeypatch, part, _PART_MM3, _RING_MM3)

    result = await _ring(adapter)

    assert result.is_success, result.error
    assert result.data["rebuild_issue"] == {
        "code": 1,
        "code_name": "swFeatureErrorUnknown",
        "severity": "warning",
    }


@pytest.mark.asyncio
async def test_unread_faces_and_an_unchanged_volume_errors(monkeypatch) -> None:
    adapter = _adapter(monkeypatch, _part(None), _PART_MM3, _PART_MM3)

    result = await _ring(adapter)

    assert result.error.startswith(
        "The circular pattern produced no geometry: SolidWorks made CirPattern1, "
        "but the part's volume stayed at 27000.0000 mm3."
    )


@pytest.mark.asyncio
async def test_no_face_and_an_unread_part_errors(monkeypatch) -> None:
    adapter = _adapter(monkeypatch, _part(0), None)

    result = await _ring(adapter)

    assert result.error.startswith(
        "The circular pattern produced no geometry: SolidWorks made CirPattern1, "
        "but it holds no faces. Check"
    )
    adapter.get_model_geometry_summary.assert_awaited_once()


@pytest.mark.asyncio
async def test_nothing_read_at_all_is_unknown(monkeypatch) -> None:
    adapter = _adapter(monkeypatch, _part(None), None)

    result = await _mirror(adapter)

    assert result.error == (
        "The mirror call returned a feature, but its faces could not be counted "
        "and the volume could not be read before and after, so whether any "
        "geometry was produced is unknown."
    )
    adapter.get_model_geometry_summary.assert_awaited_once()


@pytest.mark.asyncio
async def test_faces_alone_succeed_when_the_part_does_not_read(monkeypatch) -> None:
    adapter = _adapter(monkeypatch, _part(48), None)

    result = await _ring(adapter)

    assert result.is_success, result.error
    assert result.data["volume_before"] is None
    assert result.data["volume_change"] is None
    adapter.get_model_geometry_summary.assert_awaited_once()


# ---- speed ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_in_a_workflow_a_pattern_reads_the_part_once(monkeypatch) -> None:
    """The read before is the last feature's read after; the read after is kept."""
    adapter = _adapter(monkeypatch, _part(48), _RING_MM3)

    with reusing_summaries() as reuse:
        reuse.kept = _summary(_PART_MM3)
        reuse.start_step(offer=True)
        result = await _ring(adapter)
        reuse.finish_step(keeps_solids=False, valid=result.is_success)

    assert result.data["volume_change"] == pytest.approx(-1.3548)
    adapter.get_model_geometry_summary.assert_awaited_once()
    assert reuse.kept is not None and reuse.kept.data["volume_mm3"] == _RING_MM3


# ---- add_fillet --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_small_fillet_on_a_big_part_changed_something(monkeypatch) -> None:
    """0.04 mm³ off 1,000,000 mm³ was under the 1e-7 share once taken for nothing."""
    adapter = _build_adapter(monkeypatch)
    adapter.get_model_geometry_summary = AsyncMock(
        side_effect=[_summary(1_000_000.0), _summary(999_999.96)]
    )
    made = features.SolidWorksFeature(
        name="Fillet", type="Fillet", id="", parameters={}, properties={}
    )
    monkeypatch.setattr(
        features,
        "_add_fillet_impl",
        lambda *_a: AdapterResult(status=AdapterResultStatus.SUCCESS, data=made),
    )

    result = await adapter.add_fillet(0.2, ["0,0,0"])

    assert result.is_success, result.error
    assert result.data.properties["volume_after"] == 999_999.96
