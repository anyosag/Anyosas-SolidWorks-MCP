"""Whether a new pattern or mirror built anything.

``IFeatureManager.FeatureCircularPattern5`` and ``InsertMirrorFeature`` return
a feature whether or not it built anything. ``pattern_circular`` and
``mirror_feature`` told the two apart by the part's volume, read with
``get_mass_properties`` (a rebuild and the whole model's mass properties)
before and after: a change of at most 0.01 % of the part's volume (0.1 % for a
mirror) was "nothing". On MMPLA_Base_v38 (about 27,000 mm³, 2026-12-15) rings
of 6 to 24 cut wells 0.5 mm across change it by less than that, so each
correct ring failed and stopped its ``execute_workflow``.

Now, in order:

* ``IFeature.GetErrorCode2`` on the new feature (``IsWarning`` a byref
  VARIANT, pitfall #25): an error, not a warning, means SolidWorks failed to
  build it. A warning is passed on.
* The part's volume before and after, from the geometry summary (no rebuild,
  the selection kept): any change the summary can show is something built
  (:func:`volume_unchanged`), however small the seed and however large the
  part. An empty pattern leaves the body as it was.
* Only when the volume can't be read: ``IFeature.GetFaceCount``, the faces the
  feature owns. A pattern's are its instances' faces and a mirror's the
  mirrored copy's (the seeds keep their own), so 0 is nothing built. The
  volume outranks them because the summary read is proven live and
  ``GetFaceCount`` on a pattern or mirror is not yet (2026-12-15).

The error code and the faces are read in the closure that made the feature;
the faces also say why a feature built nothing (``IFeature.IsSuppressed`` is
read when it holds none).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .rebuild_diagnostics import code_name

#: ``get_model_geometry_summary`` gives volumes to 0.0001 mm³.
VOLUME_DECIMALS = 4


@dataclass(frozen=True)
class Wording:
    """How a pattern or mirror says it built nothing.

    Attributes:
        what: The feature, e.g. ``"circular pattern"``.
        nothing: The error's first words, e.g. "The circular pattern produced
            no geometry".
        advice: What to check, in sentences.
        unknown: What stays unknown when nothing reads, e.g. "whether any
            instances were created".
    """

    what: str
    nothing: str
    advice: str
    unknown: str


def _whole(value: Any) -> int | None:
    """An integer COM answer, or None for anything else (a bool included)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def facts(adapter: Any, feature: Any) -> dict[str, Any]:
    """What a feature just made built: its faces, and SolidWorks' verdict on it.

    Runs in the closure that made the feature: two calls, no rebuild.

    Args:
        adapter: A connected adapter (for ``_attempt``).
        feature: The new ``IFeature``.

    Returns:
        dict[str, Any]: ``faces_made`` (``GetFaceCount``; None when it can't be
        read); ``rebuild_issue`` (``code``, ``code_name``, ``severity``) when
        ``GetErrorCode2`` flags the feature; and ``suppressed: True`` when it
        holds no faces because it is suppressed.
    """
    from .io import _byref_bool

    _flag(adapter, feature, "GetFaceCount", "GetErrorCode2")
    found: dict[str, Any] = {
        "faces_made": _whole(_attempt(adapter, lambda: feature.GetFaceCount()))
    }
    is_warning = _byref_bool()
    code = _whole(_attempt(adapter, lambda: feature.GetErrorCode2(is_warning)))
    if code:
        warning = bool(getattr(is_warning, "value", False))
        found["rebuild_issue"] = {
            "code": code,
            "code_name": code_name(code),
            "severity": "warning" if warning else "error",
        }
    if found["faces_made"] == 0:
        _flag(adapter, feature, "IsSuppressed")
        if _attempt(adapter, lambda: feature.IsSuppressed()) is True:
            found["suppressed"] = True
    return found


def failed(data: dict[str, Any]) -> bool:
    """Whether SolidWorks flags the new feature with an error, not a warning.

    Args:
        data: The feature call's data, with what :func:`facts` read.

    Returns:
        bool: True when it failed to rebuild, whatever the volume says.
    """
    issue = data.get("rebuild_issue")
    return isinstance(issue, dict) and issue.get("severity") == "error"


def volume_unchanged(before: float, after: float) -> bool:
    """Whether the part's volume stayed as it was, to the summary's 0.0001 mm³.

    Not a share of the part's volume: a ring of 0.5 mm wells changes a
    27,000 mm³ part by less than 0.01 % of it.

    Args:
        before: The volume before, mm³.
        after: The volume after, mm³.

    Returns:
        bool: True when the change rounds to 0.
    """
    return round(after - before, VOLUME_DECIMALS) == 0


def refusal(
    data: dict[str, Any],
    before: float | None,
    after: float | None,
    wording: Wording,
) -> str | None:
    """Why the new feature counts as having built nothing, or None when it built.

    Args:
        data: The feature call's data: its ``name`` and what :func:`facts` read.
        before: The part's volume before the feature, mm³ (None when unread).
        after: Its volume after, mm³ (None when unread).
        wording: How the feature says it built nothing.

    Returns:
        str | None: The error: for an error code (:func:`failed`); for a
        volume that didn't change; or, the volume unread, for no faces or
        faces that couldn't be counted either. None when it built.
    """
    name = data.get("name")
    made = f"SolidWorks made {name}" if name else "SolidWorks made the feature"
    stays = (
        f" {name} is still in the tree: delete_feature or undo removes it."
        if name
        else ""
    )
    issue = data.get("rebuild_issue")
    flagged = issue.get("code_name") if isinstance(issue, dict) else None
    if failed(data):
        return (
            f"The {wording.what} failed to rebuild: {made} but flags it "
            f"{flagged}. {wording.advice}{stays}"
        )
    faces = data.get("faces_made")
    why = ["it is suppressed"] if data.get("suppressed") else []
    if flagged:
        why.append(f"SolidWorks flags it {flagged}")
    said = f" ({'; '.join(why)})" if why else ""
    if before is not None and after is not None:
        if not volume_unchanged(before, after):
            return None
        stayed = f"the part's volume stayed at {before:.4f} mm3"
        if faces:
            held = (
                f" and it holds {faces} faces, but {stayed}: they may repeat "
                "geometry the part already has"
            )
        elif faces == 0:
            held = f", but it holds no faces{said} and {stayed}"
        else:
            held = f", but {stayed}{said}"
        return f"{wording.nothing}: {made}{held}. {wording.advice}{stays}"
    if faces is None:
        return (
            f"The {wording.what} call returned a feature, but its faces could "
            "not be counted and the volume could not be read before and after, "
            f"so {wording.unknown} is unknown."
        )
    if faces:
        return None
    return (
        f"{wording.nothing}: {made}, but it holds no faces{said}. "
        f"{wording.advice}{stays}"
    )
