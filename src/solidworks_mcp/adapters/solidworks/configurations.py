"""Configurations: add, activate, rename and delete them, and change values in some of them.

The GlauCO session needed an airless pump's rest and pressed positions in one
assembly, and only ``list_configurations`` existed, read-only.

``manage_configurations`` (:class:`SolidWorksConfigurationsMixin`):

* add: ``IModelDoc2.AddConfiguration3(name, "", "", 0)``. It copies the
  active configuration and makes the copy active (``swConfigOption_DontActivate``,
  128, would not). ``probe_equations`` 1.1 added one live this way, and its
  ``ShowConfiguration2`` of the new one then returned False: it was already
  active. So the new one is activated only when it isn't, and read back.
* activate: ``IModelDoc2.ShowConfiguration2(name)``, read back from
  ``ConfigurationManager.ActiveConfiguration.Name`` (properties all the way:
  ``GetActiveConfiguration`` is a method on a flagged document and a
  property on an unflagged one).
* rename: the read-write ``IConfiguration.Name`` of ``GetConfigurationByName``.
* delete: ``IModelDoc2.DeleteConfiguration2(name)``. SolidWorks can't delete
  the active configuration, so that is refused before anything is called.

A value in some configurations. ``scope`` is ``"this"`` (the active one),
``"all"`` or a list of names (:func:`read_scope`); ``None`` keeps a tool's
old behaviour.

* a dimension: ``IDimension.SetSystemValue3(value, which, names)`` with
  ``swSetValueInConfiguration_e`` (1 this, 2 all, 3 the named), read back in
  each configuration with ``GetSystemValue3(3, names)``, or
  ``GetSystemValue2(name)`` one at a time when that can't be read. Option 2
  left a configuration holding its own value as it was (live, 2026-12-19),
  so a configuration still at its old value is written again by name. A
  distance or angle mate's value is its dimension (``D1@Distance1``).
* a feature or mate: ``IFeature.SetSuppression2(swFeatureSuppressionAction_e,
  swInConfigurationOpts_e, names)``, read back with ``IsSuppressed2(3, names)``.
* a component: ``IComponent2.SetSuppression2`` has no configuration option
  (it and ``CompConfigProperties5`` act on the active configuration), so each
  configuration is activated in turn, the component suppressed or resolved
  there and ``GetSuppression2`` read back, and the configuration that was
  active is activated again. The Aggrewell probe (2026-11-22) measured
  ``SetSuppression2(0)`` returning 2 (``swSuppressionChangeOk``) with
  ``GetSuppression2`` reading 0 after, while ``IFeature.IsSuppressed`` of the
  component's feature read False: so a component is never read through its
  feature.

Configuration names are matched without regard to case, then used as the
model spells them.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from ..base import AdapterResult, AdapterResultStatus
from . import limits
from .com_utils import as_list, strip_op_prefix
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag

#: The scope words a tool takes besides configuration names.
THIS = "this"
ALL = "all"

#: ``swSetValueInConfiguration_e`` and ``swInConfigurationOpts_e`` agree on
#: these: this configuration, all of them, the ones named.
IN_THIS, IN_ALL, IN_NAMED = 1, 2, 3

#: ``swFeatureSuppressionAction_e``.
SUPPRESS_FEATURE, UNSUPPRESS_FEATURE = 0, 1

#: ``swComponentSuppressionState_e``: suppressed, and fully resolved.
COMPONENT_SUPPRESSED, COMPONENT_RESOLVED = 0, 2

#: What ``manage_configurations`` does.
ACTIONS = ("add", "activate", "rename", "delete")

#: ``swSetValueReturnStatus_e`` faults (0 is success), for messages.
SET_VALUE_FAULTS = {
    1: "SolidWorks failed to set it",
    2: "the value is invalid",
    3: "it is a driven (reference) dimension",
    4: "the model isn't loaded",
    5: "its feature is frozen",
}

#: A scope: ``"this"``, ``"all"``, configuration names, or None (none given).
Scope = str | list[str] | None


# ---- scopes (pure) -----------------------------------------------------------


def read_scope(value: Any) -> Scope:
    """A tool's ``configurations`` as a scope: None, ``"this"``, ``"all"`` or names.

    Args:
        value: None, a string (``"this"``, ``"all"`` or one name) or a list
            of names (``["this"]`` and ``["all"]`` count as the words).

    Returns:
        Scope: The scope; names stripped and without repeats.

    Raises:
        ValueError: Nothing named, or a word inside a list of names.
    """
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    names = list(
        dict.fromkeys(str(item).strip() for item in items if str(item).strip())
    )
    if not names:
        raise ValueError('configurations is empty: give "this", "all" or names.')
    words = [name for name in names if name.lower() in (THIS, ALL)]
    if words and len(names) > 1:
        raise ValueError(
            f'"{words[0].lower()}" goes alone in configurations, not with names.'
        )
    return words[0].lower() if words else names


def spelled(name: str, names: list[str]) -> str | None:
    """``name`` as the model spells it (matched without case), or None."""
    wanted = name.strip().casefold()
    return next((known for known in names if known.casefold() == wanted), None)


def resolve(scope: Scope, names: list[str], active: str | None) -> list[str]:
    """The configurations ``scope`` reaches, as the model spells them.

    Args:
        scope: A scope (:func:`read_scope`); None means the active one.
        names: The model's configurations.
        active: The active configuration.

    Returns:
        list[str]: The configurations, in the order given (the model's for
        ``"all"``).

    Raises:
        LookupError: A name the model doesn't have (the message lists the
            model's), or no active configuration to read.
    """
    if scope is None or scope == THIS:
        if not active:
            raise LookupError("The active configuration can't be read.")
        return [active]
    if scope == ALL:
        return list(names)
    found = {name: spelled(name, names) for name in scope}
    missing = [name for name, known in found.items() if known is None]
    if missing:
        raise LookupError(
            f"Configuration(s) not found: {', '.join(missing)}. The model has: "
            f"{', '.join(names) or 'none'} (list_configurations names them)."
        )
    return list(dict.fromkeys(cast("str", known) for known in found.values()))


def option(scope: Scope, reached: list[str]) -> tuple[int, list[str] | None]:
    """The SolidWorks configuration option for ``scope``, and the names it takes."""
    if scope is None or scope == THIS:
        return IN_THIS, None
    if scope == ALL:
        return IN_ALL, None
    return IN_NAMED, list(reached)


def manage_problem(
    action: str,
    name: str,
    new_name: str | None,
    names: list[str],
    active: str | None,
) -> str | None:
    """Why ``manage_configurations`` can't do this, before anything changes; None if it can."""
    if action not in ACTIONS:
        return f"Unknown action {action!r}; use add, activate, rename or delete."
    known = spelled(name, names)
    if action == "add":
        if known is None:
            return None
        return (
            f"Configuration {known!r} already exists; activate it, or add one "
            "with another name."
        )
    if known is None:
        return (
            f"Configuration {name!r} not found. The model has: "
            f"{', '.join(names) or 'none'}."
        )
    if action == "rename":
        if not new_name or not new_name.strip():
            return "rename needs new_name."
        clash = spelled(new_name, names)
        if clash is not None and clash != known:
            return f"Configuration {clash!r} already exists; pick another new_name."
    if action == "delete" and known == active:
        return (
            f"{known!r} is the active configuration, which SolidWorks can't "
            "delete; activate another first."
        )
    return None


