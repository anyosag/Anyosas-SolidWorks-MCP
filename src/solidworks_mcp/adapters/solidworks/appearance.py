"""Colour and see-through level of a part, one of its bodies, or one assembly component.

``set_material`` sets mass, not what a picture looks like; renders need their
own colours (the GlauCO airless pump: a clear housing, a blue valve, a steel
spring). SolidWorks keeps a colour as nine "material property values", each
0 to 1: ``[red, green, blue, ambient, diffuse, specular, shininess,
transparency, emission]``. Where they live, by scope:

* **part**: ``IModelDoc2.MaterialPropertyValues`` (read-write property; the
  part file changes). ``IModelDocExtension.SetMaterialPropertyValues(values,
  swThisConfiguration, Nothing)`` is the fallback writer.
* **body**: ``IBody2.MaterialPropertyValues2`` (read-write property), with
  ``MaterialPropertyValues`` as the fallback. A body with no colour of its
  own shows the part's (``HasMaterialPropertyValues`` False).
* **component**: ``IComponent2.GetMaterialPropertyValues2`` and
  ``SetMaterialPropertyValues2(values, swThisConfiguration, Nothing)``: the
  colour belongs to the assembly, and the part file keeps its own. A
  component with no colour of its own reads a first value below 0 (or
  ``HasMaterialPropertyValues`` False); it shows its model's colour,
  ``GetModelMaterialPropertyValues(configuration)``.

Each write is read back. A plain Python list may be ignored without a word
(hjbaard's ``solidworks-mcp``, ``set_appearance``), so the values go as a
typed ``VT_ARRAY | VT_R8`` VARIANT; SolidWorks keeps colours in steps of
1/255, so the read-back is compared at that step. When the first writer's
read-back differs, the next writer is tried; the reply's ``method`` names the
one that took. None of this has been run on real SolidWorks yet
(``tests/scripts/probe_glauco_appearance.py`` checks it, pixels included).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

from .. import sw_type_info as _sw_type_info
from . import raw_dispatch
from .com_utils import attempt as _attempt
from .com_utils import double_array as _double_array
from .com_utils import flag as _flag
from .com_utils import strip_op_prefix

#: How many material property values SolidWorks keeps.
COUNT = 9
#: Their positions.
RGB = slice(0, 3)
TRANSPARENCY = 7
_LIGHTING = ("ambient", "diffuse", "specular", "shininess")
_EMISSION = 8

#: The values a component starts from when neither it nor its model reads
#: (hjbaard's defaults: light grey, half specular).
DEFAULT_VALUES = (0.8, 0.8, 0.8, 1.0, 1.0, 0.5, 0.4, 0.0, 0.0)

#: ``swInConfigurationOpts_e.swThisConfiguration``.
THIS_CONFIGURATION = 1

#: How far a transparency read back may be from the one written.
TRANSPARENCY_TOLERANCE = 0.01

PresetName = Literal[
    "clear",
    "steel",
    "aluminum",
    "brass",
    "black",
    "white",
    "red",
    "orange",
    "yellow",
    "green",
    "blue",
]


def _look(
    rgb: tuple[int, int, int],
    *,
    transparency: float = 0.0,
    diffuse: float = 1.0,
    specular: float = 0.5,
    shininess: float = 0.4,
) -> tuple[float, ...]:
    """Nine values from a colour (0-255) and its shine."""
    r, g, b = (v / 255.0 for v in rgb)
    return (r, g, b, 1.0, diffuse, specular, shininess, transparency, 0.0)


#: Ready looks: colour, transparency and shine. ``clear`` is a glass-like
#: housing, the metals are shiny greys and yellows, the rest plain plastics.
PRESETS: dict[str, tuple[float, ...]] = {
    "clear": _look((225, 238, 245), transparency=0.75, specular=1.0, shininess=0.9),
    "steel": _look((160, 165, 170), diffuse=0.8, specular=0.9, shininess=0.8),
    "aluminum": _look((205, 210, 215), diffuse=0.9, specular=0.8, shininess=0.6),
    "brass": _look((200, 160, 70), diffuse=0.9, specular=0.9, shininess=0.7),
    "black": _look((25, 25, 25), specular=0.3, shininess=0.2),
    "white": _look((242, 242, 242), specular=0.4, shininess=0.3),
    "red": _look((200, 30, 30)),
    "orange": _look((240, 130, 30)),
    "yellow": _look((240, 200, 30)),
    "green": _look((40, 150, 60)),
    "blue": _look((30, 90, 200)),
}

#: The preset names, in the order the tool lists them.
PRESET_NAMES: tuple[str, ...] = get_args(PresetName)

_HEX = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


# ---- pure helpers ------------------------------------------------------------------


def parse_color(value: str | Sequence[Any]) -> list[int]:
    """A colour as three whole numbers 0-255, from ``"#1E6FD9"``, ``"1E6FD9"``, ``"#16D"`` or ``[30, 111, 217]``.

    Raises:
        ValueError: Anything else, saying what is accepted.
    """
    if isinstance(value, str):
        found = _HEX.match(value.strip())
        if not found:
            raise ValueError(
                f"color {value!r} isn't a hex colour like '#1E6FD9' or [r, g, b]"
            )
        digits = found.group(1)
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        return [int(digits[i : i + 2], 16) for i in (0, 2, 4)]
    numbers = list(value) if isinstance(value, (list, tuple)) else []
    if len(numbers) != 3 or not all(
        isinstance(v, int | float) and not isinstance(v, bool) for v in numbers
    ):
        raise ValueError(
            "color is a hex string like '#1E6FD9' or three numbers [r, g, b]"
        )
    if any(float(v) != int(v) or not 0 <= int(v) <= 255 for v in numbers):
        raise ValueError(f"color {numbers} must be whole numbers 0 to 255")
    return [int(v) for v in numbers]


def values_of(raw: Any) -> list[float] | None:
    """Nine material values from what SolidWorks returned, or None.

    None when there is no array of nine numbers, or its first value is below
    0, SolidWorks' "no colour of its own" (hjbaard).
    """
    if not isinstance(raw, (list, tuple)) or len(raw) < COUNT:
        return None
    try:
        values = [float(v) for v in raw[:COUNT]]
    except (TypeError, ValueError):
        return None
    if values[0] < 0:
        return None
    return values


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def merged(
    current: Sequence[float],
    preset: str | None = None,
    rgb: Sequence[int] | None = None,
    transparency: float | None = None,
) -> list[float]:
    """The nine values to write: a preset's (or ``current``), then ``rgb`` and ``transparency``.

    What isn't given stays as ``current`` has it; a preset sets all nine.

    Raises:
        KeyError: An unknown preset.
    """
    values = [float(v) for v in (PRESETS[preset] if preset else current)[:COUNT]]
    if rgb is not None:
        values[RGB] = [int(v) / 255.0 for v in rgb]
    if transparency is not None:
        values[TRANSPARENCY] = float(transparency)
    return [_clamp(v) for v in values]


def rgb_of(values: Sequence[float]) -> list[int]:
    """The colour as three whole numbers 0-255."""
    return [round(_clamp(v) * 255) for v in values[RGB]]


def brief(values: Sequence[float]) -> dict[str, Any]:
    """``rgb``, ``hex`` and ``transparency`` of nine values."""
    rgb = rgb_of(values)
    return {
        "rgb": rgb,
        "hex": "#{:02X}{:02X}{:02X}".format(*rgb),
        "transparency": round(float(values[TRANSPARENCY]), 3),
    }


def describe(values: Sequence[float]) -> dict[str, Any]:
    """:func:`brief` plus ``lighting``: ambient, diffuse, specular, shininess, emission."""
    lighting = {
        name: round(float(values[3 + i]), 3) for i, name in enumerate(_LIGHTING)
    }
    lighting["emission"] = round(float(values[_EMISSION]), 3)
    return {**brief(values), "lighting": lighting}


def took(wanted: Sequence[float], got: Sequence[float] | None) -> bool:
    """Whether ``got`` holds ``wanted``'s colour (within 1/255) and transparency."""
    if got is None:
        return False
    same_rgb = all(
        abs(a - b) <= 1 for a, b in zip(rgb_of(wanted), rgb_of(got), strict=True)
    )
    return (
        same_rgb
        and abs(float(wanted[TRANSPARENCY]) - float(got[TRANSPARENCY]))
        <= TRANSPARENCY_TOLERANCE
    )


