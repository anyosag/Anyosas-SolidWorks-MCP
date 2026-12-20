"""What a new pattern or mirror built (``built_check``).

MMPLA_Base_v38 (2026-12-15): rings of 0.5 mm wells changed a 27,000 mm³ part
by less than the 0.01 % ``pattern_circular`` took for nothing. Now SolidWorks'
error code decides first, then any change the summary can show, and the
feature's faces when the volume doesn't read.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import built_check


class _Adapter:
    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:  # noqa: BLE001
            return default


class _Feature:
    """A feature just made: its faces, its error code, whether it is suppressed."""

    def __init__(
        self,
        faces: Any = 12,
        code: Any = 0,
        warning: bool = False,
        suppressed: Any = False,
    ) -> None:
        self.faces, self.code, self.warning = faces, code, warning
        self.suppressed = suppressed
        self.reads: list[str] = []

    def GetFaceCount(self) -> Any:  # noqa: N802 - COM name
        self.reads.append("GetFaceCount")
        return self.faces

    def GetErrorCode2(self, is_warning: Any) -> Any:  # noqa: N802 - COM name
        self.reads.append("GetErrorCode2")
        is_warning.value = self.warning
        return self.code

    def IsSuppressed(self) -> Any:  # noqa: N802 - COM name
        self.reads.append("IsSuppressed")
        return self.suppressed


_RING = built_check.Wording(
    what="circular pattern",
    nothing="The circular pattern produced no geometry",
    advice="Check the axis.",
    unknown="whether any instances were created",
)


def _issue(severity: str, code: int = 1) -> dict[str, Any]:
    return {
        "code": code,
        "code_name": "swFeatureErrorUnknown",
        "severity": severity,
    }


# ---- facts -----------------------------------------------------------------------


def test_a_feature_that_built_gives_its_faces_and_nothing_else() -> None:
    ring = _Feature(faces=48)

    assert built_check.facts(_Adapter(), ring) == {"faces_made": 48}
    assert ring.reads == ["GetFaceCount", "GetErrorCode2"]


@pytest.mark.parametrize(
    "feature",
    [SimpleNamespace(Name="P1"), _Feature(faces=True), _Feature(faces="12")],
)
def test_faces_that_do_not_read_as_a_count_are_none(feature: Any) -> None:
    assert built_check.facts(_Adapter(), feature) == {"faces_made": None}


@pytest.mark.parametrize(("warning", "severity"), [(False, "error"), (True, "warning")])
def test_a_flagged_feature_says_what_and_how_badly(
    warning: bool, severity: str
) -> None:
    found = built_check.facts(_Adapter(), _Feature(faces=6, code=71, warning=warning))

    assert found["rebuild_issue"] == {
        "code": 71,
        "code_name": "swFeatureErrorCutNotIntersectModel",
        "severity": severity,
    }


def test_a_feature_without_faces_says_whether_it_is_suppressed() -> None:
    assert built_check.facts(_Adapter(), _Feature(faces=0, suppressed=True)) == {
        "faces_made": 0,
        "suppressed": True,
    }
    assert built_check.facts(_Adapter(), _Feature(faces=0)) == {"faces_made": 0}


# ---- the volume ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "unchanged"),
    [
        (27000.0, 27000.0, True),
        (27000.0, 27000.00004, True),  # under the summary's 0.0001 mm³
        (27000.0, 26998.6452, False),  # a ring of 24 wells: 0.005 % of the part
        (27000.0, 26999.9999, False),
        (1_000_000.0, 1_000_000.0001, False),
    ],
)
def test_only_a_change_the_summary_cannot_show_is_no_change(
    before: float, after: float, unchanged: bool
) -> None:
    assert built_check.volume_unchanged(before, after) is unchanged


# ---- refusal: the error code, then the volume, then the faces ------------------------


@pytest.mark.parametrize("faces", [48, 0, None])
def test_any_volume_change_is_something_built(faces: int | None) -> None:
    """However small: a face count that disagrees doesn't overrule it."""
    data = {"name": "P1", "faces_made": faces}

    assert built_check.refusal(data, 27000.0, 26998.6452, _RING) is None


def test_a_warning_is_no_failure() -> None:
    data = {"name": "P1", "faces_made": 48, "rebuild_issue": _issue("warning")}

    assert not built_check.failed(data)
    assert built_check.refusal(data, 27000.0, 26998.6452, _RING) is None


def test_an_error_is_a_failed_rebuild_whatever_the_volume_says() -> None:
    data = {"name": "P2", "faces_made": 4, "rebuild_issue": _issue("error")}

    assert built_check.failed(data)
    assert built_check.refusal(data, 27000.0, 26998.6452, _RING) == (
        "The circular pattern failed to rebuild: SolidWorks made P2 but flags it "
        "swFeatureErrorUnknown. Check the axis. P2 is still in the tree: "
        "delete_feature or undo removes it."
    )


@pytest.mark.parametrize(
    ("data", "said"),
    [
        (
            {"name": "CirPattern3", "faces_made": 0},
            ", but it holds no faces and the part's volume stayed at 27000.0000 mm3.",
        ),
        (
            {"name": "CirPattern3", "faces_made": 0, "suppressed": True},
            ", but it holds no faces (it is suppressed) and the part's volume "
            "stayed at 27000.0000 mm3.",
        ),
        (
            {"name": "CirPattern3", "faces_made": None},
            ", but the part's volume stayed at 27000.0000 mm3.",
        ),
        (
            {"name": "CirPattern3", "faces_made": 48},
            " and it holds 48 faces, but the part's volume stayed at 27000.0000 "
            "mm3: they may repeat geometry the part already has.",
        ),
    ],
)
def test_an_unchanged_volume_is_nothing_built(data: dict[str, Any], said: str) -> None:
    assert built_check.refusal(data, 27000.0, 27000.0, _RING) == (
        "The circular pattern produced no geometry: SolidWorks made CirPattern3"
        f"{said} Check the axis. CirPattern3 is still in the tree: "
        "delete_feature or undo removes it."
    )


@pytest.mark.parametrize(("before", "after"), [(None, 1.0), (1.0, None), (None, None)])
def test_the_faces_decide_when_the_volume_does_not_read(
    before: float | None, after: float | None
) -> None:
    built = {"name": "P1", "faces_made": 48}
    empty = {"name": "P1", "faces_made": 0, "rebuild_issue": _issue("warning")}

    assert built_check.refusal(built, before, after, _RING) is None
    assert built_check.refusal(empty, before, after, _RING) == (
        "The circular pattern produced no geometry: SolidWorks made P1, but it "
        "holds no faces (SolidWorks flags it swFeatureErrorUnknown). Check the "
        "axis. P1 is still in the tree: delete_feature or undo removes it."
    )


def test_nothing_read_at_all_is_unknown() -> None:
    assert built_check.refusal({"name": "P1"}, None, None, _RING) == (
        "The circular pattern call returned a feature, but its faces could not "
        "be counted and the volume could not be read before and after, so "
        "whether any instances were created is unknown."
    )


def test_an_unnamed_feature_is_described_without_a_name() -> None:
    assert built_check.refusal({"faces_made": 0}, None, None, _RING) == (
        "The circular pattern produced no geometry: SolidWorks made the feature, "
        "but it holds no faces. Check the axis."
    )