# ---- COM reads ---------------------------------------------------------------


def names_array(names: list[str]) -> Any:
    """``VARIANT(VT_ARRAY | VT_BSTR, names)``; the list itself without pywin32."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return list(names)
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, list(names))


def names_of(adapter: Any, model: Any) -> list[str]:
    """The model's configuration names (``GetConfigurationNames``, a method or a property)."""
    raw = _attempt(
        adapter, lambda: adapter._get_attr_or_call(model, "GetConfigurationNames")
    )
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    return [str(name) for name in as_list(raw)]


def active_of(adapter: Any, model: Any) -> str | None:
    """The active configuration's name, from ``ConfigurationManager.ActiveConfiguration``."""
    manager = _attempt(adapter, lambda: model.ConfigurationManager)
    config = _attempt(adapter, lambda: manager.ActiveConfiguration) if manager else None
    name = _attempt(adapter, lambda: config.Name) if config is not None else None
    return name if isinstance(name, str) and name else None


def show(adapter: Any, model: Any, name: str) -> None:
    """Activate configuration ``name`` (``ShowConfiguration2``) unless it is active.

    Raises:
        RuntimeError: SolidWorks left another one active.
    """
    if active_of(adapter, model) == name:
        return
    _attempt(adapter, lambda: model.ShowConfiguration2(name))
    now = active_of(adapter, model)
    if now != name:
        raise RuntimeError(
            f"SolidWorks didn't activate configuration {name!r}; {now!r} is active."
        )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _flag_value(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    return None


def dimension_values(
    adapter: Any, dimension: Any, names: list[str]
) -> dict[str, float | None]:
    """A dimension's system value (m, rad or a count) in each named configuration.

    ``GetSystemValue3(3, names)`` answers for all at once; when it can't be
    read, ``GetSystemValue2(name)`` is asked one configuration at a time.
    None where neither reads.
    """
    _flag(adapter, dimension, "GetSystemValue3", "GetSystemValue2")
    read = as_list(
        _attempt(
            adapter, lambda: dimension.GetSystemValue3(IN_NAMED, names_array(names))
        )
    )
    values = [_number(value) for value in read]
    if len(values) == len(names) and None not in values:
        return dict(zip(names, values, strict=True))
    return {
        name: _number(_attempt(adapter, lambda n=name: dimension.GetSystemValue2(n)))
        for name in names
    }


def read_dimension(
    adapter: Any, model: Any, dimension: Any, scope: Scope
) -> dict[str, float | None]:
    """A dimension's system value in each configuration ``scope`` reaches."""
    reached = resolve(scope, names_of(adapter, model), active_of(adapter, model))
    return dimension_values(adapter, dimension, reached)


def _write_dimension(
    adapter: Any,
    dimension: Any,
    name: str,
    target: float,
    which: int,
    named: list[str] | None,
) -> None:
    """One ``SetSystemValue3`` call; its exception or fault status raised."""
    status, error = adapter._attempt_with_error(
        lambda: dimension.SetSystemValue3(
            target, which, names_array(named) if named else None
        )
    )
    if error is not None:
        raise RuntimeError(f"SolidWorks refused to set dimension {name!r}: {error}")
    counted = isinstance(status, int) and not isinstance(status, bool)
    fault = SET_VALUE_FAULTS.get(cast("int", status)) if counted else None
    if fault:
        raise ValueError(f"Dimension {name!r} wasn't set: {fault}.")


def _kept(values: dict[str, float | None], target: float) -> list[str]:
    """The configurations whose value read back isn't ``target``."""
    return [
        config
        for config, value in values.items()
        if value is not None
        and not math.isclose(value, target, rel_tol=1e-9, abs_tol=1e-12)
    ]


def set_dimension(
    adapter: Any, model: Any, dimension: Any, name: str, target: float, scope: Scope
) -> dict[str, float | None]:
    """Set a dimension to ``target`` (system units) in the configurations ``scope`` reaches.

    ``SetSystemValue3`` writes it; the model is rebuilt (``EditRebuild3``)
    and the value read back in each configuration reached. A configuration
    still at its old value is then written again by its name alone (option
    3, one name: the call that set an inactive configuration live), and read
    back once more. Live on SOLIDWORKS 2026 (2026-12-19), option 2 ("all")
    set the active configuration but left one that held its own value (set
    there by name before) as it was.

    Args:
        adapter: A connected adapter.
        model: The active part or assembly.
        dimension: Its ``IDimension``.
        name: The dimension's full name, for messages.
        target: The value in system units: metres, radians or a count.
        scope: Where (:func:`read_scope`); None is the active configuration.

    Returns:
        dict[str, float | None]: Each configuration reached and its system
        value afterwards (None when unreadable).

    Raises:
        LookupError: A configuration the model doesn't have.
        ValueError: SolidWorks' status says why it didn't set it.
        RuntimeError: SolidWorks refused the call, or kept the old value even
            when asked by name.
    """
    reached = resolve(scope, names_of(adapter, model), active_of(adapter, model))
    which, named = option(scope, reached)
    _flag(adapter, dimension, "SetSystemValue3")
    _write_dimension(adapter, dimension, name, target, which, named)
    _attempt(adapter, lambda: model.EditRebuild3())
    after = dimension_values(adapter, dimension, reached)
    kept = _kept(after, target)
    if kept:
        for config in kept:
            _write_dimension(adapter, dimension, name, target, IN_NAMED, [config])
        _attempt(adapter, lambda: model.EditRebuild3())
        after = dimension_values(adapter, dimension, reached)
        kept = _kept(after, target)
    if not kept:
        return after
    took = [c for c, v in after.items() if v is not None and c not in kept]
    if took:
        raise RuntimeError(
            f"SolidWorks set dimension {name!r} in {', '.join(took)} but kept it "
            f"as it was in {', '.join(kept)}, also when set there by name."
        )
    raise RuntimeError(
        f"SolidWorks kept dimension {name!r} as it was in {', '.join(kept)}: "
        "it may be a driven (reference) dimension, or set by an equation or "
        "a design table."
    )


# ---- suppression -------------------------------------------------------------


def find_component(adapter: Any, model: Any, name: str) -> Any:
    """The assembly's component called ``name`` (``component_visibility.find``), or None."""
    from . import component_visibility

    try:
        return component_visibility.find(adapter, model, [name])[name]
    except LookupError:
        return None


def feature_states(
    adapter: Any, feature: Any, names: list[str]
) -> dict[str, bool | None]:
    """Whether ``feature`` is suppressed in each named configuration (``IsSuppressed2``)."""
    _flag(adapter, feature, "IsSuppressed2")
    read = as_list(
        _attempt(adapter, lambda: feature.IsSuppressed2(IN_NAMED, names_array(names)))
    )
    if len(read) != len(names):
        return dict.fromkeys(names)
    return {name: _flag_value(value) for name, value in zip(names, read, strict=True)}


def component_suppressed(adapter: Any, component: Any) -> bool | None:
    """Whether a component is suppressed in the active configuration (``GetSuppression2``)."""
    _flag(adapter, component, "GetSuppression2", "SetSuppression2")
    state = _attempt(adapter, lambda: component.GetSuppression2())
    if isinstance(state, bool) or not isinstance(state, int):
        return None
    return state == COMPONENT_SUPPRESSED


def _left_as_it_was(name: str, suppress: bool, configs: list[str]) -> RuntimeError:
    state = "unsuppressed" if suppress else "suppressed"
    return RuntimeError(
        f"SolidWorks left {name} {state} in {', '.join(configs)}; the call was "
        "accepted but the state did not change."
    )


def suppress_feature(
    adapter: Any, model: Any, name: str, suppress: bool, scope: Scope
) -> dict[str, Any]:
    """Suppress or unsuppress a feature or mate in the configurations ``scope`` reaches.

    Returns:
        dict[str, Any]: ``feature``, ``kind`` ("feature"), ``requested``,
        ``suppressed`` and ``was_suppressed`` (in the active configuration;
        None when it wasn't reached or can't be read), ``configurations``
        (those reached) and ``by_configuration`` (each one's state after).

    Raises:
        LookupError: No such feature, or a configuration the model doesn't have.
        RuntimeError: SolidWorks refused, or left it as it was.
    """
    active = active_of(adapter, model)
    reached = resolve(scope, names_of(adapter, model), active)
    bare = name.split("@", 1)[0]
    feature = _attempt(adapter, lambda: model.FeatureByName(bare))
    if not feature:
        raise LookupError(f"Feature not found: {name}")
    before = feature_states(adapter, feature, reached)
    which, named = option(scope, reached)
    _flag(adapter, feature, "SetSuppression2")
    took = _attempt(
        adapter,
        lambda: feature.SetSuppression2(
            SUPPRESS_FEATURE if suppress else UNSUPPRESS_FEATURE,
            which,
            names_array(named) if named else None,
        ),
    )
    _attempt(adapter, lambda: model.EditRebuild3())
    # The dispatch held above can go stale across a rebuild.
    refreshed = _attempt(adapter, lambda: model.FeatureByName(bare)) or feature
    after = feature_states(adapter, refreshed, reached)
    wrong = [c for c, state in after.items() if state is not None and state != suppress]
    unread = all(state is None for state in after.values())
    if wrong or (not took and unread):
        raise _left_as_it_was(name, suppress, wrong or reached)
    return {
        "feature": name,
        "kind": "feature",
        "requested": suppress,
        "suppressed": after.get(active or ""),
        "was_suppressed": before.get(active or ""),
        "configurations": reached,
        "by_configuration": after,
    }


def suppress_component(
    adapter: Any, model: Any, name: str, suppress: bool, scope: Scope
) -> dict[str, Any]:
    """Suppress or resolve a component in each configuration ``scope`` reaches.

    Each configuration is activated in turn (the component's calls act on
    the active one), and the one that was active is activated again, also
    after a failure.

    Returns:
        dict[str, Any]: As :func:`suppress_feature`, with ``kind``
        "component", and a ``warning`` when SolidWorks didn't go back to the
        configuration that was active.

    Raises:
        LookupError: A configuration the model doesn't have, or the
            component went missing.
        RuntimeError: A configuration wouldn't activate, or SolidWorks left
            the component as it was.
    """
    from . import component_visibility

    active = active_of(adapter, model)
    reached = resolve(scope, names_of(adapter, model), active)
    states: dict[str, bool | None] = {}
    was: bool | None = None
    try:
        for config in reached:
            limits.check(f"suppressing {name} in each configuration")
            show(adapter, model, config)
            # Found again in each configuration: a dispatch from another may be stale.
            component = component_visibility.find(adapter, model, [name])[name]
            before = component_suppressed(adapter, component)
            if config == active:
                was = before
            if before is not suppress:
                _attempt(
                    adapter,
                    lambda c=component: c.SetSuppression2(
                        COMPONENT_SUPPRESSED if suppress else COMPONENT_RESOLVED
                    ),
                )
                _attempt(adapter, lambda: model.EditRebuild3())
            states[config] = component_suppressed(adapter, component)
    finally:
        if active is not None:
            _attempt(adapter, lambda: show(adapter, model, active))
    wrong = [
        c for c, state in states.items() if state is not None and state != suppress
    ]
    if wrong:
        raise _left_as_it_was(name, suppress, wrong)
    done: dict[str, Any] = {
        "feature": name,
        "kind": "component",
        "requested": suppress,
        "suppressed": states.get(active or ""),
        "was_suppressed": was,
        "configurations": reached,
        "by_configuration": states,
    }
    now = active_of(adapter, model)
    if now != active:
        done["warning"] = (
            f"SolidWorks stayed in configuration {now!r}; activate {active!r} "
            "with manage_configurations."
        )
    return done


def set_suppression(
    adapter: Any,
    model: Any,
    name: str,
    suppress: bool,
    scope: Scope,
    assembly: bool,
    in_active: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Suppress or unsuppress ``name``: a component of an assembly, else a feature or mate.

    Args:
        adapter: A connected adapter.
        model: The active document.
        name: A component (in an assembly), feature or mate name.
        suppress: True suppresses, False unsuppresses.
        scope: Where (:func:`read_scope`); None is the active configuration.
        assembly: Whether ``model`` is an assembly (only then are its
            components looked for).
        in_active: The feature path without a scope (``EditSuppress2`` on
            the selected feature, in the active configuration), as before
            ``configurations`` existed.

    Returns:
        dict[str, Any]: :func:`suppress_component`'s, :func:`suppress_feature`'s
        or ``in_active``'s reply.
    """
    if assembly and find_component(adapter, model, name) is not None:
        return suppress_component(adapter, model, name, suppress, scope)
    if scope is None:
        return in_active()
    return suppress_feature(adapter, model, name, suppress, scope)


# ---- managing ----------------------------------------------------------------


def manage(
    adapter: Any, model: Any, action: str, name: str, new_name: str | None = None
) -> dict[str, Any]:
    """Add, activate, rename or delete a configuration, and read the result back.

    Returns:
        dict[str, Any]: ``action``, ``configuration`` (its name now),
        ``active``, ``previously_active`` and ``configurations`` (every name).

    Raises:
        ValueError: :func:`manage_problem`'s refusal; nothing was called.
        RuntimeError: SolidWorks didn't do it (read back).
    """
    names = names_of(adapter, model)
    before = active_of(adapter, model)
    problem = manage_problem(action, name, new_name, names, before)
    if problem:
        raise ValueError(problem)
    target = name.strip() if action == "add" else cast("str", spelled(name, names))
    if action == "add":
        _, error = adapter._attempt_with_error(
            lambda: model.AddConfiguration3(target, "", "", 0)
        )
        if spelled(target, names_of(adapter, model)) is None:
            raise RuntimeError(
                f"SolidWorks didn't add configuration {target!r}"
                + (f": {error}" if error else ".")
            )
        show(adapter, model, target)
    elif action == "activate":
        show(adapter, model, target)
    elif action == "rename":
        renamed = cast("str", new_name).strip()
        config = _attempt(adapter, lambda: model.GetConfigurationByName(target))
        _, error = adapter._attempt_with_error(lambda: setattr(config, "Name", renamed))
        if renamed not in names_of(adapter, model):
            raise RuntimeError(
                f"SolidWorks kept the name {target!r}"
                + (f": {error}" if error else ".")
            )
        target = renamed
    else:
        _attempt(adapter, lambda: model.DeleteConfiguration2(target))
        if spelled(target, names_of(adapter, model)) is not None:
            raise RuntimeError(f"SolidWorks kept configuration {target!r}.")
    return {
        "action": action,
        "configuration": target,
        "active": active_of(adapter, model),
        "previously_active": before,
        "configurations": names_of(adapter, model),
    }


#: ``swDocumentTypes_e``: part and assembly.
_PART, _ASSEMBLY = 1, 2


class SolidWorksConfigurationsMixin:
    """``manage_configurations``; the per-configuration values live in ``io`` and ``features``."""

    if TYPE_CHECKING:
        currentModel: Any

        def _handle_com_operation(
            self, operation_name: str, operation: Callable[..., Any], *args: Any
        ) -> AdapterResult[Any]: ...

    async def manage_configurations(
        self, action: str, name: str, new_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add, activate, rename or delete a configuration of the active part or assembly.

        See :func:`manage`; a malformed request is refused before SolidWorks
        is called.
        """
        from .io import _doc_type

        if not self.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        if action not in ACTIONS:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Unknown action {action!r}; use add, activate, rename or delete.",
            )
        if _doc_type(self) not in (_PART, _ASSEMBLY):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="manage_configurations needs an active part or assembly.",
            )
        result = cast(
            "AdapterResult[dict[str, Any]]",
            self._handle_com_operation(
                "manage_configurations",
                lambda: manage(self, self.currentModel, action, name, new_name),
            ),
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, "manage_configurations")
        return result