def request_problem(
    rgb: Sequence[int] | None, transparency: float | None, preset: str | None
) -> str | None:
    """What is wrong with a colour request, or None (checked before SolidWorks is touched)."""
    if rgb is None and transparency is None and preset is None:
        return "Invalid request: give a color, a transparency or a preset to set."
    if preset is not None and preset not in PRESETS:
        return (
            f"Invalid request: unknown preset {preset!r}; the presets are "
            f"{', '.join(PRESET_NAMES)}."
        )
    if rgb is not None:
        try:
            parse_color(list(rgb))
        except ValueError as exc:
            return f"Invalid request: {exc}"
    if transparency is not None and not 0.0 <= float(transparency) <= 1.0:
        return "Invalid request: transparency runs from 0 (solid) to 1 (clear)."
    return None


def scope_problem(
    operation: str,
    doc_type: int | None,
    component: str | None,
    body: str | None,
    *,
    needs_component: bool,
) -> str | None:
    """Why the scope can't be used on the active document, or None.

    Args:
        operation: The tool's name, for the message.
        doc_type: ``swDocumentTypes_e`` of the active document (1 part, 2
            assembly, 3 drawing), None when unknown.
        component: The component asked for.
        body: The body asked for.
        needs_component: An assembly needs a component (``set_appearance``);
            without one ``get_appearance`` lists them all.
    """
    if doc_type not in (1, 2):
        kind = {3: "a drawing"}.get(doc_type or 0, "of an unknown type")
        return (
            f"{operation} needs an active part or assembly document (the active "
            f"document is {kind})."
        )
    if component and body:
        return "Invalid request: give component or body, not both."
    if doc_type == 1 and component:
        return (
            "Invalid request: component names a component of an assembly, and the "
            "active document is a part. Leave it out for the whole part, or give "
            "body for one of its bodies (list_bodies names them)."
        )
    if doc_type == 2 and body:
        return (
            "Invalid request: body names a body of a part, and the active document "
            "is an assembly. Give component (list_components names them), or "
            "open the part to colour one of its bodies."
        )
    if doc_type == 2 and needs_component and not component:
        return (
            "Invalid request: in an assembly, give component, the instance to "
            "colour (list_components names them); its part file keeps its own "
            "colour."
        )
    return None


