# COM API Pitfalls for LLM Agents

This page documents hard-won lessons from debugging the SolidWorks COM bridge.
If you are an AI coding assistant (Claude, GPT-4, Gemini, Copilot, etc.) working on this codebase,
**read this page before touching any COM-related code**.
Every entry below caused a real runtime failure that required hours to diagnose.

!!! tip "For LLM agents"
    The patterns here are not obvious from the SolidWorks API docs alone.
    They are the delta between "what the documentation says" and "what actually works"
    under pywin32 late-binding on SW 2025/2026.

!!! note "Using the server, not changing it?"
    This page is for changing the COM code. For how an agent should *use* the
    tools (build order, units, selection, known limits), see the
    [Agent Skill](agent-skill.md).

---

## 1. `SelectByID2` — `Callout` must be `VT_DISPATCH` null, not `None`

**Symptom:** `(-2147352571, 'Type mismatch.', None, 8)` when calling `SelectByID2`.

**Root cause:** The `Callout` parameter (8th argument, type `VT_DISPATCH`) expects a COM
null pointer, not a Python `None`. Python `None` marshals as `VT_NULL` which SolidWorks
rejects with `DISP_E_TYPEMISMATCH`.

**Fix:**

```python
import pythoncom
import win32com.client as _win32com

null_callout = _win32com.VARIANT(pythoncom.VT_DISPATCH, None)
model.Extension.SelectByID2(
    "",
    "EDGE",
    x,
    y,
    z,
    append,
    mark,
    null_callout,  # <- NOT plain None
    0,
)
```

**Applies to:** Every call to `SelectByID2` or `SelectByID` that doesn't need a real callout object.
The same issue occurs for `FACE`, `EDGE`, `VERTEX`, and other entity types.

---

## 2. `InsertFeatureChamfer` lives on `IFeatureManager`, not `IModelDocExtension`

**Symptom:** `<unknown>.InsertFeatureChamfer` error when calling through `model.Extension`.

**Root cause:** `InsertFeatureChamfer` (DISPID 83) is a method of `IFeatureManager`, not
`IModelDocExtension`. Routing it through `model.Extension` causes `DISP_E_MEMBERNOTFOUND`.

**Fix:**

```python
import math

fm = model.FeatureManager  # IFeatureManager (property access, no parens)
feature = fm.InsertFeatureChamfer(
    1,  # Options
    1,  # ChamferType = swChamferEqualDistance
    distance_m,  # Width in metres
    math.pi / 4,  # Angle (45 degrees)
    0.0,  # OtherDist (unused for equal-distance)
    0.0,
    0.0,
    0.0,  # VertexChamDist1, 2, 3 (unused)
)
```

**Applies to:** Any chamfer feature creation. Do not use `model.Extension.InsertFeatureChamfer`.

---

## 3. `ForceRebuild3` must run before coordinate-based edge/face selection

**Symptom:** `SelectByID2("", "EDGE", x, y, z, ...)` returns `False` even when the coordinate
is geometrically on an edge.

**Root cause:** After creating a feature (revolve, cut, extrude), the new edges are not
tessellated until the model is explicitly rebuilt. `SelectByID2` uses the tessellated mesh to
find nearby entities; without it, the edge does not exist in the selection index.

**Fix:** Call `ForceRebuild3(True)` before the first coordinate-based selection in any
feature operation:

```python
model.ForceRebuild3(True)  # True = top-level only (faster); False = deep rebuild
model.Extension.SelectByID2("", "EDGE", x, y, z, False, 0, null_callout, 0)
```

**Only needed once** per feature-creation sequence, before the first `SelectByID2` call.

---

## 4. `GetTessellation` is on `IFace2`, not on `IEdge`

**Symptom:** `<source>.GetTessellation` error when iterating `body.GetEdges()` and calling
`edge.GetTessellation(tol)`.

**Root cause:** `GetTessellation` is a method of `IFace2` (face objects), not `IEdge`.
Edge objects do not have a tessellation method accessible via late binding.

**What to use instead for edge sampling:** `IEdge.GetCurveParams2` (property, no parens) returns
`[t0, t1, ...]`; then use the `ICurve` returned by `IEdge.GetCurve` and call
`curve.Evaluate2(t, 0)` to sample points.

```python
params = edge.GetCurveParams2  # property — no ()
curve = edge.GetCurve  # property — no ()
t0, t1 = float(params[0]), float(params[1])
pt = curve.Evaluate2((t0 + t1) / 2, 0)  # midpoint
```

But prefer `SelectByID2` with coordinates over body traversal — it is faster and more reliable.

---

## 5. Zero-arg COM methods accessed without `()` in late binding

**Symptom:** `TypeError: 'str' object is not callable` or `TypeError: 'tuple' object is not callable`.

**Root cause:** Under pywin32 late binding, zero-argument COM methods are returned as their
result value (property-style), not as callable objects. Calling `()` on the result tries to
invoke the returned value (a string, tuple, etc.) as a function.

**Examples:**

```python
# WRONG
title = model.GetTitle()  # TypeError: 'str' is not callable
params = edge.GetCurveParams2()  # TypeError: 'tuple' is not callable

# CORRECT
title = model.GetTitle  # returns the string directly
params = edge.GetCurveParams2  # returns the tuple directly
```

**Rule:** Any SW method with no parameters must be accessed **without** `()`.
The `sw_type_info.flag_methods` system handles which names are treated as methods vs properties.
Check `gen_py` (`IEdge`, `IModelDoc2`, etc.) to see whether a name is a `def` (method) or
in `_prop_map_get_` (property).

---

## 6. `FeatureChamfer(Width, Angle, Flip)` returns `int`, not `IFeature`

**Symptom:** Checking `if not feature:` fails even on success; `feature.Name` crashes.

**Root cause:** `IModelDoc2.FeatureChamfer(Width, Angle, Flip)` (DISPID 65583) returns
`VT_I4` (an integer): `1` on success, `0` on failure. It does **not** return an `IFeature`.
Code that treats the return value as a COM object will fail.

