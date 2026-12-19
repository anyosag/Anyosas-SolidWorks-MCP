"""Colour and transparency of a part, a body or a component (``appearance``), on fakes.

The GlauCO airless pump wanted a clear housing, a blue valve and a steel
spring for its renders; these are the reads and writes behind
``get_appearance`` and ``set_appearance``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, get_args

import pytest

from solidworks_mcp.adapters.solidworks import appearance as ap
from solidworks_mcp.adapters.solidworks import component_visibility as cv

GREY = [0.8, 0.8, 0.8, 1.0, 1.0, 0.5, 0.4, 0.0, 0.0]
BLUE = [30 / 255, 90 / 255, 200 / 255, 1.0, 1.0, 0.5, 0.4, 0.25, 0.0]
UNSET = [-1.0] * 9


def _plain(values: Any) -> list[float]:
    """What a write passed: the typed array's numbers."""
    return [float(v) for v in getattr(values, "value", values)]


class _Adapter:
    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value


class _Extension:
    def __init__(self, model: _Part) -> None:
        self.model = model
        self.calls: list[tuple[int, Any]] = []

    def SetMaterialPropertyValues(  # noqa: N802 - COM name
        self, values: Any, option: int, names: Any
    ) -> None:
        self.calls.append((option, names))
        self.model._values = _plain(values)


class _Body:
    def __init__(self, name: str, own: list[float] | None = None) -> None:
        self.Name = name
        self._own = own
        self.takes = {"MaterialPropertyValues2": True, "MaterialPropertyValues": True}

    def HasMaterialPropertyValues(self) -> bool:  # noqa: N802
        return self._own is not None

    @property
    def MaterialPropertyValues2(self) -> Any:  # noqa: N802
        return tuple(self._own) if self._own else None

    @MaterialPropertyValues2.setter
    def MaterialPropertyValues2(self, values: Any) -> None:  # noqa: N802
        if self.takes["MaterialPropertyValues2"]:
            self._own = _plain(values)

    @property
    def MaterialPropertyValues(self) -> Any:  # noqa: N802
        return self.MaterialPropertyValues2

    @MaterialPropertyValues.setter
    def MaterialPropertyValues(self, values: Any) -> None:  # noqa: N802
        if self.takes["MaterialPropertyValues"]:
            self._own = _plain(values)


class _Part:
    """A part: its own nine values, one writer of each kind, and its bodies."""

    def __init__(
        self,
        values: list[float] | None = None,
        takes_property: bool = True,
        bodies: list[_Body] | None = None,
    ) -> None:
        self._values = list(values or GREY)
        self.takes_property = takes_property
        self.Extension = _Extension(self)
        self.bodies = bodies or []
        self.redraws = 0
        self.written: list[Any] = []

    @property
    def MaterialPropertyValues(self) -> Any:  # noqa: N802
        return tuple(self._values)

    @MaterialPropertyValues.setter
    def MaterialPropertyValues(self, values: Any) -> None:  # noqa: N802
        self.written.append(values)
        if self.takes_property:
            self._values = _plain(values)

    def GetBodies2(self, _kind: int, _visible_only: bool) -> list[_Body]:  # noqa: N802
        return self.bodies

    def GraphicsRedraw2(self) -> None:  # noqa: N802
        self.redraws += 1

    def GetType(self) -> int:  # noqa: N802
        return 1