# ---- COM ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """One place a colour lives: how to read it, where it comes from, how to write it.

    Attributes:
        scope: ``part``, ``body`` or ``component``.
        name: The body or component; None for the part.
        read: Its own nine values, or None when it has no colour of its own.
        inherited: What it shows without one, and where that comes from
            (``part`` or ``default``).
        writes: ``(method, write)`` pairs, tried in order; ``write`` takes
            the typed array.
    """

    scope: str
    name: str | None
    read: Callable[[], list[float] | None]
    inherited: Callable[[], tuple[list[float], str]]
    writes: tuple[tuple[str, Callable[[Any], Any]], ...]

    def label(self) -> str:
        """``the part``, ``body Boss-Extrude1`` or ``component valve-1``."""
        return "the part" if self.name is None else f"{self.scope} {self.name}"

    def shown(self) -> tuple[list[float], str]:
        """The values it shows now and their ``source`` (``own``, ``part``, ``default``)."""
        own = self.read()
        return (own, "own") if own is not None else self.inherited()


def _part_values(adapter: Any, model: Any) -> list[float] | None:
    return values_of(_attempt(adapter, lambda: model.MaterialPropertyValues))


def part_target(adapter: Any, model: Any) -> Target:
    """The active part's own colour (``IModelDoc2.MaterialPropertyValues``)."""

    def by_property(values: Any) -> None:
        model.MaterialPropertyValues = values

    def by_extension(values: Any) -> None:
        extension = model.Extension
        _flag(adapter, extension, "SetMaterialPropertyValues")
        extension.SetMaterialPropertyValues(values, THIS_CONFIGURATION, None)

    return Target(
        "part",
        None,
        lambda: _part_values(adapter, model),
        lambda: (list(DEFAULT_VALUES), "default"),
        (
            ("IModelDoc2.MaterialPropertyValues", by_property),
            ("IModelDocExtension.SetMaterialPropertyValues", by_extension),
        ),
    )


def _has_own(adapter: Any, obj: Any, interface: str) -> bool | None:
    """``HasMaterialPropertyValues``: True, False, or None when it doesn't read."""
    has = _attempt(
        adapter,
        lambda: raw_dispatch.call(obj, interface, "HasMaterialPropertyValues"),
    )
    return has if isinstance(has, bool) else None


