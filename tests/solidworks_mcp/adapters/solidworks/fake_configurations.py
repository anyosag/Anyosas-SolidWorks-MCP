"""A part or assembly with configurations, for the ``configurations`` module's tests.

Each configuration keeps its own dimension values, feature suppression and
component suppression, as SolidWorks does. The COM calls answer as
``configurations.py``'s docstring says SolidWorks does: ``AddConfiguration3``
activates the new configuration, ``ShowConfiguration2`` returns False for the
one already active, and a component's calls act on the active configuration.
"""

from __future__ import annotations

from typing import Any

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus

#: ``swDocumentTypes_e``.
PART, ASSEMBLY, DRAWING = 1, 2, 3


class Config:
    """An ``IConfiguration``: its ``Name`` renames it in its model."""

    def __init__(self, model: FakeModel, name: str) -> None:
        self._model = model
        self._name = name

    @property
    def Name(self) -> str:  # noqa: N802 - COM name
        return self._name

    @Name.setter
    def Name(self, value: str) -> None:  # noqa: N802 - COM name
        if not self._model.renames:
            raise RuntimeError("Name is read-only here")
        self._model.rename(self._name, value)
        self._name = value


class Dimension:
    """An ``IDimension`` holding a system value per configuration.

    As measured live (2026-12-19): a value set in one configuration of
    several (option 1 or 3) is that configuration's own, and option 2 ("all")
    leaves configurations with their own value as they were.
    """

    def __init__(self, model: FakeModel, value: float, kind: int = 0) -> None:
        self.model = model
        self.values = dict.fromkeys(model.names, value)
        self.kind = kind
        self.status: Any = 0
        self.keeps = False
        self.reads3 = True
        #: Configurations holding their own value.
        self.own: set[str] = set()
        #: Configurations SolidWorks won't change at all.
        self.stuck: set[str] = set()
        self.calls: list[tuple[Any, ...]] = []

    def GetType(self) -> int:  # noqa: N802 - COM name
        return self.kind

    @property
    def SystemValue(self) -> float:  # noqa: N802 - COM name
        return self.values[self.model.active]

    @SystemValue.setter
    def SystemValue(self, value: float) -> None:  # noqa: N802 - COM name
        self.values[self.model.active] = value

    def SetSystemValue3(self, value: float, which: int, names: Any) -> Any:  # noqa: N802
        self.calls.append(("SetSystemValue3", value, which, names))
        if isinstance(self.status, Exception):
            raise self.status
        if self.keeps:
            return self.status
        every = [name for name in self.model.names if name not in self.own]
        targets = {1: [self.model.active], 2: every}.get(which, list(names or []))
        for name in targets:
            if name in self.stuck:
                continue
            self.values[name] = value
            if which != 2 and len(self.model.names) > 1:
                self.own.add(name)
        return self.status

    def GetSystemValue3(self, which: int, names: Any) -> Any:  # noqa: N802
        if not self.reads3:
            raise RuntimeError("Type mismatch")
        return tuple(self.values.get(name) for name in names)

    def GetSystemValue2(self, name: str) -> Any:  # noqa: N802 - COM name
        return self.values.get(name)


class Feature:
    """An ``IFeature`` (or a mate) suppressed per configuration."""

    def __init__(self, model: FakeModel, name: str) -> None:
        self.model = model
        self.Name = name
        self.suppressed: set[str] = set()
        self.takes = True
        self.reads = True
        self.answers: Any = True
        self.calls: list[tuple[Any, ...]] = []

    def SetSuppression2(self, action: int, which: int, names: Any) -> Any:  # noqa: N802
        self.calls.append((action, which, names))
        if self.takes:
            targets = {1: [self.model.active], 2: list(self.model.names)}.get(
                which, list(names or [])
            )
            for name in targets:
                if action == 0:
                    self.suppressed.add(name)
                else:
                    self.suppressed.discard(name)
        return self.answers

    def IsSuppressed2(self, which: int, names: Any) -> Any:  # noqa: N802
        if not self.reads:
            return None
        return tuple(name in self.suppressed for name in names)


class Component:
    """An ``IComponent2`` whose suppression is the active configuration's."""

    def __init__(self, model: FakeModel, name: str) -> None:
        self.model = model
        self.Name2 = name
        self.suppressed: set[str] = set()
        self.takes = True

    def GetSuppression2(self) -> Any:  # noqa: N802 - COM name
        return 0 if self.model.active in self.suppressed else 2

    def SetSuppression2(self, state: int) -> int:  # noqa: N802 - COM name
        self.model.calls.append(("SetSuppression2", self.Name2, state))
        if self.takes:
            if state == 0:
                self.suppressed.add(self.model.active)
            else:
                self.suppressed.discard(self.model.active)
        return 2