**Fix:** Use `IFeatureManager.InsertFeatureChamfer` (see pitfall #2) which returns a proper
`IFeature`. If you must use the `IModelDoc2` variant as a fallback, check the int:

```python
result_int = model.FeatureChamfer(width_m, math.pi / 4, False)
if not result_int:
    raise Exception("FeatureChamfer returned 0 (failure)")
# result_int is now 1 (truthy), not an IFeature
```

---

## 7. `IModelDoc2.FeatureFillet3` on SW 2025+ returns `int`, not `IFeature`

**Symptom:** `feature.Name` raises `AttributeError: int object has no attribute Name`.

**Root cause:** Starting with SW 2025 (major version ≥ 33), `IModelDoc2.FeatureFillet3`
returns `VT_I4` (1 = success, 0 = failure), not an `IFeature` dispatch object.
The older `IFeatureManager.FeatureFillet3` still returns `IFeature` on older builds.

**Fix:** Branch on SW major version:

```python
rev = adapter.swApp.RevisionNumber
major = int(str(rev).split(".")[0])

if major >= 33:
    result_code = model.FeatureFillet3(
        radius_m, True, 0, False, 0, 0, None, False, False
    )
    if not result_code:
        raise Exception("FeatureFillet3 returned 0")
    # Feature exists but IFeature reference is not available; name defaults to "Fillet"
else:
    feature = model.FeatureManager.FeatureFillet3(radius_m, 0, 0, 0, 0, ...)
    if not feature:
        raise Exception("FeatureFillet3 returned None")
    name = feature.Name
```

---

## 8. The `<unknown>.<Method>` error pattern

**Symptom:** Error message like `<unknown>.InsertFeatureChamfer` or `GetEdges.GetTessellation`.

**Root cause:** This is pywin32's error format when `IDispatch.GetIdsOfNames` returns
`DISP_E_MEMBERNOTFOUND` for a method name. It means you are calling a method on the **wrong COM
interface** — the COM object does not know that method name.

**The format:** `<ProgId>.<MethodName>` where `<ProgId>` is how pywin32 identified the object
(`<unknown>` if it has no registered ProgId, or a method name if the object was returned from a call).

**How to diagnose:**
1. Check the gen_py file for which class owns the method (search for `def MethodName`).
2. Confirm the class name printed near the `def` is the interface you are calling through.
3. If they differ, navigate through the correct property chain to reach the right interface.

---

## 9. `InsertRefPlane` for face sketches is more reliable than `SelectByID2 FACE`

**Symptom:** Sketch placed via `SelectByID2 FACE` fails after a parametric cut operation
because the face topology name has changed and the new face isn't found.

**Fix:** Create an offset reference plane from a named plane (e.g. Top Plane) and open a
sketch on that instead:

```python
top_plane = model.FeatureByName("Top Plane") or model.FeatureByName("Planta")
top_plane.Select2(False, 0)
# swRefPlaneReferenceConstraints_Distance = 8
offset_feat = model.FeatureManager.InsertRefPlane(8, offset_m, 0, 0.0, 0, 0.0)
offset_feat.Select2(False, 0)
sketch = model.SketchManager.InsertSketch(True)
```

See [`build_yoke_female_artifact.py`](../getting-started/tutorial-parts/build_yoke_female_artifact.py)
for a full working implementation.

---

## 10. `ThroughAll` vs `ThroughAllBoth` for mid-plane sketches

**Symptom:** A cut extruded from a mid-plane sketch (e.g. Top plane at Y=0) only cuts
in one direction, leaving half the material untouched.

**Root cause:** `swEndCondThroughAll` (value `1`) cuts only in Direction 1 from the sketch
plane. When the sketch is at Y=0 and the body extends from Y=-10 to Y=+10, Direction 1 goes
to Y=+10 but Direction 2 is not cut.

**Fix:** Pass `end_condition="ThroughAllBoth"`, or `"ThroughAll"` with
`both_directions=True`:

```python
await adapter.create_cut_extrude(ExtrusionParameters(end_condition="ThroughAllBoth"))
```

The adapter builds this as a double-ended cut (`Sd=False`, `T1=T2=swEndCondThroughAll`).
A single-ended `FeatureCut4` with `T1=swEndCondThroughAllBoth` (value `9`) returns no
feature on SolidWorks 2026 for a valid closed sketch, so the adapter only tries it as a
fallback.

---

## 11. `GetType()` resolves as a property, not a method, on a freshly-fetched `ActiveDoc`

**Symptom:** `TypeError: 'int' object is not callable` when calling `document.GetType()` —
but the *identical* call on a document just returned by `OpenDoc6`/`NewDocument` works fine.
If this exception is caught by a broad `except Exception: return default` (e.g. this
codebase's `_attempt` helper), the failure is silent: the caller just sees `doc_type == 0`
and takes the wrong branch (e.g. treating an Assembly as unrecognized).

**Root cause:** Late-bound COM dispatch resolves an unknown member name speculatively —
sometimes as a callable method wrapper, sometimes by eagerly invoking it and returning the
*value* (property semantics). Which one you get depends on whether the specific dispatch
object has been flagged for its real interface via `sw_type_info.flag_doc`/`flag_methods`
(`_FlagAsMethod`). A document object returned directly by `OpenDoc6` in this codebase's
adapter is flagged immediately after open. A document re-fetched via `swApp.ActiveDoc` in a
later call (e.g. a resync-before-traversal step) is a **new, unflagged** dispatch wrapping
the same underlying document — `GetType` on it resolves as a property, and calling it with
`()` tries to call the returned `int`.

**Fix:** Never call a zero-arg accessor on a document/feature/component with bare
parentheses unless you know it has just been flagged. Route through the existing
`_get_attr_or_call(obj, "MethodName")` helper, which handles both property and method
resolution:

```python
doc_type = adapter._attempt(
    lambda: int(adapter._get_attr_or_call(document, "GetType") or 0), default=0
)
```

Found and fixed 2026-08-11 while verifying assembly-aware `list_features`
(`_FeatureSelectionService.list_features` in `pywin32_adapter.py`) against a live
SolidWorks session — see `openspec/changes/archive/2026-10-30-assembly-aware-list-features/`.

## 12. `IComponent2.GetModelDoc2` raises "Member not found" unless `IComponent2` is flagged first

**Symptom:** `pywintypes.com_error: (-2147352573, 'Member not found.', None, None)` when
calling `component.GetModelDoc2()` on an `IComponent2` object returned by
`IAssemblyDoc.GetComponents`, even though `getattr(component, "GetModelDoc2", None)`
returns something that looks callable.

**Root cause:** Same late-binding ambiguity as #11 and #5, but manifesting as a COM error
instead of a Python `TypeError`: dynamic dispatch returns a speculative callable wrapper for
an attribute name it hasn't resolved a real DISPID for yet, and that wrapper only fails once
actually invoked. `IComponent2` is never flagged anywhere else in the traversal — components
come from `GetComponents`, not from `flag_doc` (which only knows about document-level
interfaces: `IPartDoc`/`IAssemblyDoc`/`IDrawingDoc`).

**Fix:** Flag the component for `IComponent2` before calling any of its methods:

```python
sw_type_info.flag_methods(component, "IComponent2")
resolved_doc = adapter._get_attr_or_call(component, "GetModelDoc2")
```

Found and fixed 2026-08-11 alongside #11, in the same live-verification pass. Before this
fix, every component in a real assembly resolved as `UnresolvedComponent` — the traversal
logic itself was correct (confirmed by unit tests against mock COM fakes), but nothing had
ever exercised it against a real, unflagged `IComponent2` dispatch until then. A reminder
that mock-adapter tests validate the *shape* of a fix, not COM binding behavior itself.

---

## 13. `ToolsCheckInterference2` cannot report a result under late binding

**Symptom:** the call either raises, or succeeds while telling you nothing — both
out-parameters come back `None` on an assembly that visibly interferes.

**Root cause:** `IAssemblyDoc::ToolsCheckInterference2` is declared `Sub` — it returns
nothing — and reports through two `ByRef` out-parameters, `PComp` and `PFace`. Under
pywin32 late binding there is no call form that populates them. Every variant, measured
against a two-component assembly built from the same part twice:

| Call form | Result |
|---|---|
| `pythoncom.Missing` for both out-params | `TypeError: Objects of type 'PyOleMissing' can not be converted to a COM VARIANT` |
| three arguments, out-params omitted | `com_error: (-2147352561, 'Parameter not optional.', None, None)` |
| plain Python `None` for both | `com_error: (-2147352571, 'Type mismatch.', None, 4)` |
| `VARIANT(VT_BYREF \| VT_ARRAY \| VT_DISPATCH, None)` | `com_error: (-2147352571, 'Type mismatch.', None, 4)` |
| component array as `LpComponents` | `com_error: (-2147417851, 'The server threw an exception.', None, None)` |
| `VARIANT(VT_BYREF \| VT_VARIANT, None)` for both | **accepted** — returns `None`, and `PComp.value` / `PFace.value` are both `None`, for an interfering *and* a non-interfering assembly alike |

The last row is the dangerous one: nothing raises, so it reads as a clean result.

**The mistake this invites:** treating the return value as a count.

```python
# WRONG — ToolsCheckInterference2 is a Sub; there is no return value to read.
raw = model.ToolsCheckInterference2(0, None, coincident, missing, missing)
count = int(raw[0]) if raw else 0  # -> 0, i.e. "no interference", always
```

An inspection routine that always answers "nothing found" is worse than one that
refuses, because a caller has no way to tell the two apart.

**Fix:** use the interference-detection manager instead. `GetInterferenceCount` is an
ordinary return value, so `0` is a measurement rather than a swallowed failure:

```python
manager = sw_type_info.flagged(
    assembly.InterferenceDetectionManager, "IInterferenceDetectionMgr"
)
manager.TreatCoincidenceAsInterference = False
manager.IncludeMultibodyPartInterferences = True
try:
    count = int(manager.GetInterferenceCount() or 0)
    interferences = manager.GetInterferences() if count else None
finally:
    manager.Done()  # leaves the assembly out of interference-display mode
```

Measured on the same two assemblies: two coincident copies of a 32000 mm³ block gave
`GetInterferenceCount() -> 1` and `GetInterferences()` a 1-tuple; moving one copy 100 mm
away gave `0` and `None`.

Call `Done()` from a `finally` — a failed read otherwise leaves the assembly in
interference-display mode.

Found 2026-08-14 while implementing `check_interference` against a live SolidWorks 2025
session (gen_py wrapper `83A33D31-…x0x33x0`).

**The manager shows on screen.** Until `Done()` the manager keeps the assembly in
SolidWorks' interference display, and a user saw Interference Detection come up at
every call, many in a row in a thread-phase sweep (2026-11-22). So `check_interference`
now finds the overlaps in the geometry kernel (`adapters/solidworks/interference.py`):

- each part component's solid bodies, `IComponent2.GetBodies2(0)`, which come in the
  part's coordinates;
- a temporary copy of each (`IBody2.Copy`), placed by the component's `Transform2`
  (`IMathUtility.CreateTransform`, `ApplyTransform`), as `rotation_clearance` places
  its copies;
- `Operations2(SWBODYINTERSECT)` on fresh copies of two placed bodies, since it
  consumes both. Each piece above 1e-6 mm³ is one interference, with its volume;
  `swBodyOperationSameToolAndTarget` (545) means two identical bodies, which share the
  whole body.

Boxes (`GetBodyBox`, placed) are compared first, so components apart cost no boolean.
The manager still runs, as above, for `coincident` (only it counts touching faces) and
when the kernel can't answer: a lightweight component, or an intersection that raises
or gives an error code other than no error, no intersection (1067), disjoint (5) or
empty (6). The reply's `method` says which ran, and its `note` why.

Boxes that only touch aren't intersected. To confirm live
(`tests/scripts/probe_interference.py` runs both on scratch assemblies): the counts
and volumes match the manager's; SolidWorks stays minimized with no PropertyManager;
and which code faces touching inside overlapping boxes give (a pin line to line in its
hole). If it is partial coincidence (1040), such assemblies fall back to the manager.

---

## 14. `IInterference.Components` is a property, not a method

**Symptom:** `AttributeError: GetInterferences.GetComponents`, or
`com_error: (-2147352562, 'Invalid number of parameters.', None, None)` from
`IGetComponents`.

**Root cause:** `IInterference` exposes its components as the **property**
`Components`. There is no `GetComponents()` on the interface at all, and
`IGetComponents(n)` — which the type library declares as taking a component count —
rejects that argument. Same late-binding member ambiguity as #5, reached from the
opposite direction.

**Fix:**

```python
item = sw_type_info.flagged(raw_interference, "IInterference")

volume_m3 = item.Volume  # property, cubic metres
component_count = item.GetComponentCount()  # method, takes ()
components = item.Components  # property — no (), and not GetComponents()

for component in components:
    name = sw_type_info.flagged(component, "IComponent2").Name2
```

`Volume` is worth reading: it is the overlap volume in cubic metres and makes an
independent check possible. Two exactly coincident copies of a 32000 mm³ part reported
`3.2000000000000005e-05` m³ — the whole part volume, as it must be.

Found 2026-08-14 alongside #13.

---

## 15. Default template slots are 8, 9 and 10 — slots 0–3 are empty

**Symptom:** `NewDocument` fails, or a new-document helper reports "failed to create"
with no further detail.

**Root cause:** `ISldWorks::GetUserPreferenceStringValue` returns an empty string for the
low slot numbers on SW 2025. Code that reads slot `0` or `1` for a template path passes
`""` straight into `NewDocument`, and every operation downstream of it fails at the first
step. Measured on SW 2025:

| Slot | Value |
|---|---|
| 0, 1, 2, 3 | `''` (empty) |
| 6 | `…\SOLIDWORKS 2025\templates\` (directory) |
| 7 | `…\lang\english\sheetformat` (directory) |
| **8** | `…\templates\Part.prtdot` |
| **9** | `…\templates\Assembly.asmdot` |
| **10** | `…\templates\Drawing.drwdot` |

**Fix:** probe the document-specific slot first and fall back, and check the extension
and that the file exists rather than trusting the first non-empty string:

```python
for index in (10, 1, 0, 2, 3):  # drawing; use (8, …) part, (9, …) assembly
    template = app.GetUserPreferenceStringValue(index)
    if template and template.lower().endswith(".drwdot") and os.path.exists(template):
        break
else:
    raise Exception("No drawing template configured in SolidWorks")
```

A fallback of the form `GetUserPreferenceStringValue(0).replace("Part", "Drawing")` is
worth calling out as a trap: on SW 2025 slot 0 is empty, so the replace runs on `""` and
produces `""`, and the failure surfaces far from its cause.

Found 2026-08-14 while implementing drawing-view placement against live SolidWorks 2025.

---

## 16. `AddComponent5` places nothing unless the component document is already loaded

**Symptom:** the call returns a component object, the assembly is unchanged, and nothing
raises.

**Root cause:** two independent failures that look identical.

1. The component document must be open in memory before it can be inserted. `OpenDoc6`
   has to run first.
2. `OpenDoc6`'s `errors`/`warnings` out-parameters must be **byref VARIANTs**. Passing
   `pythoncom.Missing` makes it return `None`, the document stays unloaded, and every
   `AddComponent` overload then does nothing — while still handing back a component
   object, so the return value looks like success. (Runbook item 1 in `CLAUDE.md` at the
   repository root recommends `pythoncom.Missing` for `OpenDoc6`; that works for opening a
   document to read it, but not on this path.)

A third cause produces the same silence: SolidWorks refuses to insert a part with no
solid body, again without raising.

**Fix:** load first with byref out-params, then verify by component count rather than by
the return value:

```python
def _byref_int():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


opened = app.OpenDoc6(path, doc_type, 1, "", _byref_int(), _byref_int())
if not opened:
    raise Exception(f"Could not load {path!r} — OpenDoc6 returned nothing.")

before = len(assembly.GetComponents(True) or ())
assembly.AddComponent5(path, 0, "", False, "", x_m, y_m, z_m)
after = len(assembly.GetComponents(True) or ())
if after <= before:
    raise Exception("Component was not inserted — check the part has a solid body.")
```

Found 2026-08-14 while implementing assembly component insertion against live
SolidWorks 2025.

---

## 17. Use `AddMate5` on SW 2025, not `AddMate3`

**Symptom:** older mate examples and third-party plans call `IAssemblyDoc::AddMate3`.

**What works:** `AddMate5` — 15 arguments, with `ErrorStatus` as a byref out-parameter
(use the same `_byref_int()` helper as #16). Verified live on SW 2025 by confirming the
mate moved geometry, not by its return value: snapshot every component's
`IComponent2::Transform2` before and after and compare. SolidWorks accepts a mate it then
ignores, so the return value alone does not tell you whether anything moved.

Found 2026-08-14 while implementing assembly mates against live SolidWorks 2025.

---

## 18. `InsertModelAnnotations3` inserts nothing — resolved

**Status: resolved 2026-10-17 on SW 2025.** Live-verified working sequence (used by
`insert_model_dimensions` in `adapters/solidworks/documentation.py`), per view:

1. `IDrawingDoc::ActivateView(name)`, `ClearSelection2(True)`
2. `SelectByID2(name, "DRAWINGVIEW", 0, 0, 0, False, 0, <VT_DISPATCH null>, 0)` (see #1)
3. `InsertModelAnnotations3(0 /* FromEntireModel */, 32768 | 131072 /* MarkedForDrawing |
   HoleWizardLocations */, False /* AllViews */, False, False, False /* UsePlacementInSketch */)`

`UsePlacementInSketch=False` is the ingredient: with it `True` SolidWorks copies sketch
positions, which on a drawing view lands every dimension *inside* the view outline, on
the part. Judge success from `IView::GetDisplayDimensionCount()` before/after, never from
the return value. Calling per view also imports the same model dimension into several
views; delete repeats (see #30) so each dimension appears once.

The original investigation, kept for reference:

**Symptom:** `IDrawingDoc::InsertModelAnnotations3` returns `None` and no dimensions
appear, on a drawing view of a part that carries a real sketch dimension.
`IView::GetDisplayDimensionCount()` stays `0`.

**What was tried**, all on SW 2025, all returning `None`:

- `Types` as `swInsertDimensions` (8) and as `swInsertDimensionsMarkedForDrawing` (32768),
  and the two OR'd together
- `AllViews` both `True` and `False`
- with the view selected via `SelectByID2(name, "DRAWINGVIEW", …)` — using a
  `VT_DISPATCH` null callout per #1, which is what makes the selection return `True` —
  and then activated with `ActivateView`, following the sequence in the official example
- against both a `*Front` and a `*Top` view, in case the dimension's sketch plane could
  not be shown in the chosen view
- against a part with an explicit sketch dimension added through
  `ISketchManager`, not just an undimensioned profile
- after `ForceRebuild3(True)`
- called raw rather than through a helper that swallows exceptions, confirming it
  genuinely returns `None` rather than raising

**Do not** infer a count from the return value if you get one: the method returns an
**array of inserted `IAnnotation` objects**, so `int(result)` is meaningless and
`len(result)` is the count. A reference implementation read it as an integer and
therefore always computed `0`.

Found 2026-08-14 while implementing drawing annotation against live SolidWorks 2025.

---

## 19. `IModelDoc2.FeatureChamferType` is a silent no-op — feature-count change is not proof of success

**Symptom:** The call returns cleanly (no exception, `VT_VOID`), a real feature named
e.g. `"Chamfer1"` of type `"Chamfer"` appears in the tree, unsuppressed, no error code —
but the model's geometry is byte-identical. No material was actually removed.

**Root cause:** `IModelDoc2.FeatureChamferType(ChamferType, Width, Angle, Flip, OtherDist,
VertexChamDist1, VertexChamDist2, VertexChamDist3)` (DISPID 65888) matches its documented
signature exactly — parameter count, order, and COM types (`VT_I2`, `VT_R8`, `VT_BOOL`) all
check out against the live type library. The edge selection beforehand is also confirmed
correct (`SelectionManager.GetSelectedObjectCount2(-1) == 1` immediately before the call).
The call still does not cut anything. This was confirmed live on SW major 34 (SW2026);
whether it's broken on every "2025+" build or just this one is unknown.

This is a sharper version of pitfall #6/#7's "int, not IFeature" problem: those return an
int you can at least check for `0`/failure. `FeatureChamferType` returns nothing to check
at all, so **"the call didn't raise and the feature count went up" is not evidence the
operation did what it claims.** A reference implementation used exactly that heuristic
(`count_after > count_before`) and reported "success" on every call, always with zero
volume removed.

**Fix:** Use `IFeatureManager.InsertFeatureChamfer` (pitfall #2) unconditionally — do not
version-branch to `FeatureChamferType` at all. Verified on the same SW major 34 install to
actually remove material:

```python
feature = model.FeatureManager.InsertFeatureChamfer(
    1,  # Options
    1,  # ChamferType = equal distance
    width_m,
    math.pi / 4,
    0.0,
    0.0,
    0.0,
    0.0,
)
if not feature:
    raise Exception("InsertFeatureChamfer returned None")
```

**How this was actually confirmed** — feature-tree inspection was not enough; the
diagnostic that caught it compared `IModelDoc2.Extension.CreateMassProperty().Volume`
immediately before and after the call:

```python
mp_before = await adapter.get_mass_properties()
# ... make the FeatureChamferType call ...
mp_after = await adapter.get_mass_properties()
assert (
    mp_after.data.volume < mp_before.data.volume
)  # was NOT true for FeatureChamferType
```

**General lesson:** for any feature-creation call whose only observable signal is "did the
feature count change" or "did it raise," verify with a geometry-level check (mass
properties volume, or a screenshot) at least once against real SolidWorks before trusting
it. A feature appearing in the tree is necessary but not sufficient evidence the operation
actually did anything.

Found 2026-09-18 while adding a live regression test for the `add_chamfer` MCP tool
against the M4 heat-set-insert coupon (see `tests/live/test_live_sw_add_chamfer_tool.py`).

---

## 20. `SelectByID2` coordinate-based EDGE selection can silently resolve to the *wrong* edge at a shared face boundary — select the FACE instead

**Symptom:** `SelectByID2("", "EDGE", x, y, z, ...)` returns `True` (a "successful" selection),
and the resulting chamfer/fillet reports success with a real volume change — but it's the
*wrong* edge. Worse than pitfall #19: there is no error, no zero-volume tell, nothing to
catch by checking "did the operation report success."

**Root cause:** A point that sits exactly on the boundary shared by two entities — e.g. a
hole's rim edge, which lies exactly in the plane of the flat face it opens into — is
ambiguous input to SolidWorks' nearest-entity resolution. On one part, at one rebuild state,
it may resolve to the hole's circular rim; after literally any other feature is added
earlier in the tree (changing internal tessellation/entity ordering), the exact same
coordinate can resolve to a different, unrelated edge instead (confirmed live: a block's
30mm straight outer edge, ~12mm away in-plane from the intended hole).

**How this was actually caught** — not by checking success/failure, and not by checking
"was some volume removed" (a wrong-edge chamfer still removes real volume). It required
computing the *expected* volume for the specific edge being targeted and comparing:

```python
# Expected volume removed chamfering a circular edge of radius r by width w:
expected_hole_rim = math.pi * (
    ((r + w) ** 3 - r**3) / 3.0 - r * r * w
)  # ≈ 2.29 mm³ for r=2.75, w=0.5

# Expected volume removed chamfering ONE straight edge of length L by width w:
expected_straight_edge = 0.5 * w * w * L  # = 3.75 mm³ for L=30, w=0.5

# Measured delta matched expected_straight_edge almost exactly (3.7500 mm³) —
# proof the "hole rim" coordinate had actually chamfered the block's outer
# edge instead, despite SelectByID2 returning True and a real Chamfer1
# feature with plausible-looking volume appearing in the tree.
```

A generic feature-defintion inspection (`IFeature.GetDefinition()`) returned `None` for
this feature type under late binding and wasn't useful here — the geometric volume
comparison was the only thing that actually caught it.

**Fix:** For any edge that sits on a shared/ambiguous boundary (a hole's rim flush with a
face, two coplanar edges, etc.), select the **face** instead of hunting for the edge by
coordinate. `InsertFeatureChamfer`/`FeatureFillet3` accept a face selection and apply to
every edge bounding that face — for a hole, that's exactly its one rim edge; for a larger
face, it's every edge on its boundary in one call. A point well inside a face's interior
has no equivalent boundary ambiguity:

```python
model.Extension.SelectByID2("", "FACE", x, y, z, False, 0, null_callout, 0)
feature = model.FeatureManager.InsertFeatureChamfer(
    1, 1, width_m, math.pi / 4, 0.0, 0.0, 0.0, 0.0
)
```

This project's adapter (`_parse_edge_spec` in `features.py`) now supports a `"face:x,y,z"`
prefix in `add_chamfer`/`add_fillet`'s `edge_names` for exactly this reason — prefer it
over a coordinate that lands on a shared boundary.

**General lesson:** "the operation reported success and did something plausible" is still
not proof it did the *intended* thing when the target was selected by nearest-point
coordinate. If the edge/face could plausibly be confused with a neighbor (shared boundary,
similar size, similar location), verify against a geometry-derived expected value, not just
a before/after delta.

Found 2026-09-18, same investigation as pitfall #19, after fixing that bug and finding this
second, independent one immediately behind it.

---

## 21. `SaveBitmapWithVariableSize` captures whatever MDI window is frontmost, not the COM object it's called on

**Symptom:** `export_image` reports success and writes a real image file, but the picture is
of a *different* open SolidWorks document than the one the adapter targeted — e.g. the
user's unrelated real project, captured instead of the script's own test part.

**Root cause:** `IModelDoc2::SaveBitmapWithVariableSize` / `IModelView2::SaveBitmapWithVariableSize`
render the currently-visible MDI child window inside the SW frame, not necessarily the
document identified by the COM object the method is invoked on. `swApp.Frame.SetFocus()`
only focuses the top-level SW application window — it does nothing to select *which* of
several open document tabs/windows is the active one. If the user has clicked into a
different document in the SW UI between when the adapter captured its `currentModel`
reference and when `export_image` actually runs, the bitmap comes from whatever they were
last looking at, silently, with no error.

**Fix:** explicitly activate the target document's own window with `ISldWorks::ActivateDoc3`
before capturing, using its title (not path):

```python
title = target_doc.GetTitle()
# Option 1 = swDontRebuildActiveDoc, then EditRebuild3: no SolidWorks window
# (0 shows a rebuild prompt, 2 a "Loading..." dialog; see #38). io.activate_doc does this.
swApp.ActivateDoc3(title, False, 1, byref_long_out_param)
swApp.Frame.SetFocus()
# ... then capture (SaveBMP; SaveBitmapWithVariableSize does not exist, see #34)
```

`export_image` in `pywin32_adapter.py` now does this unconditionally before every capture.

**General lesson:** a COM method called "on" a specific document object is not guaranteed to
operate on that document if the underlying operation is actually frame/window-scoped rather
than document-scoped. When in doubt, activate the document explicitly first rather than
trusting that holding a reference to it is enough.

Found 2026-09-18, flagged during the add_chamfer live demo (screenshot twice showed the
user's real project instead of the test coupon) but not fixed at the time; fixed in a
follow-up pass the same day.

---

## 22. `add_fillet`/`add_chamfer` unconditionally cleared the user's live UI selection, even with `edge_names=[]`

**Symptom:** The user hand-selects several edges in the SolidWorks UI (e.g. the outer edges
of a block plus a hole rim) and asks for a fillet on "the edges I have selected" — the
resulting fillet only covers one of them (typically whichever edge SW's own no-selection
fallback happened to land on), not the full set the user picked.

**Root cause:** `_add_fillet_impl`/`_add_chamfer_impl` called
`adapter.currentModel.ClearSelection2(True)` *unconditionally* at the top of the operation,
before checking whether `edge_names` was even non-empty. `edge_names=[]` is documented as
"use the current selection / fillet all edges", but the unconditional clear wiped out
exactly the selection that meant "use the current selection" — by the time `FeatureFillet3`
ran, nothing was selected at all, so SW fell back to its own all-edges (or first-found-edge)
behavior instead of the user's actual picks.

**Fix:** only clear and rebuild the selection when `edge_names` is non-empty — i.e. when the
caller is explicitly naming edges/faces to select. An empty list now leaves whatever is
already selected in the live UI completely untouched:

```python
if edge_names:
    model.ClearSelection2(True)
    for name in edge_names:
        ...  # SelectByID2 / _select_edge_by_coord as before
# else: fall through to FeatureFillet3/InsertFeatureChamfer on the existing selection
```

Combined with `get_selected_entities` (added the same day — see the selection mixin), this
gives a coordinate-free path for "operate on exactly what the user selected": read the
selection to show the agent what's there, then call `add_fillet(radius, edge_names=[])`
without ever re-selecting anything, sidestepping the coordinate-ambiguity bugs in #20
entirely for this case.

**General lesson:** a "no-op" input value (empty list, `None`, etc.) can still trigger a
side-effecting call earlier in the function. Audit unconditional setup/teardown calls
(`ClearSelection2`, `EditRebuild3`, etc.) against every branch that follows, not just the
branch you're currently changing.

Found and fixed 2026-09-18.

---

## 23. `get_mass_properties`'s `ForceRebuild3` call silently clears the live UI selection

**Symptom:** A workflow that reads the current selection, measures something (e.g. mass
properties, for a before/after volume comparison), then acts on "the current selection"
(e.g. `add_fillet(edge_names=[])`, see pitfall #22) ends up creating an empty/near-empty
feature — the measurement step ran *between* reading the selection and using it, and wiped
it out.

**Root cause:** `get_mass_properties`'s `_get()` closure (`solidworks/io.py`) starts with
`adapter.currentModel.ForceRebuild3(False)`. Forcing a model rebuild is a well-known
selection-clearing operation in SolidWorks — the tessellation/topology being regenerated
invalidates any transient entity selection, so `ForceRebuild3` silently deselects everything
in the live UI as a side effect of "just measuring."

**Fix:** don't call `get_mass_properties` (or anything else that rebuilds the model) between
reading a selection you intend to reuse and acting on it. If you need a before/after volume
comparison around a selection-consuming operation, take the "before" measurement *first*,
before ever reading the selection with `get_selected_entities`, not immediately before the
feature call.

**General lesson:** a "read-only sounding" diagnostic call (measuring mass properties) can
still mutate transient UI state (selection) as an incidental side effect of a step it needs
internally (forcing a rebuild for accurate measurements). When chaining "read selection →
act on selection," audit every call placed in between for rebuild/regenerate semantics, not
just calls that obviously write geometry.

Found 2026-09-18 while live-verifying the pitfall #22 fix: a `get_mass_properties` call placed
between reading a 4-edge UI selection and calling `add_fillet(edge_names=[])` cleared the
selection, and the resulting fillet reported "success" with a real feature name but removed
0.0000 mm³ — the same silent-success shape as pitfall #19, but here caused by test-script
ordering rather than a product bug in `add_fillet` itself.

---

## 24. `IEntity.Select4` needs a real `SelectData` — `None` is a type mismatch

**Symptom:** `edge.Select4(False, None)` raises `(-2147352571, 'Type mismatch.', None, 2)`
and nothing is selected.

**Root cause:** the second parameter is an `ISelectData` dispatch. Python `None`
marshals as `VT_NULL`, which SolidWorks rejects — the same family as pitfall #1
(`SelectByID2`'s `Callout`).

**Fix:** create one from the selection manager and reuse it for every entity:

```python
sel_mgr = model.SelectionManager  # flag CreateSelectData / GetSelectedObjectCount2
data = sel_mgr.CreateSelectData()
model.ClearSelection2(True)  # unless appending
for edge in face.GetEdges():  # flag Select4 on each edge
    edge.Select4(True, data)  # True = append to the set being built
```

Also note, from the same investigation: every `IBody2`/`IFace2`/`IEdge`/`ICurve`
dispatch must be method-flagged (pitfall #5) — unflagged, `GetEdges`/`GetArea`/
`IsPlane` return their *value* (`'tuple' object is not callable`) and `GetSurface`
is `Member not found`. `IFace2.Normal` is a property and is `[0, 0, 0]` for
non-planar faces; a full-circle edge (hole rim) has no start/end vertex, so describe it
with `ICurve.CircleParams` (`[cx, cy, cz, ax, ay, az, radius]`, metres).

Found 2026-10-13 building `select_face_edges` (#106).

---

## 25. Array/bool out-parameters (`GetWhatsWrong`, `GetErrorCode2`) need byref VARIANTs

**Symptom:** `ext.GetWhatsWrong()` and `feature.GetErrorCode2()` raise
`'Parameter not optional.'`; passing `pythoncom.Missing` raises
`Objects of type 'PyOleMissing' can not be converted to a COM VARIANT`.

**Fix:** pass byref VARIANTs and read `.value` afterwards (works under forced late
binding — no early-bound wrapper needed, and `makepy` cannot auto-generate one for these
objects anyway):

```python
from win32com.client import VARIANT
import pythoncom

feats, codes, warns = (
    VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None) for _ in range(3)
)
ext.GetWhatsWrong(
    feats, codes, warns
)  # feats.value: tuple of IFeature, codes.value: swFeatureError_e
is_warning = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
code = feature.GetErrorCode2(is_warning)  # is_warning.value: bool
```

`_byref_variant()` / `_byref_bool()` in `solidworks/io.py` build these (with a
non-pywin32 fallback). `swFeatureError_e` values are generated from `swconst.tlb` by
`scripts/gen_sw_feature_errors.py` — never hand-type them (see #60).

**Gotchas observed:** an extrude whose sketch was emptied reports code `1`
(`swFeatureErrorUnknown`), so the code alone is often unhelpful — `rebuild_model` falls
back to the feature type and checks parent sketches for zero segments. And setting a
fillet's radius dimension to an impossible value (30 / 200 mm on a 10 mm block) via
`SetSystemValue3` + `EditRebuild3` produced **no** reported rebuild error at all.

Found 2026-10-13 building `rebuild_model` diagnostics (#106).

---

## 26. SolidWorks 2026 SP04 (3DEXPERIENCE) crashes in its idle-time CommandManager refresh

- **Signature:** SolidWorks dies during or right after an ordinary call
  (`CreateLine`, `CloseDoc`, ...); the client gets RPC `0x800706BE`. The
  journal (`%APPDATA%\SolidWorks\SOLIDWORKS 2026\swxJRNL.BAK` after a
  restart) ends with a stack trace in SolidWorks' own idle loop:
  `CAmApp::OnIdle` -> `swCMBar::SetAnalysisPreparationTabVisibility` ->
  `uiBlockMan_c::isPartialModify` -> `uiModelDoc_c::conditionalBlockCmd`.
  Windows Error Reporting records nothing.
- **Not our code:** `main` crashes identically, and a COM trace showed the
  feature branch sending byte-identical calls. Not a leak (memory/GDI flat).
- **When:** nearly every crash landed 2-5 minutes after SolidWorks launched,
  while 3DEXPERIENCE finishes signing in and re-lays-out its role-based
  CommandManager tabs, combined with back-to-back API calls.
- **What works (2026-10-20):** the full live regression file ran clean on a
  warmed-up session at 1 s per call, 2.5 s per document open/create/close and
  8 s between tests. `_handle_com_operation` now pauses after every operation
  (`SOLIDWORKS_MCP_COM_SETTLE_SECONDS`, default 0.25;
  `SOLIDWORKS_MCP_DOC_SETTLE_SECONDS`, default 1.0). The live suite applies the
  slower values and, before its first test, waits until a freshly started
  SolidWorks has been idle and answering for `SW_TEST_WARMUP_SETTLE_SECONDS`
  (20), at most until it is `SW_TEST_WARMUP_SECONDS` (480) old
  (`tests/live/readiness.py`; `SW_TEST_WARMUP_FIXED=1` waits the whole time).
- **Did not help:** `ISldWorks.CommandInProgress` (crashed sooner),
  `SketchManager.AddToDB`, leaving sketch-edit mode before `CloseDoc`,
  unloading the 3DEXPERIENCE add-ins, resetting SolidWorks settings, hidden
  background mode (`DocumentVisible(False)` stops sketch creation entirely),
  and restarting SolidWorks every N documents (the 3DEXPERIENCE edition
  would not relaunch from `sldworks.exe` directly for the harness; on
  2026-12-19 a session started with `Start-Process` on the full
  `SLDWORKS.exe` path did run, #68).
- **Harness rule:** after a crash, `connect()` would COM-launch a bare
  `SLDWORKS.exe -Embedding` per test and crash it again. The live fixtures now
  stop the run when SolidWorks is not running. Use `-x` for live runs.

## 27. `ICustomPropertyManager::Get6` raises "Parameter not optional"; `GetNames` is a property

Under late binding `Get6(name, False)` raises `(-2147352561, 'Parameter not optional.')`
because of its four out-parameters, and `Get5`/`Get4`/`GetAll3` do the same. `Get(name)`
returns the stored text. `GetNames` comes back as a tuple *property*, so calling it raises
`'tuple' object is not callable`; read it with `_get_attr_or_call`.

## 28. `IDimension::FullName` includes the document: `D1@Sketch1@Part1.Part`

The trailing `@<document title>` is not part of the name `IModelDoc2::Parameter` (behind
`set_dimension`) accepts. Strip the last segment when it contains a `.`.

## 29. `swFileLocationsMaterialDatabases` lists only the custom material folders

`GetUserPreferenceStringValue(28)` returned `""` on a SW 2025 install whose libraries
exist, and only `C:\ProgramData\SolidWorks\SOLIDWORKS 2026\Custom Materials`
(one material) on SW 2026: it lists the folders the user added, never the built-in
library. Always read the built-in folder as well: `<GetExecutablePath() folder>\lang\<GetCurrentLanguage()>\sldmaterials`
(`GetExecutablePath` may include the `.exe`; take its folder). The `.sldmat` files are
UTF-16 XML: `<classification name>` elements holding `<material name>` children.

## 30. `IAnnotation::Select3` selects nothing under late binding

`Select3(False, <VT_DISPATCH null>)` returns `False` and `Select3(False, None)` raises a
type mismatch. To delete a drawing dimension, take
`IDisplayDimension::GetNameForSelection()` (e.g. `D1@Sketch1@Part1-2@Drawing View2`),
`SelectByID2(that, "DIMENSION", …)`, then `IModelDocExtension::DeleteSelection2(0)`.

---

## 31. `IView.Position = (x, y)` silently moves the view to x ≈ 1e-310

**Symptom:** Setting a drawing view's `Position` from a Python tuple returns cleanly, but
reading it back gives `(6.95e-310, y)`: x is garbage, so the view lands off the left edge
of the sheet. Any layout code that trusts the assignment then "fixes" overlaps by
shrinking the scale, forever.

**Fix:** pass an explicit `win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
[x, y])`, then read `Position` back to confirm. The same applies to `IView.ScaleRatio`.
Live-verified on SW 2025 (`_double_array` / `_set_view_position` in
`adapters/solidworks/drawing_standard.py`).

---

## 32. New drawings can block every COM call behind a "Sheet Format/Size" dialog

When the drawing template has no sheet format, `NewDocument` opens a modal *Sheet
Format/Size* dialog and every later COM call hangs until a person dismisses it. Turn off
`swDrawingShowSheetFormatDialog` (user-preference toggle **353**) around `create_drawing`,
restore it after, then apply a format with `IDrawingDoc::SetupSheet5`. Find the `.slddrt`
through `swFileLocationsSheetFormat` (string preference 7); on a default install the files
live under `C:\ProgramData\SOLIDWORKS\SOLIDWORKS <year>\lang\<language>\sheetformat`,
not under the install folder.

---

## 33. `CreateMassProperty().Volume` is empty while a sketch or plane is selected

`IModelDocExtension::CreateMassProperty` computes for the current selection. With a
sketch selected (the state every extrude, revolve and cut runs in) its `Volume` came back
unreadable both before and after the feature on SW 2026, so a before/after comparison
saw nothing. `get_mass_properties` hides this with `ForceRebuild3`, which clears the
selection (#23). To read a part's volume without touching the selection, sum
`IBody2::GetMassProperties(density)[3]` (m³) over `IPartDoc::GetBodies2(swSolidBody,
False)`. `GetBodies2` answers null, not an empty array, on a part with no bodies yet:
treat null without an exception as zero bodies.

`IBody2::GetExtremePoint(dx, dy, dz, x, y, z)` with byref-double out-params worked as
written under late binding, giving exact sizes on a Ø20 cylinder where `GetPartBox`
agreed. Both live-verified 2026-10-30 (`get_model_geometry_summary` in
`adapters/solidworks/io.py`, `tests/live/test_live_sw_verify_model.py`).

---

## 34. Coordinate picks, face fillets, and image size: three silent no-ops

**`SelectByID2("", "EDGE", x, y, z, ...)` picks along the view direction.** It is a
screen pick through the point, not "the edge nearest the point": on a 12 mm plate seen
from the front, the midpoint of an edge at z=-6 selected the matching edge at z=+6 in
front of it. A 28-edge fillet missed 4 back edges this way, reporting success. Coordinate
specs are now resolved by walking `IPartDoc::GetBodies2` → `IBody2::GetEdges` /
`GetFaces` and taking the entity with the smallest distance from the point to
`IEdge::GetClosestPointOn` / `IFace2::GetClosestPointOn` (first three values), then
`IEntity::Select4(append, SelectData)` with `SelectData.Mark` set. A point more than
0.5 mm from every edge is refused instead of picking a neighbour. Vertices are not walked:
a corner lies on its edges at distance 0, so the walk would pick an edge (opposite corners
of a 40×20×12 block measured 44.72 mm, edge to edge, instead of 46.19 mm). A `VERTEX`
spec keeps the `SelectByID2` pick.

**`IModelDoc2::FeatureFillet3` (SW 2025+) returns non-zero for a selected face but builds
nothing**: no feature, no volume change. Select the face's edges (`IFace2::GetEdges`)
instead. Its return code proves nothing either way, so `add_fillet` checks that
`GetFeatureCount` grew and that the volume changed.

**`SaveBitmapWithVariableSize` does not exist** in the SW 2026 type library, and neither
does `IModelView::ZoomToFit`; `export_image` silently fell through to `SaveAs3`, which
always writes the window's size. `IModelDoc2::SaveBMP(path, width, height)` renders at a
given size but keeps the window's framing, so render at the window's aspect
(`IModelView.FrameWidth` / `FrameHeight`) and pad out to the requested size. Zoom is
`IModelDoc2::ViewZoomtofit2` (lower-case "tofit"; `ViewZoomToFit2` is not in the method
map, so late binding treats it as a property read).

`SolidWorksFeaturesMixin.add_fillet`, `_BodyEntityPicker` in `adapters/solidworks/features.py`
and `_save_screenshot_sized` in `pywin32_adapter.py`. Live-verified on SW 2026,
2026-10-31.

---

## 35. One-way `FeatureCut4`: `Sd` means "single direction", and the normal may point away

**Symptom:** a blind or Through All `create_cut_extrude` returns no feature and no COM
error.

**What the arguments do** (probed live on SW 2026, 2026-11-01, one fresh part per case):

- `Sd` (1st argument) is "single direction". `True` cuts Direction 1 only. `False`
  also cuts Direction 2 with `T2`/`D2`; with `D2=0` that second side has zero depth.
- `Dir` (3rd argument) `False` is SolidWorks' cut default and goes *against* the sketch
  normal (from a face, into the part); `Dir=True` goes along it. `FeatureExtrusion3` is
  the other way round: `Dir=False` grows a boss *along* the normal. So the same `Dir`
  sends a boss and a cut to opposite sides of their sketch plane.

| Ø5.5 × 6 mm hole, Top Plane sketch under a block extruded up from Top | Result |
|---|---|
| `Sd=False`, `D2=0` (what the adapter sent on SW 2025+ since 69d3dbd) | no feature |
| `Sd=True`, `Dir=False` | no feature: `Dir=False` cuts against the normal, away from the block |
| `Sd=True`, `Dir=True` | cuts exactly 142.55 mm³ |
| `Sd=True`, then `Sd=False` on the same sketch | no feature (a failed call does not spoil the retry; `Sd=False` just never works here) |

From a sketch on a plane through the middle of a body (Front Plane of a mid-plane
block), `Sd=True` cuts in either direction and `Sd=False` with `D2=0` returns nothing.

**Why it looked fine before:** on main the `FeatureCut4` call failed and the
`FeatureCut3` fallback passed `D2 = depth` with `Sd=False`, a double-ended cut whose
second side happened to go into the block. Fixing that fallback's arguments (#192)
removed the accident and exposed the real problem.

**Fix:** a one-way cut is single-ended (`Sd=True`). A `reverse_direction` the caller
sets is passed to `Dir` unchanged (true: along the normal). If that builds nothing,
retry once with `Dir` reversed, reselecting the sketch first. The result's
`parameters.direction_flipped` (and the tool reply's `cut_extrude.direction_flipped`)
says when that happened. When neither direction builds anything, the error says what
was tried and is classified `feature_not_built`. The SW version picks only
`OptimizeGeometry`, never `Sd`.

**Flipping only when nothing builds is not enough** when the caller leaves the direction
to the server. From an offset plane with a little material on the far side, the cut
builds there and takes a sliver: 1.13 mm³ instead of the 9.05 mm³ meant (DishRack
session, 2026-11-10). So with `reverse_direction` unset, the adapter:

1. cuts along the normal (the side `create_extrusion` grows into) and measures;
2. deletes that cut, cuts against the normal and measures again;
3. keeps the side that removed more. A tie keeps the along-normal side, rebuilt under
   its first name.

The result's `parameters.direction_choice` and `volume_removed_mm3` say what was
compared.

`_create_cut_extrude_impl` and `_create_cut_extrude_choosing_side` in
`adapters/solidworks/features.py`; issue #193.

---

## 36. `swSaveAsOptions_Silent` is 1, not 2; and `Save3(1, None, None)` falls back to a dialog

**Values** (`swconst.tlb`, SW 2026): `Silent` = 1, `Copy` = 2, `SaveReferenced` = 4. The
export calls passed `2` as "Silent", so every export ran as Copy without Silent and could
show a dialog. They now pass `Silent | Copy` (3, `_EXPORT_OPTIONS` in `pywin32_adapter.py`).

**Save in place:** `Save3(Options, Errors, Warnings)` has two by-ref `long`
out-parameters. Passing `None` for them fails under late binding, and the code then fell
back to the legacy `IModelDoc2.Save()`, which isn't silent. Pass `_byref_int()` VARIANTs
and read `.value` afterwards; the bits are `swFileSaveError_e` / `swFileSaveWarning_e`
(`flag_names` in `adapters/solidworks/saving.py` names them).

**Save As:** `IModelDoc2.SaveAs3(Name, Version, Options)` returns `0` on success, else the
`swFileSaveError_e` flags.

**Assemblies:** see #37.

---

## 37. Saving an assembly with modified parts shows "Save Modified Documents"

**Symptom:** after a part of an open assembly changes, saving the assembly in place (the
old `save_file` fallback to `Save()`) or `close_model(save=True)` (`Save`) opens a modal
"SOLIDWORKS Design" dialog asking whether to save the modified documents. The COM call
blocks until someone answers, and nothing is written. Saving the assembly *as a new name*
(`SaveAs3(path, 0, 0)`) didn't ask. Measured on SW 2026 SP4.1,
`tests/scripts/probe_minimized.py --saves`.

**Fix:** `Save3(Silent | SaveReferenced, errors, warnings)` writes the assembly and its
modified parts without a dialog. Because that overwrites part files, `save_document`
first walks `IAssemblyDoc.GetComponents(False)` → `IComponent2.GetModelDoc2` →
`GetSaveFlag` / `GetPathName` / `IsVirtual`. A modified file that existed before this
session, and that the session didn't create or first save, needs the caller's
`overwrite_modified_references`. Without it the save writes nothing and returns
`confirmation_required` with the files. `CloseDoc` on a modified document closes it
without asking.

---

## 38. A minimized SolidWorks: what restores it, who gets the focus, and `SaveBMP`

Measured on SW 2026 SP4.1 (`tests/scripts/probe_minimized.py`):

- **What restores it:** `NewDocument` (`create_part`, `create_assembly`) and activating an
  assembly whose parts changed. It's restored inside the call and stays restored.
- **Focus:** SolidWorks also takes the foreground and keeps it after it is minimized
  again. `ShowWindow(SW_MINIMIZE)` didn't always pass the focus on. Hand it back with
  `AttachThreadInput` (to the foreground thread) and `SetForegroundWindow`. Right after
  `NewDocument` SolidWorks may be too busy for that to work, so retry a few times, 0.1 s
  apart.
- **What leaves it minimized:** `ISldWorks.Visible = True`, sketches, features, saves,
  `CloseDoc`.
- **`SaveBMP` renders the model while minimized.** The graphics area keeps its last size
  (`IModelView.FrameWidth` / `FrameHeight`), so `export_image` needs no restore.
  `Frame.SetFocus()` would take the user's focus, so it is skipped while minimized.
  A *section* picture taken while minimized came out unreadable on the MMPLA Lid
  build (2026-12-06; reported, not measured here), so `export_image` warns when it
  takes one that way.
- **No off-screen restore:** `SetWindowPlacement` moves a rectangle that is wholly off
  screen back onto a monitor, so the window can't be restored off-screen.
- **The rebuild prompt comes from `ActivateDoc3`'s own argument.** In
  `ActivateDoc3(Name, UseUserPreferences, Option, Errors)`, `Option` is a
  `swRebuildOnActivationOptions_e`, used when `UseUserPreferences` is false. Measured on
  a scratch assembly after changing its part:

  | `Option` | What SolidWorks showed | `IModelDocExtension.NeedsRebuild2` after |
  |---|---|---|
  | `0` `swUserDecision` | the rebuild box, at 0.2 s; it took the foreground | 0, once the box dismissed itself |
  | `2` `swRebuildActiveDoc` | a "Loading..." `#32770` dialog, which took the foreground for about 0.5 s | 0 |
  | `1` `swDontRebuildActiveDoc` | nothing | 1 |
  | `1`, then `EditRebuild3` or `ForceRebuild3(False)` | nothing | 0 |

  Changing the user preference `swRebuildOnActivation` (230) instead does nothing, even
  when held for 5 s, and neither does `ForceRebuild3` on the assembly before activating
  it. Call `io.activate_doc` (option `1`, then `EditRebuild3` unless `NeedsRebuild2` is
  0). `EditRebuild3` resolves as a property under late binding, so read it through
  `_get_attr_or_call`.