def body_target(adapter: Any, model: Any, name: str, body: Any) -> Target:
    """One body's own colour (``IBody2.MaterialPropertyValues2``)."""

    def read() -> list[float] | None:
        if _has_own(adapter, body, "IBody2") is False:
            return None
        return values_of(_attempt(adapter, lambda: body.MaterialPropertyValues2))

    def inherited() -> tuple[list[float], str]:
        values = _part_values(adapter, model)
        return (values, "part") if values else (list(DEFAULT_VALUES), "default")

    def by_property2(values: Any) -> None:
        body.MaterialPropertyValues2 = values

    def by_property(values: Any) -> None:
        body.MaterialPropertyValues = values

    return Target(
        "body",
        name,
        read,
        inherited,
        (
            ("IBody2.MaterialPropertyValues2", by_property2),
            ("IBody2.MaterialPropertyValues", by_property),
        ),
    )


def _component_values(adapter: Any, component: Any) -> list[float] | None:
    if _has_own(adapter, component, "IComponent2") is False:
        return None
    return values_of(
        _attempt(
            adapter,
            lambda: raw_dispatch.call(
                component,
                "IComponent2",
                "GetMaterialPropertyValues2",
                THIS_CONFIGURATION,
                None,
            ),
        )
    )


def _component_inherited(adapter: Any, component: Any) -> tuple[list[float], str]:
    """What a component without a colour of its own shows: its model's."""
    configuration = _attempt(
        adapter,
        lambda: raw_dispatch.call(component, "IComponent2", "ReferencedConfiguration"),
    )
    values = values_of(
        _attempt(
            adapter,
            lambda: raw_dispatch.call(
                component,
                "IComponent2",
                "GetModelMaterialPropertyValues",
                str(configuration or ""),
            ),
        )
    )
    if values is None:
        model = _attempt(
            adapter, lambda: raw_dispatch.call(component, "IComponent2", "GetModelDoc2")
        )
        if model is not None:
            values = values_of(
                _attempt(
                    adapter,
                    lambda: raw_dispatch.call(
                        model, "IModelDoc2", "MaterialPropertyValues"
                    ),
                )
            )
    return (values, "part") if values else (list(DEFAULT_VALUES), "default")


def component_target(adapter: Any, name: str, component: Any) -> Target:
    """One component's colour in its assembly (``IComponent2.SetMaterialPropertyValues2``)."""

    def by_method(values: Any) -> None:
        raw_dispatch.call(
            component,
            "IComponent2",
            "SetMaterialPropertyValues2",
            values,
            THIS_CONFIGURATION,
            None,
        )

    def by_property(values: Any) -> None:
        component.MaterialPropertyValues = values

    return Target(
        "component",
        name,
        lambda: _component_values(adapter, component),
        lambda: _component_inherited(adapter, component),
        (
            ("IComponent2.SetMaterialPropertyValues2", by_method),
            ("IComponent2.MaterialPropertyValues", by_property),
        ),
    )


def find_target(
    adapter: Any,
    model: Any,
    doc_type: int,
    component: str | None,
    body: str | None,
) -> Target:
    """The target the scope names (checked by :func:`scope_problem` first).

    Raises:
        LookupError: The body or component isn't there; the message lists
            what is.
    """
    if doc_type == 2:
        from . import component_visibility

        found = component_visibility.find(adapter, model, [str(component)])
        return component_target(adapter, str(component), found[str(component)])
    if body:
        from .bodies import find_bodies

        return body_target(
            adapter, model, body, find_bodies(adapter, model, [body])[body]
        )
    return part_target(adapter, model)


def write(
    adapter: Any, target: Target, wanted: list[float]
) -> tuple[str | None, list[float] | None]:
    """Write ``wanted`` with each of the target's writers until one reads back.

    Returns:
        tuple: The method that took (None when none did) and the values read
        after the last write.
    """
    array = _double_array(wanted)
    got: list[float] | None = None
    for method, put in target.writes:
        _attempt(adapter, lambda put=put: put(array))
        got = target.read()
        if took(wanted, got):
            return method, got
    return None, got


def _summary(values: list[float], source: str) -> dict[str, Any]:
    return {**brief(values), "source": source}