class FakeModel:
    """A document with configurations ``names``, ``active`` the first."""

    def __init__(self, names: list[str] | None = None, kind: int = PART) -> None:
        self.names = list(names or ["Default"])
        self.active = self.names[0]
        self.kind = kind
        self.features: dict[str, Feature] = {}
        self.components: list[Component] = []
        self.dimensions: dict[str, Dimension] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.rebuilds = 0
        self.adds = True
        self.renames = True
        self.deletes = True
        self.shows = True
        self.no_manager = False

    # -- configurations

    def GetType(self) -> int:  # noqa: N802 - COM name
        return self.kind

    def GetConfigurationNames(self) -> tuple[str, ...]:  # noqa: N802 - COM name
        return tuple(self.names)

    @property
    def ConfigurationManager(self) -> Any:  # noqa: N802 - COM name
        if self.no_manager:
            raise AttributeError("ConfigurationManager")
        return _Manager(self)

    def ShowConfiguration2(self, name: str) -> bool:  # noqa: N802 - COM name
        self.calls.append(("ShowConfiguration2", name))
        if name == self.active or name not in self.names or not self.shows:
            return False
        self.active = name
        return True

    def AddConfiguration3(  # noqa: N802 - COM name
        self, name: str, comment: str, alternate: str, options: int
    ) -> Any:
        self.calls.append(("AddConfiguration3", name, options))
        if not self.adds:
            return None
        self.names.append(name)
        for dimension in self.dimensions.values():
            dimension.values[name] = dimension.values[self.active]
        for feature in self.features.values():
            if self.active in feature.suppressed:
                feature.suppressed.add(name)
        for component in self.components:
            if self.active in component.suppressed:
                component.suppressed.add(name)
        self.active = name
        return Config(self, name)

    def GetConfigurationByName(self, name: str) -> Any:  # noqa: N802 - COM name
        return Config(self, name) if name in self.names else None

    def DeleteConfiguration2(self, name: str) -> bool:  # noqa: N802 - COM name
        self.calls.append(("DeleteConfiguration2", name))
        if not self.deletes or name == self.active:
            return False
        self.names.remove(name)
        return True

    def rename(self, old: str, new: str) -> None:
        self.names[self.names.index(old)] = new
        if self.active == old:
            self.active = new
        for dimension in self.dimensions.values():
            dimension.values[new] = dimension.values.pop(old)

    # -- what the configurations hold

    def add_dimension(self, name: str, value: float, kind: int = 0) -> Dimension:
        self.dimensions[name] = Dimension(self, value, kind)
        return self.dimensions[name]

    def add_feature(self, name: str) -> Feature:
        self.features[name] = Feature(self, name)
        return self.features[name]

    def add_component(self, name: str) -> Component:
        self.components.append(Component(self, name))
        return self.components[-1]

    def Parameter(self, name: str) -> Any:  # noqa: N802 - COM name
        return self.dimensions.get(name)

    def FeatureByName(self, name: str) -> Any:  # noqa: N802 - COM name
        return self.features.get(name)

    def GetComponents(self, top_level_only: bool) -> list[Component]:  # noqa: N802
        return list(self.components)

    def EditRebuild3(self) -> bool:  # noqa: N802 - COM name
        self.rebuilds += 1
        return True


class _Manager:
    """An ``IConfigurationManager``."""

    def __init__(self, model: FakeModel) -> None:
        self.model = model

    @property
    def ActiveConfiguration(self) -> Config:  # noqa: N802 - COM name
        return Config(self.model, self.model.active)


class FakeAdapter:
    """The adapter calls the module makes, without COM."""

    def __init__(self, model: FakeModel | None = None) -> None:
        self.currentModel = model
        self.operations: list[str] = []

    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001 - as the real adapter does
            return default

    def _attempt_with_error(self, fn: Any) -> tuple[Any, Exception | None]:
        try:
            return fn(), None
        except Exception as exc:  # noqa: BLE001 - as the real adapter does
            return None, exc

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name, None)
        return value() if callable(value) else value

    def _handle_com_operation(self, name: str, fn: Any) -> AdapterResult[Any]:
        self.operations.append(name)
        try:
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=fn())
        except Exception as exc:  # noqa: BLE001 - as the real adapter does
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error=f"Error in {name}: {exc}"
            )