- **Self-closing message boxes:** activating an assembly whose part changed with option
  `0` shows "Models contained within the assembly have changed. Would you like to rebuild
  the assembly now?" (Yes, No), titled "... (Automatically dismissing in 5 seconds)". The countdown
  appears in the title a moment after the box does, and counts down each second. Re-read
  the title on every check, and leave the box alone until its countdown ends (the
  watchdog gives it at most 30 s). Cancelling it first turns a successful activation into
  an error. Its text is in a control `GetWindowText` can't read across processes; send
  `WM_GETTEXT` (with `SendMessageTimeoutW`).

- **Guarding only the adapter's own operations isn't enough.** In the live regression
  suite a COM call made outside `_handle_com_operation` restored SolidWorks between
  operations. From then on every operation started with a visible window and left it
  up. `MinimizeKeeper` remembers that the user wants it minimized and watches from a
  thread. A restore during a call, or within 2 s of any COM call, is undone; one while
  idle is the user's.

The window code is Win32-only (`adapters/solidworks/window.py`, `dialogs.py`), so it may
run off the COM thread.

---

## 39. A SolidWorks that has exited leaves a dead `swApp`, and `Dispatch` would start a new one

**Signature:** after SolidWorks is closed (or crashes) and started again, every call fails
with `(-2147023174, 'The RPC server is unavailable.', None, None)`
(`RPC_S_SERVER_UNAVAILABLE`). The proxy still points into the old process. The new
SolidWorks is never used until something binds to it again.