def read_appearance(
    adapter: Any,
    model: Any,
    doc_type: int,
    component: str | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    """The colour of the part, a body or a component; every top-level component's without one.

    Returns:
        dict[str, Any]: ``scope``, the ``body`` or ``component``, ``rgb``,
        ``hex``, ``transparency``, ``lighting`` and ``source``; or, for an
        assembly without ``component``, ``scope: "components"`` and
        ``components`` (``name``, ``rgb``, ``hex``, ``transparency``,
        ``source`` each).

    Raises:
        LookupError: The named body or component isn't there.
    """
    if doc_type == 2 and not component:
        return {"scope": "components", "components": every_component(adapter, model)}
    target = find_target(adapter, model, doc_type, component, body)
    values, source = target.shown()
    reply: dict[str, Any] = {"scope": target.scope}
    if target.name is not None:
        reply[target.scope] = target.name
    return {**reply, **describe(values), "source": source}


def every_component(adapter: Any, model: Any) -> list[dict[str, Any]]:
    """Each top-level component's colour: ``name`` and :func:`brief` with ``source``.

    Raises:
        LookupError: The components can't be read.
    """
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    raw = _attempt(adapter, lambda: assembly.GetComponents(True))
    if not isinstance(raw, (list, tuple)):
        raise LookupError("The assembly's components can't be read.")
    rows = []
    for item in raw:
        name = _attempt(
            adapter, lambda c=item: raw_dispatch.call(c, "IComponent2", "Name2")
        )
        if not name:
            continue
        own = _component_values(adapter, item)
        values, source = (
            (own, "own") if own is not None else _component_inherited(adapter, item)
        )
        rows.append({"name": str(name), **_summary(values, source)})
    return rows


def apply_appearance(
    adapter: Any,
    model: Any,
    doc_type: int,
    rgb: Sequence[int] | None = None,
    transparency: float | None = None,
    preset: str | None = None,
    component: str | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    """Set the colour, read it back, and redraw.

    Returns:
        dict[str, Any]: ``scope``, the ``body`` or ``component``, the values
        read back (:func:`describe`), ``source`` (``own``), ``before``
        (:func:`brief` and its ``source``) and ``method``.

    Raises:
        LookupError: The named body or component isn't there.
        RuntimeError: No writer's read-back holds the colour asked for.
    """
    target = find_target(adapter, model, doc_type, component, body)
    current, source = target.shown()
    wanted = merged(current, preset, rgb, transparency)
    method, got = write(adapter, target, wanted)
    _attempt(adapter, lambda: model.GraphicsRedraw2())
    if method is None:
        reads = f"reads {brief(got)}" if got else "shows no colour of its own"
        raise RuntimeError(
            f"SolidWorks did not take the appearance on {target.label()}: asked "
            f"{brief(wanted)}, and it {reads} after "
            f"{', '.join(m for m, _w in target.writes)}."
        )
    reply: dict[str, Any] = {"scope": target.scope}
    if target.name is not None:
        reply[target.scope] = target.name
    return {
        **reply,
        **describe(got or wanted),
        "source": "own",
        "before": _summary(current, source),
        "method": method,
    }


class SolidWorksAppearanceMixin:
    """``get_appearance`` and ``set_appearance`` on ``PyWin32Adapter``."""

    def _appearance_call(
        self,
        operation: str,
        component: str | None,
        body: str | None,
        work: Callable[[int], dict[str, Any]],
        *,
        needs_component: bool,
    ) -> Any:
        from ..base import AdapterResult, AdapterResultStatus
        from .io import _doc_type

        if not getattr(self, "currentModel", None):
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        doc_type = _doc_type(self)
        refused = scope_problem(
            operation, doc_type, component, body, needs_component=needs_component
        )
        if refused is not None:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=refused)
        result = self._handle_com_operation(  # type: ignore[attr-defined]
            operation, lambda: work(int(doc_type or 0))
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, operation)
        return result

    async def get_appearance(
        self, component: str | None = None, body: str | None = None
    ) -> Any:
        """The colour of the active part, one of its bodies, or a component.

        Returns:
            AdapterResult[dict[str, Any]]: See :func:`read_appearance`.
        """
        return self._appearance_call(
            "get_appearance",
            component,
            body,
            lambda doc_type: read_appearance(
                self,
                self.currentModel,
                doc_type,
                component,
                body,  # type: ignore[attr-defined]
            ),
            needs_component=False,
        )

    async def set_appearance(
        self,
        rgb: list[int] | None = None,
        transparency: float | None = None,
        preset: str | None = None,
        component: str | None = None,
        body: str | None = None,
    ) -> Any:
        """Colour the active part, one of its bodies, or a component, and read it back.

        Returns:
            AdapterResult[dict[str, Any]]: See :func:`apply_appearance`.
        """
        from ..base import AdapterResult, AdapterResultStatus

        problem = request_problem(rgb, transparency, preset)
        if problem is not None:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=problem)
        return self._appearance_call(
            "set_appearance",
            component,
            body,
            lambda doc_type: apply_appearance(
                self,
                self.currentModel,  # type: ignore[attr-defined]
                doc_type,
                rgb,
                transparency,
                preset,
                component,
                body,
            ),
            needs_component=True,
        )
