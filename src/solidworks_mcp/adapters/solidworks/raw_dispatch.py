"""SolidWorks calls without pywin32's wrapping, for loops over many objects.

pywin32's late binding wraps every COM object a call hands back:
``dynamic.Dispatch`` reads the object's type info (``GetTypeInfo``,
``GetTypeComp``, ``GetTypeAttr``), and flagging a name as a method
(``flag_members``) costs a ``GetIDsOfNames`` per name and object. A loop
over a part's faces and edges paid both for every object it touched once.
Measured on SOLIDWORKS 2026 SP4.1 (``tests/scripts/probe_select_edges_speed.py``,
2026-12-07, a copy of TubeRack_v9: 4,283 faces, 10,055 edges): a round trip
took 4.4 ms and a wrap 8.9 ms; describing an edge took 102.5 ms through
wrappers and 44.7 ms through ``IDispatch.Invoke``; a face box 8.9 ms against
4.3 ms; and ``select_edges`` with five feature sources and an
``inside_box`` took 421 s for 946 edges.

* :func:`call` reads or calls a member through ``Invoke``, with the DISPID
  read once per interface and name. What it returns is not wrapped: a
  ``PyIDispatch``, or a tuple for an array.
* :func:`wrap` makes the wrapper pywin32 would make for a ``PyIDispatch``,
  without a round trip: it shares the member map and type info read for the
  first object of its interface, so a name one of them resolved or flagged
  is known to all. Handles kept for other code stay ``CDispatch`` objects.

Anything that isn't a COM dispatch (the test doubles) is called through its
attributes, and :func:`wrap` returns it as it is.
"""

from __future__ import annotations

from typing import Any

try:
    import pythoncom
    from win32com.client import VARIANT, dynamic

    #: What :func:`raw` takes for a COM dispatch (tests add their own).
    DISPATCH_TYPES: tuple[type, ...] = (dynamic.PyIDispatchType,)
except ImportError:  # non-Windows: nothing is a COM dispatch
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment,misc]
    dynamic = None  # type: ignore[assignment]
    DISPATCH_TYPES = ()

#: ``DISPATCH_METHOD | DISPATCH_PROPERTYGET``: a member read with no
#: arguments, method or property alike, as pywin32 reads one it doesn't know.
READ = 3

#: ``DISPATCH_METHOD``: a method called with arguments.
METHOD = 1

#: ``DISP_E_MEMBERNOTFOUND`` and ``DISP_E_UNKNOWNNAME``: the DISPID kept for
#: a name is not this object's.
_STALE_DISPID = frozenset({-2147352573, -2147352570})

#: ``(interface, name)`` -> DISPID.
_dispids: dict[tuple[str, str], int] = {}

#: interface -> the member map and type info of its first wrapper.
_templates: dict[str, tuple[Any, Any]] = {}


def raw(obj: Any) -> Any:
    """The ``PyIDispatch`` behind ``obj`` (``obj`` itself when it is one), or None."""
    if isinstance(obj, DISPATCH_TYPES):
        return obj
    inner = getattr(obj, "_oleobj_", None)
    return inner if isinstance(inner, DISPATCH_TYPES) else None


def _dispid(disp: Any, key: tuple[str, str]) -> int:
    dispid = _dispids[key] = int(disp.GetIDsOfNames(0, key[1]))
    return dispid


def call(obj: Any, interface: str, name: str, *args: Any) -> Any:
    """``obj.name(*args)``, or ``obj.name`` read, in one round trip.

    Args:
        obj: A wrapper, a ``PyIDispatch``, or a test double.
        interface: The interface ``name`` belongs to (``"IEdge"``). DISPIDs
            are kept per interface and name, so objects that number a name
            differently never share one; every object passed with it must
            be of that interface.
        name: The member.
        *args: Its arguments. With none it is read as a method or a
            property alike.

    Returns:
        Any: What SolidWorks returned, not wrapped. A test double's
        attribute is called when it is callable and returned otherwise.

    Raises:
        Exception: Whatever the call raised (``pywintypes.com_error``).
    """
    disp = raw(obj)
    if disp is None:
        member = getattr(obj, name)
        return member(*args) if callable(member) else member
    key = (interface, name)
    flags = METHOD if args else READ
    dispid = _dispids.get(key)
    if dispid is None:
        return disp.Invoke(_dispid(disp, key), 0, flags, True, *args)
    try:
        return disp.Invoke(dispid, 0, flags, True, *args)
    except Exception as error:
        if getattr(error, "hresult", None) not in _STALE_DISPID:
            raise
    # Not this object's DISPID (another SolidWorks numbered it): read it again.
    return disp.Invoke(_dispid(disp, key), 0, flags, True, *args)


def wrap(obj: Any, interface: str, user_name: str | None = None) -> Any:
    """The ``CDispatch`` pywin32 would make for ``obj``, without a round trip.

    The first ``PyIDispatch`` of an interface is wrapped by
    ``dynamic.Dispatch``, which reads its type info; later ones share that
    wrapper's member map and type info. Only objects of ``interface`` may
    be passed with it.

    Args:
        obj: A ``PyIDispatch`` (as :func:`call` returns one), or anything
            else, which is returned as it is.
        interface: Its interface (``"IFace2"``).
        user_name: The name pywin32 shows for it (the method that returned
            it, as pywin32 itself names returned objects).

    Returns:
        Any: The wrapper, or ``obj``.
    """
    if dynamic is None or not isinstance(obj, DISPATCH_TYPES):
        return obj
    template = _templates.get(interface)
    if template is None:
        first = dynamic.Dispatch(obj, user_name)
        _templates[interface] = (first._olerepr_, first._lazydata_)
        return first
    olerepr, lazydata = template
    return dynamic.CDispatch(obj, olerepr, user_name, lazydata=lazydata)


def wrap_all(objs: Any, interface: str, user_name: str | None = None) -> list[Any]:
    """:func:`wrap` each of ``objs`` (a COM array, one object or None)."""
    if objs is None:
        return []
    if not isinstance(objs, (list, tuple)):
        objs = [objs]
    return [wrap(obj, interface, user_name) for obj in objs]


def dispatch_array(handles: list[Any]) -> Any:
    """``VARIANT(VT_ARRAY | VT_DISPATCH)`` of ``PyIDispatch`` handles; None without pywin32."""
    if VARIANT is None:
        return None
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(handles))


def forget() -> None:
    """Drop the kept DISPIDs and wrappers' type info (a SolidWorks that exited)."""
    _dispids.clear()
    _templates.clear()
