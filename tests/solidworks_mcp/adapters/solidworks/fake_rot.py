"""A fake ``pythoncom`` running object table for the instance-choice tests.

``SolidWorksProcesses`` calls ``GetRunningObjectTable()``, ``CreateBindCtx(0)``,
``EnumRunning()``, each entry's ``GetDisplayName(context, None)``,
``GetObject(entry)`` and ``QueryInterface(IID_IDispatch)``; this fake has
those, so the code runs unchanged with no COM, and no SolidWorks is bound.
"""

from __future__ import annotations

from typing import Any

IID_DISPATCH = "{00020400-0000-0000-C000-000000000046}"
#: What ``MK_E_UNAVAILABLE`` looks like here: an entry that went away.
UNAVAILABLE = -2147221021
#: The shared ``SldWorks.Application`` entry's name (``GetActiveObject``'s).
SHARED_NAME = "!{666AAEE2-7A21-40FC-B768-2078840A88C3}"


class FakeMoniker:
    """One ROT entry: its name, or the error naming it raises."""

    def __init__(self, name: str, error: Exception | None = None) -> None:
        self.name = name
        self.error = error

    def GetDisplayName(self, context: Any, left: Any) -> str:  # noqa: N802 - COM name
        assert context is FakeCom.CONTEXT and left is None
        if self.error is not None:
            raise self.error
        return self.name


class _Unknown:
    def __init__(self, obj: Any) -> None:
        self.obj = obj

    def QueryInterface(self, iid: str) -> Any:  # noqa: N802 - COM name
        assert iid == IID_DISPATCH
        return self.obj


class _Table:
    def __init__(self, com: FakeCom) -> None:
        self.com = com

    def EnumRunning(self) -> Any:  # noqa: N802 - COM name
        return iter(list(self.com.entries))

    def GetObject(self, moniker: FakeMoniker) -> _Unknown:  # noqa: N802 - COM name
        self.com.bound.append(moniker.name)
        if moniker not in self.com.objects:
            raise RuntimeError(UNAVAILABLE, "Operation unavailable")
        return _Unknown(self.com.objects[moniker])


class FakeCom:
    """``pythoncom`` as far as the ROT goes: entries, and the objects behind them.

    Attributes:
        entries: The ROT entries, in enumeration order.
        objects: What binding each entry returns (absent: it went away).
        bound: The names of the entries bound, in order.
    """

    IID_IDispatch = IID_DISPATCH  # noqa: N815 - pythoncom's name
    CONTEXT = object()

    def __init__(self) -> None:
        self.entries: list[FakeMoniker] = []
        self.objects: dict[FakeMoniker, Any] = {}
        self.bound: list[str] = []

    def GetRunningObjectTable(self) -> _Table:  # noqa: N802 - pythoncom name
        return _Table(self)

    def CreateBindCtx(self, reserved: int) -> object:  # noqa: N802 - pythoncom name
        assert reserved == 0
        return self.CONTEXT

    def register(self, pid: int, app: Any, name: str | None = None) -> FakeMoniker:
        """A SolidWorks registers itself (``SolidWorks_PID_<pid>`` by default)."""
        moniker = FakeMoniker(name or f"SolidWorks_PID_{pid}")
        self.entries.append(moniker)
        self.objects[moniker] = app
        return moniker

    def register_shared(self, app: Any) -> FakeMoniker:
        """A SolidWorks takes the shared ``SldWorks.Application`` entry."""
        moniker = FakeMoniker(SHARED_NAME)
        self.entries.append(moniker)
        self.objects[moniker] = app
        return moniker

    def revoke_shared(self) -> None:
        """The shared entry goes (its SolidWorks exits)."""
        self.entries = [m for m in self.entries if m.name != SHARED_NAME]

    def add(self, name: str, error: Exception | None = None) -> FakeMoniker:
        """Another program's entry."""
        moniker = FakeMoniker(name, error)
        self.entries.append(moniker)
        return moniker

    def revoke(self, pid: int) -> None:
        """SolidWorks ``pid`` exits: its entry goes."""
        name = f"SolidWorks_PID_{pid}"
        self.entries = [m for m in self.entries if m.name != name]