**What goes wrong when you just reconnect:**

- `win32com.client.Dispatch("SldWorks.Application")` (and `dynamic.Dispatch` with the
  ProgID) *starts* SolidWorks when none is running. A user who closed it sees it come
  back. To bind to a running SolidWorks only, use `GetActiveObject`, which fails with
  `MK_E_UNAVAILABLE` when there is none.
- `currentModel`, `currentSketch` and the sketch entity handles are proxies into the old
  process too. Running the call that found the restart on the new SolidWorks would act on
  whatever is active there, maybe the user's own document.
- Calls made through `_attempt` swallow the RPC error and return their default. A dead
  SolidWorks can then look like an empty one (no documents, no features) rather than a
  failure.

**What the adapter does** (`PyWin32Adapter._solidworks_exited`, then
`_ComSessionCoordinator.recover` and `reconnect`):

- Before each outermost call it checks that the connected SolidWorks' frame window still
  exists and belongs to the same process: `IsWindow` and `GetWindowThreadProcessId`,
  Win32 with no COM. Without a frame handle, it reads `RevisionNumber` after a failed call
  and looks for an RPC HRESULT.
- If SolidWorks has exited, it calls `GetActiveObject`, flags `ISldWorks`, checks
  `RevisionNumber` and sets the session up as `connect` does. It doesn't run the call,
  drops the old document handles, and returns an error that classifies as
  `solidworks_reconnected`.