class _Component:
    """An ``IComponent2``: its own colour in the assembly, and its model's."""

    def __init__(
        self,
        name: str,
        own: list[float] | None = None,
        model_values: list[float] | None = None,
        doc_values: list[float] | None = None,
        takes_method: bool = True,
        has: bool | None = True,
    ) -> None:
        self.Name2 = name
        self._own = own
        self.model_values = model_values
        self.doc_values = doc_values
        self.takes_method = takes_method
        self.has = has
        self.ReferencedConfiguration = "Default"
        self.calls: list[tuple[Any, ...]] = []

    def HasMaterialPropertyValues(self) -> Any:  # noqa: N802
        if self.has is None:
            raise RuntimeError("Member not found")
        return self.has and self._own is not None

    def GetMaterialPropertyValues2(self, option: int, names: Any) -> Any:  # noqa: N802
        self.calls.append(("get", option, names))
        return tuple(self._own) if self._own else tuple(UNSET)

    def SetMaterialPropertyValues2(  # noqa: N802
        self, values: Any, option: int, names: Any
    ) -> None:
        self.calls.append(("set", option, names))
        if self.takes_method:
            self._own = _plain(values)

    def GetModelMaterialPropertyValues(self, configuration: str) -> Any:  # noqa: N802
        self.calls.append(("model", configuration))
        return tuple(self.model_values) if self.model_values else None

    def GetModelDoc2(self) -> Any:  # noqa: N802
        if self.doc_values is None:
            return None
        return SimpleNamespace(MaterialPropertyValues=tuple(self.doc_values))

    @property
    def MaterialPropertyValues(self) -> Any:  # noqa: N802
        return tuple(self._own) if self._own else None

    @MaterialPropertyValues.setter
    def MaterialPropertyValues(self, values: Any) -> None:  # noqa: N802
        self.calls.append(("property",))
        self._own = _plain(values)


class _Assembly:
    def __init__(self, components: list[_Component]) -> None:
        self.components = components
        self.redraws = 0

    def GetComponents(self, _top_level_only: bool) -> list[_Component]:  # noqa: N802
        return self.components

    def GraphicsRedraw2(self) -> None:  # noqa: N802
        self.redraws += 1

    def GetType(self) -> int:  # noqa: N802
        return 2


@pytest.fixture(autouse=True)
def _plain_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cv, "_as_com", lambda _adapter, obj, _iface: obj)


# ---- pure helpers ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "rgb"),
    [
        ("#1E6FD9", [30, 111, 217]),
        ("1e6fd9", [30, 111, 217]),
        (" #16D ", [17, 102, 221]),
        ([30, 111, 217], [30, 111, 217]),
        ((0, 255, 128.0), [0, 255, 128]),
    ],
)
def test_colours_are_read_from_hex_or_rgb(value: Any, rgb: list[int]) -> None:
    assert ap.parse_color(value) == rgb


