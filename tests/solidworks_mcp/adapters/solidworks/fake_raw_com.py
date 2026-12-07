"""Stand-ins for pywin32's raw COM objects, for ``raw_dispatch``'s paths.

:class:`FakeDisp` plays a ``PyIDispatch``: ``GetIDsOfNames`` numbers a name,
``Invoke`` runs that member of the object it stands for and hands back what
pywin32 would (another :class:`FakeDisp` for an object, a tuple for a list).
:class:`FakeWrapper` plays the ``CDispatch`` pywin32 makes around one.
:func:`install` puts them in place of pywin32's in ``raw_dispatch`` and
returns the :class:`ComLog` that counts every call.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import raw_dispatch

#: ``DISP_E_UNKNOWNNAME`` and ``DISP_E_MEMBERNOTFOUND``.
UNKNOWN_NAME = -2147352570
MEMBER_NOT_FOUND = -2147352573

_NUMBERS: dict[str, int] = {}

_PLAIN = (bool, int, float, str, bytes, type(None))


def dispid_of(name: str) -> int:
    """The DISPID every fake gives ``name``."""
    return _NUMBERS.setdefault(name, 100 + len(_NUMBERS))


def _has(target: Any, name: str) -> bool:
    """Whether ``target`` has ``name``, without reading a property (fakes count reads)."""
    return name in getattr(target, "__dict__", {}) or any(
        name in vars(kind) for kind in type(target).__mro__
    )


class FakeComError(Exception):
    """A ``pywintypes.com_error`` with its ``hresult``."""

    def __init__(self, hresult: int) -> None:
        super().__init__(hresult)
        self.hresult = hresult


class ComLog:
    """Calls seen: ``GetIDsOfNames:<name>``, ``Invoke:<name>``, ``Dispatch``, ``CDispatch``.

    Attributes:
        invoked: ``(name, flags, args)`` of each ``Invoke``, in order.
    """

    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.invoked: list[tuple[str, int, tuple[Any, ...]]] = []


class FakeDisp:
    """A ``PyIDispatch`` for ``target``; equal to another for the same target."""

    def __init__(self, target: Any, log: ComLog) -> None:
        self.target, self.log = target, log

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FakeDisp) and other.target is self.target

    def __hash__(self) -> int:
        return id(self.target)

    def GetIDsOfNames(self, _lcid: int, name: str) -> int:  # noqa: N802
        self.log.calls[f"GetIDsOfNames:{name}"] += 1
        if not _has(self.target, name):
            raise FakeComError(UNKNOWN_NAME)
        return dispid_of(name)

    def Invoke(  # noqa: N802
        self, dispid: int, _lcid: int, flags: int, _want: bool, *args: Any
    ) -> Any:
        name = next((n for n, d in _NUMBERS.items() if d == dispid), None)
        if name is None or not _has(self.target, name):
            raise FakeComError(MEMBER_NOT_FOUND)
        self.log.calls[f"Invoke:{name}"] += 1
        self.log.invoked.append((name, flags, args))
        member = getattr(self.target, name)
        return self.result(member(*args) if callable(member) else member)

    def result(self, value: Any) -> Any:
        """What pywin32 hands back for ``value``: objects as dispatches, lists as tuples."""
        if isinstance(value, (*_PLAIN, FakeDisp)):
            return value
        if isinstance(value, list | tuple):
            return tuple(self.result(v) for v in value)
        return FakeDisp(value, self.log)


class FakeWrapper:
    """A ``CDispatch``: its ``PyIDispatch``, member map, name and type info.

    Members read through it go straight to the target, as a wrapper's would.
    """

    def __init__(
        self,
        disp: FakeDisp,
        olerepr: Any = None,
        user_name: str | None = None,
        lazydata: Any = None,
    ) -> None:
        self.__dict__.update(
            _oleobj_=disp,
            _olerepr_=olerepr if olerepr is not None else SimpleNamespace(mapFuncs={}),
            _username_=user_name,
            _lazydata_=lazydata,
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._oleobj_.target, name)


def wrapped(target: Any, log: ComLog) -> FakeWrapper:
    """``target`` as pywin32 would hand it back from a wrapper's call."""
    return FakeWrapper(FakeDisp(target, log))


class FakeDynamic:
    """``win32com.client.dynamic`` for ``raw_dispatch.wrap``: counts what it makes."""

    def __init__(self, log: ComLog) -> None:
        self.log = log

    def Dispatch(self, disp: FakeDisp, user_name: str | None = None) -> FakeWrapper:  # noqa: N802
        self.log.calls["Dispatch"] += 1
        return FakeWrapper(
            disp, SimpleNamespace(mapFuncs={}), user_name, ("typeinfo", "typecomp")
        )

    def CDispatch(  # noqa: N802
        self,
        disp: FakeDisp,
        olerepr: Any,
        user_name: str | None = None,
        lazydata: Any = None,
    ) -> FakeWrapper:
        self.log.calls["CDispatch"] += 1
        return FakeWrapper(disp, olerepr, user_name, lazydata)


class FakeVariant:
    """``win32com.client.VARIANT``: its type and value."""

    def __init__(self, varianttype: int, value: Any) -> None:
        self.varianttype, self.value = varianttype, value


#: ``pythoncom``'s two constants ``dispatch_array`` reads.
FAKE_PYTHONCOM = SimpleNamespace(VT_ARRAY=0x2000, VT_DISPATCH=9)


def install(monkeypatch: pytest.MonkeyPatch) -> ComLog:
    """Put the fakes in place of pywin32's in ``raw_dispatch``, with fresh caches."""
    log = ComLog()
    monkeypatch.setattr(raw_dispatch, "DISPATCH_TYPES", (FakeDisp,))
    monkeypatch.setattr(raw_dispatch, "dynamic", FakeDynamic(log))
    monkeypatch.setattr(raw_dispatch, "VARIANT", FakeVariant)
    monkeypatch.setattr(raw_dispatch, "pythoncom", FAKE_PYTHONCOM)
    monkeypatch.setattr(raw_dispatch, "_dispids", {})
    monkeypatch.setattr(raw_dispatch, "_templates", {})
    return log