- It then reads the new SolidWorks' `ActiveDoc`, flags it and makes it `currentModel`
  (`adopt_active_document`), and the error names it. Left as `None`, the first
  `save_as` of the MMPLA build (SOLIDWORKS 2026 SP4.1) answered "No active model"
  while `list_open_documents` showed an active document. `save_file` with no
  `currentModel` also takes the active document now.
- If the process is the same (only the window changed), the call runs as usual.
- A call that fails with `RPC_E_DISCONNECTED` (-2147417848) while SolidWorks still
  runs, when `currentModel` itself answers that way, drops the document handles,
  adopts the active document and says to retry (`_refresh_disconnected_model`). The
  MMPLA retry with `document` got that error; its source was not found without
  SolidWorks (unit tests only, 2026-11-17).

---

## 40. STL options: custom resolution is ignored until a tolerance is written

The STL export options are application preferences (`ISldWorks.Get/SetUserPreference*`,
"System Options > Export > STL" in the `swconst` help): `swSTLQuality` (integer 78,
`swSTLQuality_e` coarse 1, fine 2, custom 3), `swSTLDeviation` and `swSTLAngleTolerance`
(doubles 2 and 3), `swExportStlUnits` (integer 211, `swLengthUnit_e`) and
`swSTLBinaryFormat` (toggle 69).

- **Units:** the help gives none for the tolerances. SolidWorks 2026 stores metres and
  radians: a user's 30 degrees read back as `0.5235987755983`.
- **Custom resolution follows the tolerances.** `SetUserPreferenceIntegerValue(78, 3)`
  returns True but reads back unchanged. After writing a deviation or an angle off the
  coarse/fine presets, the same call sticks. Rewriting a preset value doesn't make it
  stick. SolidWorks derives the resolution from the tolerances.
- So `stl_settings.py` writes the tolerances first, doesn't check custom's read-back,
  refuses custom without a tolerance, and restores the user's tolerances before their
  resolution.
- The deviation SolidWorks reports depends on the active document: 6.8e-5 with a 40 mm
  part open, 5.95e-4 with none. Compare before and after with the same document open.
- **Coarse or fine moves the tolerances to their presets.** A user with custom 0.033 mm /
  10 degrees, after an export at coarse, had coarse 0.068 mm / 30 degrees: putting back
  only the resolution doesn't bring custom back, because the tolerances are now on the
  presets. So an export that sets the resolution also keeps the user's tolerances and
  puts them back first (measured 2026-11-12).

Measured 2026-11-11 on SOLIDWORKS 2026 with `probe_stl_quality.py` (every value restored).

- **An assembly splits into one file per component** while `swSTLComponentsIntoOneFile`
  (toggle 72) is off: exporting to `X.stl` wrote `X - Assembly-1 Part-1.STL` and nine
  more, and no `X.stl`, so the export looked failed (seen 2026-11-12 on a user's
  assembly). `export_file` turns the toggle on for an assembly's export and puts the
  user's value back, and names the per-component files when they appear anyway.
  Measured 2026-11-12: with toggle 72 on, a two-part assembly wrote one closed STL
  and the user's value came back.

---

## 41. `AddComponent4`/`AddComponent5` place a component by its centre, not its origin

`IAssemblyDoc::AddComponent4(CompName, ConfigName, X, Y, Z)` puts the component's centre
at `(X, Y, Z)`, not its origin. A part inserted at (0, 0, 0) landed offset by minus its
bounding-box centre, (0, -6.75, +3.7) mm, and every part mated to it followed.

- `insert_component` moves the component afterwards (`placement.py`). `IComponent2.Transform2`
  gets the same rotation with the asked translation, through
  `IMathUtility::CreateTransform` and a `VT_ARRAY | VT_R8` of the 16 `ArrayData` values.
- A fixed component (the first in an assembly is fixed) is floated for the move and
  fixed again, as a script that moved components on SolidWorks 2026 had to do.
- The rotation's rows are the component's axes in assembly coordinates (a point goes
  to `p . R + t`). After a quarter turn about Y, a block's `IComponent2.GetBox` was
  exactly the box that predicts (2026-11-13).

- `IMathUtility.CreateTransform` must be flagged as a method first: unflagged, late
  binding reads it as a property and SolidWorks answers "Member not found".

Reported 2026-11-12 by the Cellvis DishRack build. Measured the same day: two copies
of a block whose origin is a corner landed with their origins at (0, 0, 0) and
(50, 0, 10) mm.

---

## 42. `ViewZoomTo2` takes view coordinates

`IModelDoc2::ViewZoomTo2(X1, Y1, Z1, X2, Y2, Z2)` takes its corners in the view's
coordinates. SolidWorks' "Zoom to Region" example multiplies each point by
`IModelView.Orientation3` first.

- The front view's orientation is the identity, so a model box zooms right there.
- In the right view, a box around the +X block zoomed onto the back block. Only the box
  with model X and Z swapped zoomed where meant.
- `zoom_box.py` transforms the box's eight corners (`IMathPoint.MultiplyTransform`) and
  zooms to the box around them.

- `IMathUtility.CreatePoint` and `IMathPoint.MultiplyTransform` must be flagged as
  methods first ("Member not found" otherwise).
