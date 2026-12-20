"""``raw_dispatch``: calls through ``IDispatch.Invoke``, wrappers made without a round trip.

Most tests run on the fakes of ``fake_raw_com``; the last one drives real
pywin32 on a local COM object (``Scripting.Dictionary``), Windows only.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidworks_mcp.adapters.solidworks import raw_dispatch
from solidworks_mcp.adapters.solidworks.raw_dispatch import call

from .fake_raw_com import (
    FakeComError,
    FakeDisp,
    FakeWrapper,
    dispid_of,
    install,
)


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    return install(monkeypatch)


# ---- raw ---------------------------------------------------------------------------


def test_raw_finds_the_dispatch_behind_a_wrapper(com) -> None:  # noqa: ANN001
    disp = FakeDisp(SimpleNamespace(), com)

    assert raw_dispatch.raw(disp) is disp
    assert raw_dispatch.raw(FakeWrapper(disp)) is disp


def test_raw_finds_nothing_in_a_test_double(com) -> None:  # noqa: ANN001
    assert raw_dispatch.raw(SimpleNamespace(_oleobj_=object())) is None
    assert raw_dispatch.raw(SimpleNamespace()) is None
    assert raw_dispatch.raw(MagicMock()) is None
    assert raw_dispatch.raw(None) is None


# ---- call --------------------------------------------------------------------------


def test_a_test_double_is_called_through_its_attributes(com) -> None:  # noqa: ANN001
    double = SimpleNamespace(
        GetBox=lambda: [1.0, 2.0], Normal=[0.0, 0.0, 1.0], Scaled=lambda k: 2 * k
    )

    assert call(double, "IFace2", "GetBox") == [1.0, 2.0]
    assert call(double, "IFace2", "Normal") == [0.0, 0.0, 1.0]
    assert call(double, "IFace2", "Scaled", 3) == 6
    assert com.calls == Counter()


def test_each_dispid_is_read_once_and_every_call_is_one_invoke(com) -> None:  # noqa: ANN001
    faces = [
        FakeWrapper(
            FakeDisp(
                SimpleNamespace(
                    GetBox=lambda: [0.0] * 6,
                    GetClosestPointOn=lambda x, y, z: [x, y, z],
                ),
                com,
            )
        )
        for _ in range(3)
    ]

    for face in faces:
        assert call(face, "IFace2", "GetBox") == (0.0,) * 6
        assert call(face, "IFace2", "GetClosestPointOn", 1.0, 2.0, 3.0) == (
            1.0,
            2.0,
            3.0,
        )

    assert com.calls["GetIDsOfNames:GetBox"] == 1
    assert com.calls["GetIDsOfNames:GetClosestPointOn"] == 1
    assert com.calls["Invoke:GetBox"] == com.calls["Invoke:GetClosestPointOn"] == 3
    # No arguments: read as a method or a property alike. With them: a method.
    flags = {(name, flag) for name, flag, _args in com.invoked}
    assert flags == {
        ("GetBox", raw_dispatch.READ),
        ("GetClosestPointOn", raw_dispatch.METHOD),
    }
    assert com.invoked[1][2] == (1.0, 2.0, 3.0)


def test_what_a_call_returns_is_not_wrapped(com) -> None:  # noqa: ANN001
    curve = SimpleNamespace(IsLine=lambda: True)
    edge = FakeDisp(SimpleNamespace(GetCurve=lambda: curve), com)

    got = call(edge, "IEdge", "GetCurve")

    assert isinstance(got, FakeDisp) and got.target is curve
    assert com.calls["Dispatch"] == com.calls["CDispatch"] == 0


def test_dispids_are_kept_per_interface(com) -> None:  # noqa: ANN001
    edge = FakeDisp(SimpleNamespace(Select4=lambda _a, _d: True), com)
    face = FakeDisp(SimpleNamespace(Select4=lambda _a, _d: True), com)

    call(edge, "IEdge", "Select4", True, None)
    call(face, "IFace2", "Select4", True, None)
    call(edge, "IEdge", "Select4", True, None)

    assert com.calls["GetIDsOfNames:Select4"] == 2
    assert set(raw_dispatch._dispids) == {("IEdge", "Select4"), ("IFace2", "Select4")}


def test_a_dispid_that_is_not_the_objects_is_read_again_once(com) -> None:  # noqa: ANN001
    face = FakeDisp(SimpleNamespace(GetBox=lambda: [1.0]), com)
    raw_dispatch._dispids[("IFace2", "GetBox")] = 1  # another SolidWorks' number

    assert call(face, "IFace2", "GetBox") == (1.0,)
    assert raw_dispatch._dispids[("IFace2", "GetBox")] == dispid_of("GetBox")
    assert com.calls["GetIDsOfNames:GetBox"] == 1


def test_any_other_error_is_raised_as_it_is(com) -> None:  # noqa: ANN001
    def refuse() -> None:
        raise FakeComError(-2147417851)  # RPC_E_SERVERFAULT

    face = FakeDisp(SimpleNamespace(GetBox=refuse), com)

    for _ in range(2):
        with pytest.raises(FakeComError):
            call(face, "IFace2", "GetBox")
    assert com.calls["GetIDsOfNames:GetBox"] == 1
    assert com.calls["Invoke:GetBox"] == 2


def test_a_name_the_object_does_not_have_is_raised(com) -> None:  # noqa: ANN001
    face = FakeDisp(SimpleNamespace(), com)

    with pytest.raises(FakeComError):
        call(face, "IFace2", "GetBox")
    assert ("IFace2", "GetBox") not in raw_dispatch._dispids


# ---- wrap ----------------------------------------------------------------------------


def test_the_first_dispatch_of_an_interface_is_wrapped_and_the_rest_share_it(
    com,  # noqa: ANN001
) -> None:
    edges = [FakeDisp(SimpleNamespace(), com) for _ in range(4)]

    wrappers = [raw_dispatch.wrap(edge, "IEdge", "GetEdges") for edge in edges]

    assert com.calls["Dispatch"] == 1 and com.calls["CDispatch"] == 3
    assert [w._oleobj_ for w in wrappers] == edges
    assert all(w._olerepr_ is wrappers[0]._olerepr_ for w in wrappers)
    assert all(w._lazydata_ == ("typeinfo", "typecomp") for w in wrappers)
    assert {w._username_ for w in wrappers} == {"GetEdges"}
    # A name flagged on one is known to all.
    wrappers[0]._olerepr_.mapFuncs["Select4"] = "entry"
    assert wrappers[3]._olerepr_.mapFuncs["Select4"] == "entry"


def test_each_interface_has_its_own_template(com) -> None:  # noqa: ANN001
    edge = raw_dispatch.wrap(FakeDisp(SimpleNamespace(), com), "IEdge")
    face = raw_dispatch.wrap(FakeDisp(SimpleNamespace(), com), "IFace2")

    assert com.calls["Dispatch"] == 2
    assert face._olerepr_ is not edge._olerepr_


def test_wrap_hands_back_anything_else_as_it_is(com) -> None:  # noqa: ANN001
    double = SimpleNamespace()

    assert raw_dispatch.wrap(double, "IEdge") is double
    assert raw_dispatch.wrap_all(None, "IEdge") == []
    assert raw_dispatch.wrap_all(double, "IEdge") == [double]
    assert raw_dispatch.wrap_all((double, double), "IEdge") == [double, double]
    assert com.calls == Counter()


def test_wrap_all_wraps_a_com_array(com) -> None:  # noqa: ANN001
    faces = tuple(FakeDisp(SimpleNamespace(), com) for _ in range(3))

    wrappers = raw_dispatch.wrap_all(faces, "IFace2", "GetFaces")

    assert [w._oleobj_ for w in wrappers] == list(faces)
    assert com.calls["Dispatch"] == 1 and com.calls["CDispatch"] == 2


# ---- the rest --------------------------------------------------------------------------


def test_dispatch_array_is_a_variant_array_of_dispatches(com) -> None:  # noqa: ANN001
    edges = [FakeDisp(SimpleNamespace(), com) for _ in range(2)]

    array = raw_dispatch.dispatch_array(edges)

    assert array.varianttype == 0x2000 | 9
    assert array.value == edges


def test_forget_drops_the_dispids_and_the_type_info(com) -> None:  # noqa: ANN001
    face = FakeDisp(SimpleNamespace(GetBox=lambda: [0.0]), com)
    call(face, "IFace2", "GetBox")
    raw_dispatch.wrap(face, "IFace2")

    raw_dispatch.forget()

    assert raw_dispatch._dispids == {} and raw_dispatch._templates == {}


def test_without_pywin32_nothing_is_a_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raw_dispatch, "DISPATCH_TYPES", ())
    monkeypatch.setattr(raw_dispatch, "dynamic", None)
    monkeypatch.setattr(raw_dispatch, "VARIANT", None)
    edge = SimpleNamespace(GetCurve=lambda: "curve")

    assert raw_dispatch.raw(edge) is None
    assert raw_dispatch.wrap(edge, "IEdge") is edge
    assert call(edge, "IEdge", "GetCurve") == "curve"
    assert raw_dispatch.dispatch_array([edge]) is None


# ---- real pywin32 ----------------------------------------------------------------------


def test_real_pywin32_calls_and_shared_wrappers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On a local COM object: ``Invoke`` reads and calls, and a shared wrapper works.

    What the fakes stand in for: ``CDispatch``'s constructor, the flags
    ``Invoke`` takes, and a wrapper resolving names through shared type info.
    """
    client = pytest.importorskip("win32com.client")
    try:
        first = client.dynamic.Dispatch("Scripting.Dictionary")
        second = client.dynamic.Dispatch("Scripting.Dictionary")
    except Exception as exc:  # noqa: BLE001 - not registered on this machine
        pytest.skip(f"Scripting.Dictionary is not available: {exc}")
    monkeypatch.setattr(raw_dispatch, "_dispids", {})
    monkeypatch.setattr(raw_dispatch, "_templates", {})

    a = raw_dispatch.wrap(first._oleobj_, "IDictionary")
    b = raw_dispatch.wrap(second._oleobj_, "IDictionary")

    assert raw_dispatch.raw(first) is first._oleobj_
    assert isinstance(b, client.dynamic.CDispatch) and b._olerepr_ is a._olerepr_
    call(a, "IDictionary", "Add", "key", 1)
    assert call(a, "IDictionary", "Count") == 1
    assert call(b, "IDictionary", "Count") == 0
    assert call(a, "IDictionary", "Keys") == ("key",)
    b.Add("other", 2)  # through the shared wrapper, as pywin32's own
    assert b.Count == 1 and call(b, "IDictionary", "Exists", "other") is True
    assert a.Count == 1