@pytest.mark.parametrize(
    ("value", "words"),
    [
        ("blue", "isn't a hex colour"),
        ("#12345", "isn't a hex colour"),
        ([300, 0, 0], "whole numbers 0 to 255"),
        ([0.1, 0.4, 0.8], "whole numbers 0 to 255"),
        ([1, 2], "three numbers"),
        ([True, 0, 0], "three numbers"),
        (7, "three numbers"),
    ],
)
def test_other_colours_are_refused(value: Any, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        ap.parse_color(value)


def test_values_need_nine_numbers_and_a_first_one_not_below_zero() -> None:
    assert ap.values_of(GREY) == GREY
    assert ap.values_of(tuple(GREY) + (9.0,)) == GREY
    assert ap.values_of(UNSET) is None
    assert ap.values_of(GREY[:8]) is None
    assert ap.values_of(None) is None
    assert ap.values_of(["a"] * 9) is None


def test_what_is_left_out_stays() -> None:
    red = ap.merged(GREY, rgb=[200, 30, 30])
    clear = ap.merged(red, transparency=0.5)

    assert ap.rgb_of(red) == [200, 30, 30]
    assert red[3:] == GREY[3:]
    assert ap.rgb_of(clear) == [200, 30, 30]
    assert clear[ap.TRANSPARENCY] == 0.5


def test_a_preset_sets_all_nine_and_the_rest_overrides_it() -> None:
    steel = ap.merged(GREY, preset="steel")
    clear_blue = ap.merged(GREY, preset="clear", rgb=[30, 90, 200])

    assert steel == list(ap.PRESETS["steel"])
    assert ap.rgb_of(clear_blue) == [30, 90, 200]
    assert clear_blue[ap.TRANSPARENCY] == 0.75
    assert ap.merged(GREY, transparency=2.0)[ap.TRANSPARENCY] == 1.0


def test_every_preset_is_listed_and_nine_values_0_to_1() -> None:
    assert ap.PRESET_NAMES == tuple(ap.PRESETS) == get_args(ap.PresetName)
    for values in ap.PRESETS.values():
        assert len(values) == ap.COUNT
        assert all(0.0 <= v <= 1.0 for v in values)


def test_describe_gives_hex_and_lighting() -> None:
    said = ap.describe(BLUE)

    assert said == {
        "rgb": [30, 90, 200],
        "hex": "#1E5AC8",
        "transparency": 0.25,
        "lighting": {
            "ambient": 1.0,
            "diffuse": 1.0,
            "specular": 0.5,
            "shininess": 0.4,
            "emission": 0.0,
        },
    }


def test_a_read_back_is_compared_at_one_step_of_255() -> None:
    nudged = list(BLUE)
    nudged[0] += 1 / 255
    moved = list(BLUE)
    moved[0] += 3 / 255
    hazier = list(BLUE)
    hazier[ap.TRANSPARENCY] += 0.05

    assert ap.took(BLUE, nudged)
    assert not ap.took(BLUE, moved)
    assert not ap.took(BLUE, hazier)
    assert not ap.took(BLUE, None)


@pytest.mark.parametrize(
    ("args", "words"),
    [
        ((None, None, None), "give a color, a transparency or a preset"),
        ((None, None, "gold"), "unknown preset 'gold'"),
        (([300, 0, 0], None, None), "whole numbers 0 to 255"),
        ((None, 1.5, None), "0 (solid) to 1 (clear)"),
    ],
)
def test_requests_refused_before_solidworks(args: tuple[Any, ...], words: str) -> None:
    problem = ap.request_problem(*args)

    assert problem is not None and problem.startswith("Invalid request:")
    assert words in problem


def test_a_good_request_passes() -> None:
    assert ap.request_problem([1, 2, 3], 0.2, "steel") is None


@pytest.mark.parametrize(
    ("doc_type", "component", "body", "needs", "words"),
    [
        (3, None, None, True, "needs an active part or assembly document"),
        (None, None, None, False, "of an unknown type"),
        (1, "valve-1", None, True, "component names a component of an assembly"),
        (2, None, "Boss-Extrude1", True, "body names a body of a part"),
        (2, None, None, True, "in an assembly, give component"),
        (2, "a-1", "b", True, "not both"),
    ],
)
def test_scopes_that_dont_fit_the_document(
    doc_type: int | None,
    component: str | None,
    body: str | None,
    needs: bool,
    words: str,
) -> None:
    problem = ap.scope_problem(
        "set_appearance", doc_type, component, body, needs_component=needs
    )

    assert problem is not None and words in problem


@pytest.mark.parametrize(
    ("doc_type", "component", "body", "needs"),
    [
        (1, None, None, True),
        (1, None, "B", True),
        (2, "a-1", None, True),
        (2, None, None, False),
    ],
)
def test_scopes_that_fit(
    doc_type: int, component: str | None, body: str | None, needs: bool
) -> None:
    assert (
        ap.scope_problem("x", doc_type, component, body, needs_component=needs) is None
    )


# ---- the part ----------------------------------------------------------------------


def test_a_part_is_coloured_through_its_property_with_a_typed_array() -> None:
    part = _Part()

    data = ap.apply_appearance(_Adapter(), part, 1, rgb=[30, 90, 200])

    assert data["scope"] == "part"
    assert data["rgb"] == [30, 90, 200]
    assert data["hex"] == "#1E5AC8"
    assert data["source"] == "own"
    assert data["before"] == {
        "rgb": [204, 204, 204],
        "hex": "#CCCCCC",
        "transparency": 0.0,
        "source": "own",
    }
    assert data["method"] == "IModelDoc2.MaterialPropertyValues"
    assert part.redraws == 1
    written = part.written[0]
    vt = getattr(written, "varianttype", None)
    if vt is not None:  # pywin32 present: VT_ARRAY | VT_R8
        assert vt == 0x2000 | 5


def test_a_part_that_ignores_the_property_is_written_through_the_extension() -> None:
    part = _Part(takes_property=False)

    data = ap.apply_appearance(_Adapter(), part, 1, transparency=0.6)

    assert data["method"] == "IModelDocExtension.SetMaterialPropertyValues"
    assert data["transparency"] == 0.6
    assert part.Extension.calls == [(ap.THIS_CONFIGURATION, None)]


def test_a_write_solidworks_keeps_is_an_error_showing_what_it_reads() -> None:
    part = _Part(takes_property=False)
    part.Extension.SetMaterialPropertyValues = lambda *_a: None  # type: ignore[method-assign]

    with pytest.raises(RuntimeError) as raised:
        ap.apply_appearance(_Adapter(), part, 1, rgb=[200, 30, 30])

    message = str(raised.value)
    assert "SolidWorks did not take the appearance on the part" in message
    assert "'hex': '#CCCCCC'" in message
    assert "IModelDoc2.MaterialPropertyValues, IModelDocExtension" in message


def test_a_part_reads_as_its_own() -> None:
    data = ap.read_appearance(_Adapter(), _Part(BLUE), 1)

    assert data["scope"] == "part"
    assert data["rgb"] == [30, 90, 200]
    assert data["source"] == "own"
    assert "lighting" in data


def test_an_unreadable_part_shows_the_defaults() -> None:
    part = _Part()
    part._values = []

    shown = ap.part_target(_Adapter(), part).shown()

    assert shown == (list(ap.DEFAULT_VALUES), "default")


# ---- a body ------------------------------------------------------------------------


def test_a_body_without_a_colour_shows_the_parts_and_takes_its_own() -> None:
    lid = _Body("Lid")
    part = _Part(BLUE, bodies=[_Body("Base"), lid])

    before = ap.read_appearance(_Adapter(), part, 1, body="Lid")
    data = ap.apply_appearance(_Adapter(), part, 1, preset="steel", body="Lid")

    assert before["source"] == "part" and before["rgb"] == [30, 90, 200]
    assert data["scope"] == "body" and data["body"] == "Lid"
    assert data["rgb"] == [160, 165, 170]
    assert data["method"] == "IBody2.MaterialPropertyValues2"
    assert data["before"]["source"] == "part"
    assert part._values == BLUE  # the part keeps its own


def test_a_body_that_ignores_values2_is_written_through_values() -> None:
    body = _Body("Lid")
    body.takes["MaterialPropertyValues2"] = False

    data = ap.apply_appearance(
        _Adapter(), _Part(bodies=[body]), 1, rgb=[1, 2, 3], body="Lid"
    )

    assert data["method"] == "IBody2.MaterialPropertyValues"


def test_a_body_of_an_unreadable_part_starts_from_the_defaults() -> None:
    part = _Part(bodies=[_Body("Lid")])
    part._values = []

    shown = ap.read_appearance(_Adapter(), part, 1, body="Lid")

    assert shown["source"] == "default"


def test_a_missing_body_lists_the_bodies() -> None:
    with pytest.raises(LookupError, match="Base"):
        ap.read_appearance(_Adapter(), _Part(bodies=[_Body("Base")]), 1, body="Lid")


# ---- a component -------------------------------------------------------------------


def test_a_component_is_coloured_in_the_assembly_for_this_configuration() -> None:
    valve = _Component("valve-1", model_values=GREY)
    other = _Component("valve-2", model_values=GREY)
    assembly = _Assembly([valve, other])

    data = ap.apply_appearance(
        _Adapter(), assembly, 2, rgb=[30, 90, 200], component="valve-1"
    )

    assert data["scope"] == "component" and data["component"] == "valve-1"
    assert data["rgb"] == [30, 90, 200]
    assert data["method"] == "IComponent2.SetMaterialPropertyValues2"
    assert data["before"]["source"] == "part"
    assert ("set", ap.THIS_CONFIGURATION, None) in valve.calls
    assert ("model", "Default") in valve.calls
    assert other._own is None  # the second instance keeps its part's colour
    assert assembly.redraws == 1


def test_a_component_inside_a_sub_assembly_is_found() -> None:
    spring = _Component("pump-1/spring-1", model_values=GREY)

    data = ap.apply_appearance(
        _Adapter(), _Assembly([spring]), 2, preset="steel", component="pump-1/spring-1"
    )

    assert data["component"] == "pump-1/spring-1"


def test_a_component_that_ignores_the_method_is_written_through_its_property() -> None:
    valve = _Component("valve-1", model_values=GREY, takes_method=False)

    data = ap.apply_appearance(
        _Adapter(), _Assembly([valve]), 2, transparency=0.4, component="valve-1"
    )

    assert data["method"] == "IComponent2.MaterialPropertyValues"
    assert ("property",) in valve.calls


@pytest.mark.parametrize(
    ("component", "source", "rgb"),
    [
        (_Component("a-1", own=BLUE), "own", [30, 90, 200]),
        (_Component("a-1", model_values=BLUE), "part", [30, 90, 200]),
        (_Component("a-1", doc_values=BLUE), "part", [30, 90, 200]),
        (_Component("a-1"), "default", [204, 204, 204]),
        (_Component("a-1", own=BLUE, has=None), "own", [30, 90, 200]),
    ],
    ids=["own", "model values", "model document", "default", "has unreadable"],
)
def test_where_a_components_colour_comes_from(
    component: _Component, source: str, rgb: list[int]
) -> None:
    shown = ap.read_appearance(_Adapter(), _Assembly([component]), 2, component="a-1")

    assert shown["source"] == source
    assert shown["rgb"] == rgb


def test_a_component_with_no_appearance_of_its_own_is_not_own() -> None:
    # It reads values, but HasMaterialPropertyValues says it has none.
    shown = ap.read_appearance(
        _Adapter(),
        _Assembly([_Component("a-1", own=GREY, model_values=BLUE, has=False)]),
        2,
        component="a-1",
    )

    assert shown["source"] == "part"
    assert shown["rgb"] == [30, 90, 200]


def test_every_top_level_component_is_listed_without_a_component() -> None:
    data = ap.read_appearance(
        _Adapter(),
        _Assembly(
            [
                _Component("housing-1", own=list(ap.PRESETS["clear"])),
                _Component("valve-1", model_values=BLUE),
                _Component(""),
            ]
        ),
        2,
    )

    assert data["scope"] == "components"
    assert data["components"] == [
        {
            "name": "housing-1",
            "rgb": [225, 238, 245],
            "hex": "#E1EEF5",
            "transparency": 0.75,
            "source": "own",
        },
        {
            "name": "valve-1",
            "rgb": [30, 90, 200],
            "hex": "#1E5AC8",
            "transparency": 0.25,
            "source": "part",
        },
    ]


def test_unreadable_components_are_an_error() -> None:
    assembly = _Assembly([])
    assembly.GetComponents = lambda _top: None  # type: ignore[method-assign]

    with pytest.raises(LookupError, match="can't be read"):
        ap.every_component(_Adapter(), assembly)


def test_a_missing_component_is_not_found() -> None:
    with pytest.raises(LookupError, match="Component\\(s\\) not found: lid-1"):
        ap.apply_appearance(
            _Adapter(),
            _Assembly([_Component("base-1")]),
            2,
            rgb=[1, 1, 1],
            component="lid-1",
        )


def test_labels_name_the_scope() -> None:
    adapter = _Adapter()

    assert ap.part_target(adapter, _Part()).label() == "the part"
    assert ap.component_target(adapter, "v-1", _Component("v-1")).label() == (
        "component v-1"
    )