- The picture came out a few mm off centre horizontally, in the front view too
  (about 1 mm there, about 4 mm for a 12 x 20 mm face in the right view): the
  FeatureManager pane, which the zoom leaves room for and `SaveBMP` doesn't.
  `export_image` hides it while it zooms (#56).

Reported 2026-11-12 by the Cellvis DishRack build. Measured the same day: in the
right view a box around the +X face zooms onto that face and fills the picture's
height.

---

## 43. Instant3D extrudes are `"ICE"`, boss and cut alike

`IFeature.GetTypeName2` returns `"ICE"` for an extrude made with Instant3D, whether it is
a boss or a cut. On SolidWorks 2026 that was every Boss-Extrude and Cut-Extrude the
tools made.

- `IFeature.GetTypeName` gives the underlying type ("the underlying type of feature of an
  Instant3D feature", per the API help). Compare it case-insensitively: "CUT" has been
  reported.
- `feature_editing.feature_kind` does this. Mapping `"ICE"` to `"Cut"` reported bosses as
  cuts.

Found 2026-11-11/12 on SOLIDWORKS 2026 (first live run; Cellvis DishRack).

---

## 44. A part loaded only by an assembly has no window, and `ActivateDoc3` can't activate it

`ISldWorks.GetDocuments` lists every loaded document, including a part an assembly
loaded as a component.

- Such a part is not visible (`IModelDoc2.Visible` False). `ActivateDoc3` on its title
  leaves the last document active.
- Opening its file with `OpenDoc6` (silent) gives it a window, and then it activates.
  `activate_document` (and every tool's `document` argument) does that first
  (`io._open_window`).

Reported 2026-11-12 by the Cellvis DishRack build. Measured the same day: a part whose
window was closed while its assembly stayed open was listed with `Visible` False,
and `activate_document` opened and activated it.

---

## 45. A sketch exited with nothing in it is deleted

Deleting every entity of an open sketch (`delete_sketch_entities` with `all`) and
then exiting it removes the sketch: `edit_sketch` on its name then finds no such
feature. To replace a sketch's contents, draw the new entities before
`exit_sketch`.

Measured 2026-11-12 on SOLIDWORKS 2026 (live test
`test_live_sw_dishrack_fixes.py::test_a_whole_sketch_is_emptied`).

---

## 46. Distances between components: `ClosestDistance` on assembly-context faces

For the smallest gap between two components, take each component's faces
(`IComponent2.GetBodies2(0)`, then `GetFaces()`) and their assembly-context twins
(`IComponent2.GetCorrespondingEntity(face)`), then measure pairs with
`IModelDoc2.ClosestDistance(a, b, pt1, pt2)`. The points are byref VARIANTs and come
back in assembly coordinates, metres.

- The API help warns that a cylindrical face is measured from its axis. On SOLIDWORKS
  2026 a Ø9.5 pin in a Ø10 hole measured 0.25 mm, between points on the two
  surfaces.
- `IEntity.GetDistance` (minimum) returned 0 for faces that don't touch, with points
  in the part's coordinates. Don't use it for clearances.
- `IFace2.GetBox` gives the part's coordinates, on the twin too, and pads a plane's
  box by about 0.15 mm. Turn it by the component's transform before comparing boxes.

Measured 2026-11-13 (`tests/scripts/probe_clearance.py`).

---

## 47. Section views: create, picture, `RemoveSectionView`

`IModelViewManager.CreateSectionViewData()` gives an `ISectionViewData`. Set
`FirstPlane` (the plane feature's `GetSpecificFeature2()`), `FirstOffset` (metres) and
`ShowSectionCap`, then call `IModelViewManager.CreateSectionView(data)`.

- `IModelViewManager.RemoveSectionView()` takes it off. It takes no arguments, so flag
  it as a method first.
- Measured: the section changed 22.5% of a picture's pixels, and after the removal
  the picture was identical to the one before.

Measured 2026-11-13 (`tests/scripts/probe_section_fillet.py`).

---

## 48. A fillet's or chamfer's edges can be replaced through its definition

`GetDefinition` gives `ISimpleFilletFeatureData2` or `IChamferFeatureData2`. Call
`AccessSelections(model, null component)`, put `Edges` as a
`VARIANT(VT_ARRAY | VT_DISPATCH, edges)`, then `ModifyDefinition` and rebuild.

- A fillet that failed to rebuild after its sketch was redrawn took a new edge and
  rebuilt cleanly.
- SolidWorks drops edges a fillet can't take: given its own top face's four edges
  (one of them the fillet's own tangent edge), a fillet kept two. Read the count back
  (`GetEdgeCount`).
- Gather the new edges before `AccessSelections`, which may clear the selection.

Measured 2026-11-13 (`tests/scripts/probe_section_fillet.py`).

---

## 49. A distance or angle mate can land on the side you didn't mean

`IAssemblyDoc::AddMate5` puts a distance or angle mate on a side of its own choosing.
A 1 mm distance mate put a bar on the far side even after it had been nudged to the
near one.

- To flip it, take the newest mate under the `MateGroup` (it is appended last) and
  its `GetDefinition()` (`IDistanceMateFeatureData` or `IAngleMateFeatureData`).
  Toggle `FlipDimension`, then `ModifyDefinition(data, model, null component)` and
  rebuild.
- `add_mate` does this with `flip: true`. Measured: the same 5 mm mate, made with and
  without `flip`, put the component 10 mm apart.

Reported 2026-11-13 by the Cellvis DishRack build; measured the same day.

---

## 50. An export with something selected writes only the selection

`add_chamfer` left its chamfer face selected, and the next `export_stl` wrote that face
alone: 592 triangles spanning y 1.0 to 1.4 mm, the chamfer band, reported as a success.
After `ClearSelection2(True)` the same export held 18,738 triangles, 91.6 x 4.7 x 91.6 mm.

- `export_file` (every format) and `export_flat_pattern` clear the selection before
  writing. `export_image` keeps it.
- A feature tool leaves nothing selected for the next one: the outermost operation in
  `_SELECTION_CLEARING_OPERATIONS` (`pywin32_adapter.py`) clears the selection as it
  ends, whether it succeeded or not. The `select_*` tools, sketch tools and `exit_sketch`
  (whose sketch `create_extrusion` takes when given no name) keep theirs.
- `export_stl` warns when a part's `volume_ratio` is outside 0.9 to 1.1.

Reported by the "Lid with inverted text features" build on SOLIDWORKS 2026 SP4.1. The
probes for that build's other reports (2026-11-16) found:

- **`measure_entities` on parallel faces** (`probe_measure_faces.py`). On two parallel
  faces 2.5 mm apart, `Distance` and `NormalDistance` both read 2.5 mm. The Lid's
  24.7 mm most likely came from a different face than meant at its pick point.
  `measure_entities` now reports `normal_distance_m` and uses it for parallel faces.
- **A read-only sketch round trip** (`probe_sketch_round_trip.py`). `EditSketch` and
  `InsertSketch(False)` leave `GetSaveFlag` False; `InsertSketch(True)` (the rebuild)
  sets it. `exit_sketch` on an unchanged sketch now exits without the rebuild and leaves
  the part clean. `ISketchText` gives `Text`, `GetCoordinates` (m), `CharHeight` (m) and
  `TypeFaceName`.
- **`list_model_dimensions`** (`probe_model_dimensions.py`). On a part from
  `create_extrusion` and `create_cut_extrude`, the old walk found the dimensions too,
  twice over: sketches are on the top level and also sub-features. The new walk lists
  each once. Why the Lid's part gave none is not settled.
- **A coordinate edge pick on a 92 mm plate with 23 letters** (`probe_edge_pick_speed.py`).
  The picker now skips bodies and faces whose box is out of reach.
  - With the letters as separate bodies it measured 7 edges in 0.56 s, and
    `add_chamfer` took 1.3 s; the Lid reported 46 s and 110 s.
  - With the letters merged into the plate (289 faces) the pick took 6 s and measured
    200 edges: the face carrying the letters has a box as big as the part. Measuring all
    759 edges would take about 4.7 s (6 ms each), so the boxes don't pay there.
    `add_chamfer` took 9.7 s.
  - So a coordinate edge pick now tries `SelectByID2("", "EDGE", x, y, z)` first
    (`_BodyEntityPicker.pick_edge_at`). It keeps that pick only when the selected edge
    passes within 0.05 mm of the point. Otherwise it takes the pick back with
    `ISelectionMgr.DeSelect2(index, -1)` and searches as above.
  - On both parts the direct pick took 0.07 s and chose the same edge as the search;
    `add_chamfer` took 0.8 s.
  - At the plate's bottom edge under the same point, the direct pick was not kept and
    the search found the bottom edge.

---

## 51. A feature renames the bodies it changes

SolidWorks names a body after the last feature that changed it. In
`tests/scripts/probe_bodies.py` (SOLIDWORKS 2026 SP4.1, 2026-11-16):

- a Combine's result became `Combine1`;
- a moved `Boss-Extrude2[1]` became `Body-Move/Copy1`, and after a second move
  `Body-Move/Copy2`;
- split pieces became `Split1[1]`, `Split1[2]`.

Bodies brought in by `InsertPart3` kept their `<pb_holder>-<Boss-Extrude1>` names through a
move, and a Body-Delete/Keep left the kept bodies' names alone.

So a name read before a feature is not the body's name after it. `move_bodies`
(`adapters/solidworks/bodies.py`) matches each lost name to a new one by where the body
should now lie (`match_renamed`), and returns `name_now`. `combine_bodies`' `result`,
`split_body`'s `pieces` and `make_mating_negative`'s `result_body` give the new names.

## 52. Combine, Indent and the other multibody calls: what works

From the same probe:

- **`InsertCombineFeature`.** Subtract works preselected (main body at mark 1, tools at
  mark 2, then `null` and an empty array) and with the bodies passed directly. Add and
  common work with every body at mark 2; with the main body at mark 1 they make nothing.
  Common also works passed directly.
- **`InsertIndent`.** It returns `null` when the tools lie fully inside the target, both
  with a tool face and with the tool bodies at mark 4. `IBody2.MakeOffset` is
  surface-only.
  - `make_mating_negative` therefore falls back to a union of the tool copied and shifted
    in 32 directions (`Operations2` add, then `CreateFeatureFromBody3`), and a Combine
    subtract.
  - One tool takes about 6 s. Two 10 x 1 x 6 mm labels with 0.15 mm clearance took 16 s,
    removed 168.65 mm³ and left 0 mm³ of overlap.
- **`InsertMoveCopyBody2`.** Angles are in radians and follow the right-hand rule about
  the axis. The copies are named `Body-Move/Copy3[1]`, `[2]`.
- **The rest.** `InsertDeleteBody2` takes its bodies at mark 0. `PostSplitBody2` takes an
  array of null dispatches for the origins and empty strings for the paths.
  `InsertPart3` with the file closed opens no dialog. `IBody2.Select2` with a SelectData
  mark selects as `SelectByID2 "SOLIDBODY"` does.
- **`IBody2.GetMassProperties(1.0)`.** Index 3 is the volume and index 4 the area.
  `GetBodyBox` is exact, not padded.

## 53. A draft angle needs its draft flag, and `IsBossFeature` can say no to a boss

- **The draft flag.** `FeatureExtrusion3`, `FeatureExtrusionThin2` and `FeatureCut4` take
  `Dchk1` (draft on) separately from `Dang1` (the angle).
  - With `Dchk1` False the angle is ignored: a 40 x 20 x 10 mm block asked for a 3°
    draft came out 8000 mm³.
  - With it on, the block is 7689 mm³, a 3° inward draft, and `GetDraftAngle` reads it
    back.
- **`IsBossFeature`.** `IExtrudeFeatureData2.IsBossFeature()` read False on that boss
  extrude, so `get_feature_definition` takes boss or cut from the feature's type
  (`Extrusion` or `Cut`).
- **Read-only opens.** `OpenDoc6` with options 3 (Silent | ReadOnly) opens a file
  `IsOpenedReadOnly`, and `Save3` then fails with errors 3. On a document already open
  for editing it hands back that document, still writable. Reading definitions and
  sketches without `AccessSelections` or `EditSketch` leaves `GetSaveFlag` False.
- **Moving files.**
  - `ISldWorks.MoveDocument` with an empty `VT_ARRAY | VT_BSTR` for the children moves a
    closed file (0) and refuses an open one (2).
  - It doesn't touch the documents that use the file: `move_document` repoints them
    with `ReplaceReferencedDocument` on the closed files.
  - `GetDocumentDependencies2` with `traverse` off lists direct references only: a
    drawing gives its assembly. With it on, the assembly's parts too.

---

## 54. Save Bodies leaves an untitled assembly and the derived part open

Reported by The Dipper build (SOLIDWORKS 2026 SP4.1), every call of six:
`IFeatureManager.CreateSaveBodyFeature(Bodies, FilePaths, "", False, True)`
showed a "SOLIDWORKS Design" task dialog with Yes and No, the watchdog cancelled
it, and the call returned `solidworks_dialog`; the file was written anyway and an
untitled assembly was left open and active. `tests/scripts/probe_save_bodies.py`
(SOLIDWORKS 2026 SP4.1, 2026-11-17, six runs):

- **No dialog** in any run. The watchdog reads a task dialog's text with UI
  Automation (`dialogs.read_accessible`; its `DirectUIHWND` gives
  `GetWindowText` nothing), but what The Dipper's dialog said is still unknown.
- **`AssemName`.** `""` left an untitled assembly (Assem31, Assem43, ...) open,
  modified and active every time, with `CopyCustomProperty` True or False. A
  `.sldasm` path saved that assembly instead (unmodified, no untitled one).
  `None` is a type mismatch (argument 3).
- **The derived part opens** in a window of its own, unmodified, and keeps its
  `~$` lock file until it is closed: the likely source of The Dipper's lock
  files. `save_body_as_part` now closes it as well as the untitled assembly
  when it opened during the call and has no changes
  (`save_bodies.close_stray_assemblies`).
- **Reading the feature.** `GetTypeName2` is `CreateAssemFeat`.
  `ISaveBodyFeatureData.GetSaveBodies` reads without `AccessSelections` and
  leaves the part clean; it names the body after the feature (`Save Bodies1`,
  #51) and flags it True although `ConsumeBody` reads False.
- **Editing it.** Inside `AccessSelections(model, null)` `GetSaveBodies` gave
  one empty body (no name, no path, 0 mm³); `RemoveSaveBodies`, `AddSaveBodies`
  and `ModifyDefinition` all returned True, and nothing changed: no file was
  written, the feature kept its file. So `edit_save_bodies` refuses `files`.
  `consume_body` and `assembly_path` read back as set; `copy_custom_properties`
  stayed False, with or without the access, and the tool now says so instead of
  reporting success (it checks every option it sets).
- **A master change.** A dimension change and rebuild of the master leaves the
  derived file untouched (same time and size); `resplit_bodies` rewrote it
  holding the body's new volume (6000 to 9000 mm³ for a 10 to 15 mm block).
- **STL per part** from an assembly of the derived part: a closed mesh,
  `volume_ratio` 1.0, the user's STL options the same before and after.

**Parts a closed assembly leaves loaded.** The same build found two `~$` lock
files beside parts after closing the assembly that loaded them. `CloseDoc`
"closes the document without saving it" when it is modified, and for a
document other loaded documents use it only releases the window (API help). So
`close_model` with `close_leftovers` closes only documents with no window, not
active, used by no open document (its components, or its file references), and
without unsaved changes, then checks they went
(`adapters/solidworks/loaded_documents.py`). In the probe `GetDocuments` and
the `GetFirstDocument` walk listed the same documents, but the case itself
didn't arise: the derived part was open in its own window, so closing the
assembly left it open, not loaded without one.

That case is the common one. In the GlauCO session (2026-12-19) three parts
an assembly held stayed open as windows after `close_model` closed it, and
`close_leftovers` closed none: a part SolidWorks has opened or activated on its
own keeps its window after its assembly goes. So `close_model` with
`close_leftovers` now reads the assembly's components (`GetComponents(False)`
and each one's `GetModelDoc2` path, `loaded_documents.used_paths`) before it
closes, and closes those files too, window or not, when they have no unsaved
changes and no open document that stays uses them (`leftovers.in_use` lists
the ones left, with `used_by`). Not yet checked live.

## 55. The Dipper's other reports, measured

Reported by "The Dipper" build (SOLIDWORKS 2026 SP4.1, a multibody master of about
160 features). `tests/scripts/probe_dipper_fixes.py` (2026-11-17):

- **`MoveDocument` returned 2 on a local disk too**, for a closed part and for a
  copy of it SolidWorks had never opened, with nothing of the probe's loaded;
  a separate test gave 2 for copies moved to a new folder, to a new name, and
  both. (#53's 0 was a part moved under its own name the day before; what
  decides it is not found. The Drive case was not run.) The
  plain file move (`move_document`'s fallback, `method` says so) moved it and
  repointed the assembly that used it. On NTFS `os.rename` kept `st_dev`,
  `st_ino` and the modified time, which the save guard's rename check needs.
- **Fillet edges.** A fillet made with the rollback bar up kept both its edges
  on roll-forward here. A fillet whose edge a later cut removed rebuilt with
  `swFeatureErrorFilletNoEdge` (13) as a warning, and its definition still read
  `GetEdgeCount` 2: the count keeps a lost edge, so only the warning shows the
  loss. `GetWhatsWrongCount` counts warnings (1) and is current right after
  `EditRollback`; `ForceRebuild3` returns True with only warnings.
  `GetLastFeatureAdded` gives the new feature under late binding.
- **A blind cut's floor** (faces whose `IFace2.Normal` looks back at the
  sketch): 800 mm² for a slab cut inside a block, 100 mm² for a 10 x 10 cut
  down from the top after it flipped.
- **`CreateCornerRectangle`** drew 2 x 64 mm right on an offset plane in all
  four combinations of `AddToDB` and `swSketchInference` (the user's toggles
  249, 95 and 9 on). The square The Dipper saw is not reproduced; the
  `inference_off` guard and the read-back stay.
- **Crossing circles.** Two r 18 circles 35.5 mm apart, extruded 5 mm, built
  from every region: 10168.78 mm³, the union to 0.01 mm³.

## 56. Views from any side, Z-up views and hidden components: measured

From The Dipper build; `tests/scripts/probe_r2_views.py` (2026-11-17):

- **`IModelView.Orientation3`** takes model to view coordinates as `p . R`:
  `R`'s columns are screen right, screen up and toward the viewer. The seven
  standard views read the table in `view_matrix`; trimetric is 8 (no two
  equal components toward the viewer) and dimetric 9 (two at 0.3333). The
  property keeps a `CreateTransform` it is given, read back exactly.
- **Z-up.** `view_matrix.z_up` pictures stood: the 20 x 20 x 80 tower's
  outline was 2.9 to 3.95 times taller than wide, against 0.81 in the
  standard isometric. SolidWorks' own `IModelView.UpAxisFlyout` = 1 gives
  other views: its front looks from +X (right +Y), its right from +Y, its
  top has screen up -X, its isometric looks from (+1, +1, +1). `up_axis: "z"`
  keeps the Y-up front's side (front from -Y, right +X) and doesn't touch that
  setting.
- **Framing.** The first run's pictures were 0.33 of their width right of
  centre. SolidWorks draws the FeatureManager pane over the left of the
  graphics area (311 of 542 px while minimized), `ViewZoomtofit2` and
  `ViewZoomTo2` centre the model in what it leaves, and `SaveBMP` renders the
  whole area: the "few mm off centre" of #42. `export_image` now hides the
  pane while it zooms (`IModelDocExtension.HideFeatureManager`,
  `adapters/solidworks/feature_pane.py`) and shows it again: every picture
  came out centred (0.001 of the width), filling 83-86 % of the height, and a
  zoom box 97 %.
- **Hiding a component**: `IComponent2.Visible` 0 and 1 both read back, as did
  `HideComponent2` / `ShowComponent2`; `method` is `Visible`. A cover hidden
  so stayed hidden after a save, a close and a reopen; `hide_components`
  shows it again after a picture, also when the export fails.

## 57. The Dipper's second round, measured

`tests/scripts/probe_r2_fixes.py` (2026-11-17):

- **An empty sketch** (#45). `FeatureByName` finds the sketch while it is open;
  `exit_sketch` reports it `discarded` and it is gone after. A sketch with only
  a point is kept.
- **A body split off by a sketch edit.** While the sketch is edited the part
  counts 1 body (rolled back), and 2 right after `InsertSketch(True)` returns:
  the rebuild is done by then, and `exit_sketch` warns.
- **A cut that meets nothing** (71). `FeatureScope` (True) and `AutoSelect`
  (False) read without `AccessSelections`; `FeatureScopeBodies` read None and
  `GetFeatureScopeBodiesCount` -1. Inside `AccessSelections(model, null
  dispatch)` it gave the body (count 1); `None` as the component is a type
  mismatch (#11). `rebuild_model` reads it inside the access and releases it:
  "The cut acts only on Boss-Extrude1. The part has 2 solid bodies".
- **The update stamp** (`file_ledger.py`). A save leaves `GetUpdateStamp`
  where it was (106, then 124 and 124); `ForceRebuild3` moves it (106 to 120),
  as do a model edit (to 124) and a dimension change (139 to 142). A custom
  property `Add3` doesn't, and leaves `GetSaveFlag` False. So a file the
  server only saved and then rebuilt reads as changed and the guard asks
  (the safe side); a file it created is its own regardless.

## 58. Planes, axes and regions anywhere: measured

`tests/scripts/probe_r2_sketching.py`, 29 checks of 29 (2026-11-17):

- **A plane's frame.** `IRefPlane.Transform` is the frame a sketch on the plane
  takes (rows 0-2 sketch x, y and normal, elements 9-11 the origin, metres) on
  Front, Top, Right, an offset plane, an angled plane and planes through a
  point; an empty sketch on each is deleted on exit.
- **Axes and planes through a point.** `Insert3DSketch`, `CreateLine`, the line
  picked as `Line1@3DSketch1` "EXTSKETCHSEGMENT" and `InsertAxis2(True)` make
  an axis on the line. A Perpendicular / Coincident `InsertRefPlane` passes
  through the point, and its normal faces along the direction asked; a plane
  turned 30 degrees reads its normal to 1e-5 (0.500011, 0, 0.866019).
- **Every region of a sketch.** The retry with every region built crossing
  contours (9773.62 mm³ where the union is 9773.62), a contour inside another
  stopped the automatic retry, `regions: "all"` filled that hole, and a cut of
  every region removed 52181.10 mm³ as computed. A point 1 mm off the sketch
  plane is refused before anything is drawn.

## 59. Edge reads, ids and geometry queries: measured

`tests/scripts/probe_dipper_edges.py` and `probe_query_geometry.py`
(SOLIDWORKS 2026 SP4.1, 2026-11-17):

- **Persistent ids.** `GetPersistReference3` gives a `memoryview` of a few
  hundred bytes. The call that resolves one is
  `IModelDocExtension.GetObjectByPersistReference3(id, byref errors)`; the
  `GetObjectFromPersistReference3` the code first called is not a member, so
  late binding raised `AttributeError` and every id read as gone. Ids now
  resolve to the same edges after `ForceRebuild3` and a pocket depth change,
  `add_fillet` takes them, and those of a deleted boss read as gone.
- **Curved faces' normals.** `ISurface.EvaluateAtPoint` gives 11 numbers: the
  surface normal, two principal directions, two curvatures (333.3 per metre on
  a 3 mm hole). On eight faces the outward normal was the surface normal
  reversed where `IFace2.FaceInSurfaceSense` read True, as is: the opposite of
  the API help. Values 3-5 (a direction, not the normal) made a cylinder's
  circle under a cone read concave; it reads convex now.
- **An arc in a box.** `inside_box` took an arc's whole circle, so the arcs
  where a 2 mm fillet meets a block's ends were left out of a box around the
  fillet. An arc whose circle sticks out is now measured from its ends and a
  point half way (`edge_rules.arc_extent`).
- **`SelectByRay` with `Append` false adds to the selection** (11 entities
  after 12 picks), so reading index 1 gave the first pick every time and
  `query_geometry`'s picks found a pocket's floor and 4 of its 8 edges. Each
  pick is now read and cleared: 5 of its 6 faces and all 8 edges in 2.3 s,
  against 27 s to read the plate's 1,206 face boxes for the complete answer.
- **`measure_clearance` between two 1,206-face plates** took 55 s full, 57 s
  `coarse` and 55 s with `timeout_s` 1: reading the faces was nearly all of
  it. `ClosestDistance` takes two components whole (10 mm with both points on
  two blocks, 8.2679 mm on the turned arm, as its faces); `coarse` and
  `timeout_s` now ask that first (`method: components`, exact, no faces), and
  a face's twin is read only when its pair is measured: 0.43 s for `coarse`
  and for `timeout_s` 1, 36 s for the full search, all 0.4 mm.
- **`IMassProperty.Mass` read after `Volume`** on the same object gave the
  volume: `set_density` reported 0.016 g for an 18.4 g block. Mass is read
  first now (`density._mass_facts`, `get_mass_properties`).

## 60. Equations, full circles and sketch patterns: measured

`tests/scripts/probe_equations.py`, `probe_mmpla_sketch.py` and
`probe_mmpla_params.py` (SOLIDWORKS 2026 SP4.1, 2026-11-19):

- **`IEquationMgr.Add3` returns -1 on a part with one configuration**, for
  every equation, even `"D1@Sketch1" = 25`, with `Status` -1 and `GetCount`
  still 0. Its Remarks say so: it "only works for parts having multiple
  configurations". On a part with two it returned 0 for each add with index
  -1 and one of two equations went missing. `Add2(-1, text, solve)` appends
  and returns the index, and an `Add2` equation reads in a second
  configuration added later. `set_equations` adds with `Add2(-1, ...)`;
  `Add3` is only the fallback where `Add2` is missing.
- **The indexed reads were never the problem.** `Equation(i)`, `Value(i)`
  and `GlobalVariable(i)` read the same through a plain call, `get_indexed`
  and `InvokeTypes`; they were empty because nothing had been added.
- **Units:** suffixes are accepted (`25mm`, `1in`), and a bare number is in
  document units. This install's default part template is in inches:
  `"D1@Sketch1" = 25` made the block 635 mm wide. Probes and live tests call
  `set_units` even for mm.
- **Refusals:** `Add2` returns -1 for a missing dimension and for a left side
  that already has an equation; `Equation(i) = "H" = 6 +` keeps the old text
  without an error; `Delete(99)` returns -1. SolidWorks may store `"W"= 45`
  for `"W" = 45`.
- **`ISketchArc.IsCircle()` is a long, 1 or 0, not a bool** (the API help:
  "1 if a complete circle, 0 if a partial arc"). The code compared it with
  `is True`, so every full circle read as an `arc`: `get_sketch` counted
  `{"arc": 30}` with no circle centres, and `add_sketch_constraint`
  coincident to `Origin` put the origin on the arc's curve instead of at its
  centre, which left a sketch under-defined. `com_utils.reads_as_circle`
  takes 1 (and True). `ICurve.IsCircle` is a real bool.
- **`GetSketchSegments` is not drawing order:** a circle, a centreline, a
  circle came back as both circles, then the centreline.
- **Sketch pattern copies do follow the seed.** Setting a circular pattern's
  seed diameter from 3 to 4 mm gave all 12 copies r 2. The earlier "copies
  don't follow" was the probe: it matched the seed's dimension on `value`,
  which `list_model_dimensions` gives in document units (0.118 in on the
  inch template, while `units` says `mm`, the unit `set_dimension` takes),
  so it found none and never changed it. Match on `system_value`.

## 61. Trial features play SolidWorks' error sound

From a build session of `execute_workflow` batches (up to 72 steps):
SolidWorks played its error sound over and over, though every call
succeeded.

- **The sound is a Windows sound event.** SolidWorks registers its events
  under `HKCU\AppEvents\Schemes\Apps\SLDWORKS`; `SLDWORKS_RebuildError`
  plays `Rebuild Error.wav` whenever a feature fails to build, while the
  system option "Enable sounds for SolidWorks events" is on
  (`swUserPreferenceToggle_e.swEnableSoundsForSolidWorksEvents`, toggle
  515).
- **The cause was a trial.** A one-way cut with no `reverse_direction`
  built along the sketch normal, measured, deleted it and built the other
  side. The side with no material is a failed `FeatureCut4`, so it sounded,
  although the server deleted or never kept it (the replies showed
  `direction_flipped: true`). A requested side that finds no material, and
  `make_mating_negative`'s Indent tried before shifted copies, are trials
  of the same kind.
- **The fix, in two parts.** `cut_side.material_side` reads the sketch
  plane (`ModelToSketchTransform`, inverted) and each solid body's
  `IBody2.GetBodyBox`: when every box corner lies on one side of the plane
  (within 0.001 mm), the cut goes that way once, `direction_choice:
  "from_geometry"`. A box that straddles the plane falls back to the trial,
  since a box is not the body. What trials remain run inside
  `quiet.sounds_off`, which reads toggle 515, sets it off, and puts the
  user's value back in a `finally`; it touches nothing when the toggle
  doesn't read or is already off, so nested windows restore once.
  `SOLIDWORKS_MCP_QUIET_TRIALS=0` turns it off.
- **Not wrapped:** the first build of an extrude or cut whose contours
  cross (`regions: "all"` is retried only after it failed, so the sound has
  played), `pattern_linear` deleting an empty pattern and `set_equations`
  undoing its journal (both report an error: the sound is right), and
  `emboss_text`'s redo the other way (the first boss builds, it only adds
  nothing; an engrave is a cut and gets the fix above).
- **To confirm live** (`tests/scripts/probe_quiet_trials.py`): toggle 515
  reads off during a trial and back after; a cut from a face takes one
  `FeatureCut4`. Whether SolidWorks plays the sound later, in its idle
  loop, after the toggle is back on is only heard, not read.

## 62. Hole Wizard holes and Thread features: measured

`tests/scripts/probe_hole_wizard.py` (SOLIDWORKS 2026 SP4.1, 2026-11-20;
the full table is in `openspec/changes/hole-wizard-and-threads/design.md`,
"Probe results"):

- **`HoleWizard5` takes 27 arguments, and a wrong value slot cuts without
  an error.** The vectors in `holes.wizard_values` removed exactly the hand
  volumes for every kind. `Value2` 0 on a blind clearance hole cut 6245 mm³
  of an 8000 mm³ block; a tapped hole without the cosmetic thread in
  `Value7` mills its threaded length at the major diameter.
- **Sizes read back from `IWizardHoleFeatureData2`:** the clearance in
  `HoleDiameter` (`ThruHoleDiameter` reads 0), metres; the countersink angle
  in radians. **A through tapped hole reads `TapDrillDiameter` 0** (and
  `ThreadDepth` 0): the drill is read from the bore's mouth edge instead.
- **The hole lands exactly on the picked point** (no 0.04 mm offset on
  2026), and its position sketch (first sub-feature) takes the origin
  dimensions; `set_dimension` moves the hole.
- **The thread libraries hold few fine pitches.** `Metric Tap` and `Metric
  Die` (`C:\ProgramData\SolidWorks\SOLIDWORKS 2026\thread profiles\*.sldlfp`)
  spell sizes `M10x1.0`; M30 has only `M30x2.0` and `M30x3.5`. A size not in
  the library cuts a meaningless groove, and `PitchOverride` on a coarser
  profile makes no feature. The ISO profile depends on the pitch alone, so
  `create_thread` borrows a same-pitch size's profile (`M10x1.0` for
  M30x1) and sets it on the edge with `DiameterOverride`: within 0.3% of the
  basic groove.
- **The profile sits on the edge's own diameter.** `IThreadFeatureData.Diameter`
  reads the edge's diameter, so a thread shifts with its hole or rod; that is
  why `create_thread` checks the edge (and `diameter_offset_mm` moves the
  check for print clearance). `Offset`/`OffsetDistance` are the start's
  axial offset, not a diameter: `ReverseOffset` true moves the start out of
  the material, and the length is kept.
- **Direction and reach.** A thread runs from its edge into the material
  (from the edge between a chamfer and its cylinder, into the cylinder), and
  its groove reaches one profile width past `BlindDepth`: 0.875 P for a die,
  0.75 P for a tap. Allow for it next to a shoulder or a floor.
- **Rebuild cost:** about 14 ms per turn on every later rebuild (0.95 s at
  100 turns, 2.9 s at 200); making one takes 6 to 13 s. `MAX_THREAD_TURNS`
  is 200.
- **Mating threads still touch at their run-outs.** On the imaging chamber's
  copies, an M30x1 tap and an undersized M30x1 die (0.25 mm radial
  clearance) left 1.54 mm³ in four places, at both thread ends, whatever
  the turn of one part (1.54 to 34.5 mm³ over a full turn, smallest within
  a few degrees of 0). Each groove's last turn ends at one angle, so beside
  it the other part's teeth meet uncut material. A thread relief or a longer
  chamfer clears it; turning the part doesn't.

## 63. `Extension.SaveAs2` takes eight arguments

Not yet confirmed live (2026-11-20); found in the SOLIDWORKS 2026 type
library while reading why every STL export logged a failure.

- **Signature:** `IModelDocExtension.SaveAs2(Name, Version, Options,
  ExportData, ReferencePrefixOrSuffixText, AddTextAsPrefix, Errors,
  Warnings)`: a BSTR, two longs, an IDispatch, a BSTR, a bool, then two
  by-ref longs. Only the fourth is an interface.
- **What went wrong:** the STL export called it with six arguments, Python
  `None` for the export data and the text, and `""` for the flag. The server
  log holds 97 `(-2147352571, 'Type mismatch.', None, 4)`: argument 4, the
  export data, where `None` marshals as `VT_NULL`. Every export then fell back
  to `SaveAs3`, which worked for parts.
- **Fix:** no export data is `VARIANT(VT_DISPATCH, None)` (the null runbook
  #11 gives `SelectByID2`'s callout), the text `""`, the flag `False`, and
  the out-parameters by-ref longs. `SaveAs3` stays as the fallback.
- **Assemblies get no export data** for now: `SaveAs2` never took it, so what
  its merge does to the components is unchecked. Check
  `GetExportFileData(2)` live before giving it one.

## 64. A tool call that waits half an hour without touching SolidWorks

Seen, not explained (2026-11-20). `check_printability` on a small part (41 x
3.5 x 41 mm, 10,350 triangles) got no reply for 1,800 s. The server log has
nothing from the call's start until 9 s after the client cancelled it; then
its temporary STL export ran, and the next call was answered at once. A
COM call blocked inside SolidWorks can't be cancelled, and the mesh check on
that part takes 0.04 s, so the call was most likely waiting on something
inside the server (an `await`) that the cancel released. An earlier
`check_printability` hang (2026-11-17) looked the same.

- **Mitigation:** the hot-reload relay answers a call with no reply or
  progress for `SOLIDWORKS_MCP_HANG_SECONDS` (900) with `operation_stuck`
  and restarts the server. The server log's per-call `Timing` lines show
  how far the next one gets.
- **Not the cause:** Claude Code keeps reading a server's stderr after it
  connects (it stops logging it, and `resume()`s the stream), so a full
  stderr pipe doesn't block the server.

---

## 65. `CloseDoc` and `ActivateDoc3` take a name, and titles may lack the extension

**Symptom:** with a part and an assembly of one name open (`Tray.SLDPRT` and
`Tray.SLDASM`), a call closes or activates the wrong one, or both. Closing the
assembly took the part too, and saving the assembly as `Tray.SLDASM` closed
the open part `Tray` without saving it.

**Root cause:** when Windows hides file extensions, `GetTitle` gives both
`Tray`, and `CloseDoc` / `ActivateDoc3` match the name they are given:
- `CloseDoc("Tray")` closed every document titled `Tray`;
- `CloseDoc("Tray.SLDASM")`, sent before the assembly had that file (to free
  the target of a save), closed the part `Tray`;
- `ActivateDoc3` with a name lacking its extension may activate either one
  (its API help, Remarks: `12345.sldprt` and `12345.sldasm`).

**Fix:** name the document by its full path when another loaded document
shares its title (`loaded_documents.title_shared`, `close_name`). Measured on
SOLIDWORKS 2026 (`tests/scripts/probe_aggrewell_fixes.py`, `same_title`,
2026-11-22), with extensionless titles:
- `ActivateDoc3(<full path>)` activates that document;
- `CloseDoc(<full path>)` closes that document alone;
- `CloseDoc("Tray.SLDPRT")` closes only the open part `Tray.SLDPRT`.

Free a save's target only by closing a document whose `GetPathName` *is* the
target (`saving.close_holder`). Compare documents by path, not title, when
reading back an activation or marking the active one in a list.

## 66. Old team files: unitless dimensions, dead shares, a box that won't cancel

From the GlauCO session's read-only pass over 63 old files (2026-12-19). None
of the fixes below is checked live yet; `tests/scripts/probe_glauco_findings.py`
checks them.

- **A revolution count read as millimetres.** A Thread feature's (`SweepThread`)
  D5 came back as 3000 "mm" on a thread of 3 turns (2000, 2250 for 2 and 2.25):
  the unit came only from `IDimension.GetType()`, and a type it doesn't name
  (`swDimensionParamTypeUnknown`, -1, or no answer) was taken as a length.
  `io.dimension_kind` now checks such a dimension, and a length too: an
  unnamed one whose `IDisplayDimension.GetType()` is angular
  (`swAngularDimension` 3, `swAngularOrdinateDimension` 16) is an angle, and
  one whose `Value` (document units) equals its `SystemValue` (metres or
  radians) is a plain `number` with no unit, unless the part's length unit is
  the metre. Which of -1 and 0 SolidWorks gives the revolution count is what the
  probe reads.
- **References on a share that doesn't answer.** Every file call on such a path
  waits for Windows' SMB timeouts: `list_references` and `open_model` stalled
  about 220 s a call, and an assembly with two such parts took 870 s to open
  while SolidWorks searched. `utils.share_hosts` asks each host on its SMB port
  (445) with a 2 s timeout before anything looks at a file there; a drive
  letter mapped to a share counts (`WNetGetConnectionW`).
  `GetDocumentDependencies2` with `traverse` on opens every referenced file, so
  `references.walk_references` reads one document at a time (traverse off),
  skipping files on dead hosts. `open_model` refuses such an open unless
  `missing_references` says `skip` or `search`.
- **Skipping the search.** No single option stops SolidWorks trying a
  reference's saved path, so `missing_references: "skip"`
  (`reference_check.open_skipping`) keeps SolidWorks from needing the files:
  an assembly opens in Large Design Review (`IDocumentSpecification.ViewOnly`
  through `OpenDoc7`: nothing loaded) and `IAssemblyDoc.SelectiveOpen(True,
  False)` loads the components selected with `IComponent2.Select4` (those whose
  files are there); a drawing opens in detailing mode
  (`IDocumentSpecification.DetailingMode`). For that open, "Search file
  locations for external references" (`swUseFolderSearchRules`) is off and
  "Load referenced documents" (`swLoadExternalReferences`) is None, both put
  back after. `SetUserPreferenceToggle` returns nothing (`VT_VOID` in the type
  library), so only an exception says it failed;
  `SetUserPreferenceIntegerValue` returns False.
- **The low-memory box.** "Your system is running critically low on committed
  memory... Do you want to continue?" (`SOLIDWORKS Design`, Yes and No, no
  Cancel) ignores Esc and `WM_CLOSE`, so the dialog watchdog can't cancel it,
  and SolidWorks opens one more for each command it refuses: 28 were stacked.
  The adapter now looks for it before each call (Win32 and UI Automation, only
  while a modal dialog disables the frame) and refuses the call
  (`solidworks_low_memory`) with the box quoted. Pressing No for it is
  SolidWorks' own advice; whether the watchdog may is the user's decision.

---

## 67. `ICurve.Evaluate2` takes the curve's own parameters, not the edge's

**Symptom:** points read along an edge land off it. A slot's section came out
47.85 mm² instead of 76.27, its loop 0.5 to 7.25 mm from the slot's axis where
every edge runs 3 to 7.

**Root cause:** `IEdge.GetCurveParams2` gives the edge's start and end
parameters ([6] and [7]), but `ICurve.Evaluate2` at those values missed the
edge on every section edge measured, lines included (SOLIDWORKS 2026 SP4.1,
`tests/scripts/probe_glauco_sections.py`, `arcs`, `edge_reads`, 2026-12-19).
A circle's parameter range is still its angle, so a whole arc read by its
centre, radius and ends came out right; only points taken off the curve went
wrong.

**Fix:** read points with `IEdge.Evaluate2` at `GetCurveParams2`'s range,
which followed every edge, or on the curve over `ICurve.GetEndParams` or the
parameters `ICurve.ReverseEvaluate` gives at the edge's ends (both followed
too). Check a range before trusting it: the first and last points are the
edge's ends and the middle lies on the edge (`IEdge.GetClosestPointOn`), as
`cross_section._reader` does. Pick a half circle's side by which middle the
edge holds, not by a point taken off the curve.

---

## 68. A SolidWorks may have no entry of its own in the running object table

**Symptom:** with `SOLIDWORKS_MCP_SOLIDWORKS_PID` set to a running
SolidWorks' process id, or to `auto`, the server found no SolidWorks to bind.

**What the running object table (ROT) held** (read with `EnumRunning` and
`GetDisplayName`, attach-only):

- 2026-12-15: SolidWorks 43888 had an entry of its own,
  `SolidWorks_PID_43888`. SolidWorks 36532, started 4 s after it (parent
  `svchost`), had no entry at all while 43888 ran, and got the shared entry
  only after 43888 exited.
- 2026-12-19: SolidWorks 19204, the only one running, started from the
  3DEXPERIENCE launcher (parent `svchost`, a plain `sldworks.exe` command
  line), had only the shared entry `!{666AAEE2-7A21-40FC-B768-2078840A88C3}`:
  the CLSID of `SldWorks.Application`, which `GetActiveObject` looks up.
- 2026-12-19, later: SolidWorks 34392, started with `Start-Process` on the
  full path `C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe` from
  Windows PowerShell (parent `powershell.exe`), had both: its own
  `SolidWorks_PID_34392` and the shared entry.
- 2026-12-19, evening: with none running, SolidWorks 26272 and then 15400
  were started that same way, 41 s apart, and later 38792 beside 26272. Each
  had its own entry within 8 s of starting (`SolidWorks_PID_26272`,
  `_15400`, `_38792`), and with two running the ROT held two shared entries.
  The second of a pair opened with a box that has only OK: "A journal file
  could not be created. Auto recover will not work. Another session of
  SOLIDWORKS may already be running on this machine." It only means
  auto-recover is off in that session; its frame window appeared once OK
  was pressed.
- **So far, how it was started decides it:** both sessions started from the
  launcher (parent `svchost`) had no entry of its own, and all four started
  directly had one, also a second one beside a first. How 43888 was started
  wasn't recorded. Start a second SolidWorks directly for an agent.

**Checked live** (2026-12-19, SolidWorks 34392, attach-only, no documents):
binding either entry gives that session's working `ISldWorks`. The shared
entry's `GetProcessID` answered 34392 in 0.007 s, and its `Frame` window
(200016) belongs to process 34392. A server pinned to 34392 connected through
`SolidWorks_PID_34392` in 0.031 s and, with that entry hidden from its census,
through the shared entry in 0.037 s: the same window, revision 34.4.1. Two
SolidWorks at once passed the live test plan the same evening
(`live-test-plan-two-solidworks.md`, "Run with two SolidWorks"). Not seen
live yet: a SolidWorks that really has no entry of its own (19204 exited
before it could be checked). A SolidWorks whose window has closed can stay
running without windows: 38792, closed with `WM_CLOSE` before it had opened a
document, kept both its entries and stayed idle for over 7 minutes until it
was ended, while 26272 and 15400, which had opened documents, exited 8 and
16 s after theirs. An `auto` server counts such a SolidWorks as free and
binds it. A script that reads
`Frame` from a freshly bound entry must flag it `ISldWorks` first, as connect
does: unflagged, pywin32 calls the `IFrame` it returns and gets "Member not
found" (the shape of #12).

**What the server does** (`adapters/solidworks/instances.py`):

- lists the `SLDWORKS.exe` processes through Win32 (a toolhelp snapshot, no
  COM);
- binds a SolidWorks through its own entry when it has one;
- otherwise binds the shared entry and asks `ISldWorks.GetProcessID` which
  SolidWorks it is: one read-only call, which waits while that SolidWorks is
  busy, made only when a listed SolidWorks has no entry of its own;
- names in the error any SolidWorks it can't reach, and the one that holds
  the shared entry. `run_api_snippet`'s host attaches the same way.

**Limit:** the shared entry leads to one SolidWorks at a time. A second one
with no entry of its own can't be reached through the ROT until the first
closes, so two agents get two SolidWorks only when at least one of them has
an entry of its own.

**Other ways to reach a given SolidWorks** (written up, not built):

1. **Start SolidWorks the way that registers `SolidWorks_PID_<pid>`.** So
   far that is starting `SLDWORKS.exe` directly (above, four times out of
   four), and the setup docs say so. Still to record, beside each
   session's ROT entries: the Start menu shortcut and COM (`-Embedding`).
2. **An add-in that registers each session.** A SolidWorks add-in, loaded at
   start, gets its session's `ISldWorks` in `ConnectToSW` and can register it
   in the ROT under a name of its own (for example `SolidWorksMcp_PID_<pid>`),
   which the server would read like `SolidWorks_PID_<pid>`. Add-ins are
   SolidWorks' supported extension point. The cost: building a DLL,
   registering it per user (`HKCU`), and the user enabling it.
3. **A SolidWorks the server starts for itself.** `CoCreateInstance` with
   `CLSCTX_LOCAL_SERVER` (pywin32 `DispatchEx`) returns a pointer to the
   instance COM gives it, so no ROT entry is needed. Whether that is a new
   process depends on how SolidWorks registers its class object: with
   `REGCLS_MULTIPLEUSE`, COM hands back the running one. A COM-started
   3DEXPERIENCE session must still sign in, and the live-test harness saw
   that edition refuse to relaunch from `sldworks.exe` (#26), though a
   direct start worked on 2026-12-19. The server must not start SolidWorks
   unless the user asks (CLAUDE.md), so this would be an opt-in setting (for
   example `SOLIDWORKS_MCP_SOLIDWORKS_PID=start`) whose server also closes the
   SolidWorks it started.
4. **`AccessibleObjectFromWindow(hwnd, OBJID_NATIVEOM, ...)`**: how Office
   hands out each window's object model. SolidWorks isn't known to answer it;
   one attach-only check on its frame window would settle it.

Found 2026-12-19 by an attach-only live check of branch
`claude/gallant-hermann-e0b437`.

---

## Adapter wiring traps — not COM, same silent-failure shape

These are not SolidWorks issues, but they fail the same way: the code imports, the tests
pass, and the thing you wrote never runs.

### A method written at module scope in a mixin file is unreachable

`adapters/solidworks/io.py` defines `SolidWorksIOMixin`. A method accidentally left at
module scope — one indentation level out — still imports cleanly, still passes every
mock-adapter test, and still satisfies "does this capability exist on every layer" checks.
But `PyWin32Adapter` then resolves the name to `SolidWorksAdapter`'s "not implemented"
default, so every call returns that error and the COM implementation never executes.

Nothing in a normal test run catches this. Assert the owning class directly:

```python
owner = next(
    (klass.__name__ for klass in PyWin32Adapter.__mro__ if name in vars(klass)),
    None,
)
assert owner == "SolidWorksIOMixin"
```

### `_attempt(..., default=X)` hides the difference between "returned nothing" and "raised"

The adapter's `_attempt` helper swallows the exception and hands back the default, so a
`None` result has two very different meanings. When diagnosing a COM call that "returns
`None`", call it raw and catch explicitly before drawing any conclusion:

```python
try:
    raw = drawing.InsertModelAnnotations3(0, 8, True, True, False, False)
    print("returned", type(raw).__name__, raw)
except Exception as exc:
    print("raised", type(exc).__name__, exc)
```

Both investigations behind #13 and #18 came close to the wrong conclusion because a
swallowed `TypeError` was indistinguishable from a genuine empty result.

---

## Operational: heavy documents can crash SolidWorks — throttle the loop

Not a COM API pitfall, but it kills a batch run the same way: silently, mid-loop.

**Symptom:** a batch that opens/exports/closes many parts runs fine for the small ones,
then on a large part (observed ~1.5–1.7 MB `.SLDPRT`, 70+ features) the export fails —

```text
Failed to export STL: ... STL export failed for <path> (tried Extension.SaveAs2 and SaveAs3)
```

— and `SLDWORKS.exe` itself dies. Every call after that returns
`(-2147023174, 'The RPC server is unavailable.')` and `get_model_info` comes back
all-`null` / `type: "Unknown"`. Reopening SolidWorks does **not** fix it — the adapter
still holds the dead COM pointer (see runbook item #3); the MCP server has to be
restarted to reconnect.

**Why:** back-to-back open → tessellate/export → close with no pause gives SolidWorks no
time to release memory and finish background work between documents. Heavy parts
(multibody, large feature trees, imported geometry) push it over.

**What to do in a batch loop:**

- **Throttle.** Put a real pause (~10 s worked here) between parts — after `close_model`,
  before the next `load_part`. Small parts don't need it; you won't know which are heavy
  up front, so pace the whole loop.
- **Do the heavy files last** and don't retry-storm — if a big part fails its export,
  record it and move on rather than reopening it immediately.
- **Check the file size first.** A `.SLDPRT` over ~1 MB, or a component list with
  imported/multibody parts, is the risk set — widen the pause or skip in an unattended run.
- **Detect the crash and stop.** After a failed export, one `get_model_info` returning
  `type: "Unknown"` with `null` path means the COM handle is gone. Abort the loop and
  surface it — every remaining iteration will just fail. Do not report the run as
  complete.

Found 2026-09-05 doing per-part STL export from an assembly (issue #91 follow-up).

---

## `RunMacro2` — module name must match, and the `.swp` must be binary

`ISldWorks::RunMacro2(FilePathName, ModuleName, ProcedureName, Options, Error)`:

- **`Error` (5th arg) is `VT_BYREF | VT_I4` out**, not a plain int. Under pywin32 late
  binding a bare `0` raises `DISP_E_TYPEMISMATCH` ('Type mismatch.', arg index 5) before
  SolidWorks ever sees the file. Pass a `VARIANT(VT_BYREF|VT_I4, 0)` and read the code
  back from `.value` (`_byref_long` in `pywin32_adapter.py`).
- **The code it writes back is `swRunMacroError_e`** (not in the type library;
  `_SW_RUN_MACRO_ERROR` maps it). `0` = `NoError`. **`22` = `Invalidindex`** — `RunMacro2`
  could not resolve `ModuleName`/`ProcedureName` in the project.
- **SolidWorks names the module `<stem>1`.** `Tools -> Macro -> New` on `sample_macro.swp`
  creates module **`sample_macro1`**. SW's own doc example does the same
  (`RunMacroSub.swp` -> module `RunMacroSub1`). Passing the file stem as `ModuleName`
  gets you error 22. The real name is in the `.swp`'s plaintext `PROJECT` stream as
  `Module=<name>` — `_parse_vb_module_name` reads it from the raw bytes when the file
  starts with the OLE2 magic `D0 CF 11 E0`.
- **A `.swp` `RunMacro2` can run must be a binary OLE compound file.** A hand-written
  text file (even with the right `Attribute VB_Name` line, even renamed `.swp`) is
  rejected with a modal **`Cannot open <path>`** dialog — which *blocks the COM STA
  thread with no timeout* (a 2+ minute hang was observed). To get a runnable `.swp` you
  currently have to author it inside SolidWorks (`Tools -> Macro -> New`, or Edit + Save
  in the VBA IDE). Generating one from source text is an open gap.

Found 2026-09-05 wiring `execute_macro` end-to-end against live SW 2026 (issue #91).

---

## Reference: Where to look things up

| Question | Where to look |
|---|---|
| Which class owns a method? | `gen_py/3.13/83A33D31-*x0x34x0.py` — search `def MethodName` and note the class above it |
| Is a name a method or property? | In gen_py class: `def Name(...)` = method; `"Name": (...)` in `_prop_map_get_` = property |
| What DISPID does a method have? | `InvokeTypes(DISPID, ...)` line in the gen_py method body |
| Does a method return IFeature? | Check return type: `(9, 0)` = VT_DISPATCH (object); `(24, 0)` = VT_I4 (integer) |
| Full COM threading rules | See "COM threading architecture" in [CLAUDE.md](https://github.com/andrewbartels1/SolidworksMCP-python/blob/main/CLAUDE.md) |
| Runbook for live debugging | See "Troubleshooting Runbook" section in [CLAUDE.md](https://github.com/andrewbartels1/SolidworksMCP-python/blob/main/CLAUDE.md) |
