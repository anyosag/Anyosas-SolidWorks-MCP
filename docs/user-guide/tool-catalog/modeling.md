# Modeling Tools

Create and manipulate SolidWorks parts, assemblies, and drawings. These are the foundational tools for any CAD workflow — opening files, creating features (extrude, revolve), and querying/setting driven dimensions.

> **Prerequisite:** An active SolidWorks session. Most feature tools require an open Part document.

**Total tools in this category: 47**

---

### `open_model`

Open a part, assembly or drawing from disk and make it the active document.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ | `` | Full path to the SolidWorks file (.sldprt, .sldasm, .slddrw) |
| `read_only` | `bool` | — | `False` | Open it read-only, to look at the file without risking it: SolidWorks then saves nothing over it. A document already open for editing stays as it is |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt"
}
```

---

### `create_part`

Create a new, empty part document and make it active, ready for `create_sketch`.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | A label for your own reference; SolidWorks names the new part itself (Part1, ...) and the file takes the name of the path you save it to with save_part |
| `template` | `str?` | — | `None` | Part template (.prtdot) path; omit to use the SolidWorks default |
| `units` | `str?` | — | `None` | Document units |
| `material` | `str?` | — | `None` | Material name |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `create_assembly`

Create a new, empty assembly document and make it active, ready for `insert_component`.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | A label for your own reference; SolidWorks names the new assembly itself (Assem1, ...) and the file takes the name of the path you save it to with save_assembly |
| `template` | `str?` | — | `None` | Assembly template (.asmdot) path; omit to use the SolidWorks default |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `create_drawing`

Create a new, empty drawing document and make it active.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | A label for your own reference; SolidWorks names the new drawing itself (Draw1, ...) and the file takes the name of the path you save it to with save_file |
| `template` | `str?` | — | `None` | Drawing template (.drwdot) path; omit to use the SolidWorks default |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `close_model`

Close the active document, saving it first only if asked.

**Prerequisite:** An active open document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `save` | `bool` | — | `False` | Save the model before closing |
| `overwrite_modified_references` | `bool` | — | `False` | Set true only after the user agreed: lets saving an assembly also overwrite the user's own modified part files that a `confirmation_required` error listed. |
| `close_leftovers` | `bool` | — | `False` | Also close documents SolidWorks still has loaded with no window that no open document uses, such as parts left by an assembly that was closed. Ones with unsaved changes stay open and are listed |
| `keep_active` | `bool` | — | `False` | With close_leftovers: leave the active document open |

**Sample call:**

```json
{}
```

---

### `create_extrusion`

Extrude the sketch you just closed into a solid boss, added to the active part.

**Prerequisite:** Active part with an active sketch (exit sketch first with exit_sketch)

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `sketch_name` | `str?` | — | `None` | Sketch to use, by its name in the feature tree (e.g. "Sketch2"); omit to use the sketch `exit_sketch` closed last |
| `depth` | `float` | ✅ | `` | Extrusion depth in millimeters |
| `reverse` | `bool?` | — | `None` | Reverse direction alias |
| `draft_angle` | `float` | — | `0.0` | Draft angle in degrees |
| `draft_outward` | `bool` | — | `False` | _DRAFT_OUTWARD_BOSS |
| `start_offset_mm` | `float` | — | `0.0` | _START_OFFSET |
| `reverse_direction` | `bool` | — | `False` | Reverse extrusion direction |
| `both_directions` | `bool` | — | `False` | Extrude symmetrically about the sketch plane (mid-plane): `depth` is the total thickness, half on each side |
| `thin_feature` | `bool` | — | `False` | Make a thin wall of `thin_thickness` from the sketch's outline; the sketch may be an open chain (a bent plate's centreline) |
| `thin_thickness` | `float?` | — | `None` | Wall thickness in mm; required with thin_feature |
| `thin_side` | `Literal['one_side', 'other_side', 'mid_plane']` | — | `one_side` | Which side of the sketch line the thin wall grows on: one_side, other_side, or mid_plane (half each side) |
| `end_condition` | `str` | — | `Blind` | End condition type |
| `merge_result` | `bool` | — | `True` | Merge with existing geometry |
| `regions` | `Literal['all']?` | — | `None` | _REGIONS |

**Sample call:**

```json
{
  "depth": 25.0
}
```

---

### `create_revolve`

Revolve a closed sketch around an axis, adding a solid to the active part.

**Prerequisite:** Active part with an active sketch containing the profile and axis

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `sketch_name` | `str?` | — | `None` | Sketch to use, by its name in the feature tree (e.g. "Sketch2"); omit to use the sketch `exit_sketch` closed last |
| `axis_entity` | `str?` | — | `None` | A reference axis to revolve about, by its name in the feature tree (e.g. "Axis1" from `create_axis`); omit to use the centreline drawn in the sketch |
| `angle` | `float` | ✅ | `` | Revolve angle in degrees |
| `reverse_direction` | `bool` | — | `False` | Reverse revolve direction |
| `both_directions` | `bool` | — | `False` | Revolve in both directions |
| `thin_feature` | `bool` | — | `False` | Create as thin wall feature |
| `thin_thickness` | `float?` | — | `None` | Thickness for thin wall feature in mm |
| `merge_result` | `bool` | — | `True` | Merge with existing geometry |

**Sample call:**

```json
{
  "angle": 360.0
}
```

---

### `create_cut_revolve`

Cut material away by revolving a closed sketch around an axis: grooves, seats.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `sketch_name` | `str?` | — | `None` | Sketch to use, by its name in the feature tree (e.g. "Sketch2"); omit to use the sketch `exit_sketch` closed last |
| `axis_entity` | `str?` | — | `None` | A reference axis to revolve about, by its name in the feature tree (e.g. "Axis1" from `create_axis`); omit to use the centreline drawn in the sketch |
| `angle` | `float` | — | `360.0` | Degrees to revolve the profile; 360 (the default) cuts all round |
| `reverse_direction` | `bool` | — | `False` | Revolve the other way round the axis |
| `both_directions` | `bool` | — | `False` | Revolve `angle` degrees each way from the sketch (180 at most) |

**Sample call:**

```json
{}
```

---

### `get_dimension`

Read one dimension of the active model by its full name, e.g. "D1@Sketch1".

**Prerequisite:** Active document with named dimensions

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str?` | — | `None` | Dimension name (e.g., 'D1@Sketch1', 'D1@Boss-Extrude1') |
| `dimension_name` | `str?` | — | `None` | Dimension name alias |
| `configurations` | `List[str] \| str?` | — | `None` | Also read it in these configurations: "all" or names, e.g. ["Rest", "Pressed"]. Each value comes back in by_configuration |

**Sample call:**

```json
{}
```

---

### `set_dimension`

Change one dimension of the active model and rebuild.

**Prerequisite:** Active document with named dimensions

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str?` | — | `None` | Dimension name (e.g., 'D1@Sketch1', 'D1@Boss-Extrude1') |
| `dimension_name` | `str?` | — | `None` | Dimension name alias |
| `value` | `float` | ✅ | `` | New value in the dimension's own unit: millimetres for a length, degrees for an angle, a whole number for a count (a pattern's instances). list_model_dimensions gives each one's `units`. |
| `units` | `str?` | — | `None` | Not used; kept for old callers |
| `configurations` | `List[str] \| str?` | — | `None` | Configurations to set it in: "this", "all" or names, e.g. ["Pressed"]. Omit with one configuration; with several, say which. by_configuration reads each back |

**Sample call:**

```json
{
  "value": 50.0
}
```

---

### `set_units`

Set the active document's length units: mm, cm, m, in or ft.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `unit_system` | `str` | ✅ | `` | Linear unit system: mm, cm, m, in, or ft |

**Sample call:**

```json
{
  "unit_system": "example"
}
```

---

### `create_cut_extrude`

Cut material from the active part with a closed sketch profile: holes, slots, windows.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `depth` | `float` | ✅ | `` | Cut depth in millimeters |
| `draft_angle` | `float` | — | `0.0` | Draft angle in degrees |
| `draft_outward` | `bool` | — | `False` | _DRAFT_OUTWARD_CUT |
| `start_offset_mm` | `float` | — | `0.0` | _START_OFFSET |
| `reverse_direction` | `bool?` | — | `None` | Usually leave unset: a one-way cut then goes toward the part when it lies all on one side of the sketch plane, and otherwise tries both sides and keeps the one that removes more material (on a tie, the side along the sketch normal, where create_extrusion grows). true cuts along the sketch normal, the side create_extrusion grows into by default; false cuts against it (from a sketch on a face, into the part). A set side that has no material is cut the other way instead, and the reply sets direction_flipped |
| `end_condition` | `str` | — | `Blind` | 'Blind' (cut 'depth' mm), 'MidPlane' ('depth' mm in total, half each side of the sketch plane), 'ThroughAll' (through the body, one way) or 'ThroughAllBoth' (through the body both ways, for a sketch inside the body) |
| `both_directions` | `bool` | — | `False` | With end_condition 'ThroughAll', cut through the body both ways (same as 'ThroughAllBoth') |
| `sketch_name` | `str?` | — | `None` | Sketch to cut from, e.g. 'Sketch3'. If omitted, the sketch most recently created/exited in this session is used, but only if it still exists in the model — there is no other fallback. Pass this explicitly whenever more than one unconsumed sketch could exist, or after any operation that might have changed the active sketch. |
| `regions` | `Literal['all']?` | — | `None` | _REGIONS |

**Sample call:**

```json
{
  "depth": 25.0
}
```

---

### `emboss_text`

Raise a text label off the active part, or engrave it in, in one call.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `plane` | `str?` | — | `None` | Plane to write on: 'Front', 'Top', 'Right' or a plane in the part (e.g. 'Plane1'). Give this or face_point |
| `face_point` | `List[float]?` | — | `None` | Instead of plane: [x, y, z] mm on a flat face; a reference plane is made on the face and the text written on it |
| `depth` | `float` | ✅ | `` | How far the text stands up (emboss) or goes in (engrave), mm |
| `mode` | `Literal['emboss', 'engrave']` | — | `emboss` | 'emboss' raises the text off the part; 'engrave' cuts it in |
| `reverse_direction` | `bool?` | — | `None` | Usually leave unset: an emboss that adds nothing (it grew into the part) is made again the other way, and an engrave cuts the side with more material. Set it to choose, as create_extrusion's and create_cut_extrude's reverse_direction |

**Sample call:**

```json
{
  "depth": 25.0
}
```

---

### `add_fillet`

Round edges of the active part with a constant-radius fillet.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `radius` | `float` | ✅ | `` | Fillet radius in millimeters |
| `edge_names` | `List[str]` | ✅ | `` | Edges (or faces) to fillet. Accepts a topology name (e.g. 'Edge<1>'), a coordinate hint in metres ('x,y,z') to select the nearest edge, or 'face:x,y,z' to select a whole face — which fillets every edge bounding it in one call. Prefer 'face:' over a coordinate on an edge that sits exactly on a shared boundary between two faces (e.g. a hole rim flush with a flat face): the nearest-edge match there can silently resolve to a different, unrelated edge. Leave empty to use whatever is *currently selected* in the live SolidWorks UI (e.g. entities read back via get_selected_entities and left selected) without touching the selection — this is the most reliable option when the user has hand-picked specific edges, since it never round-trips through coordinates. Falls back to filleting all edges only if nothing at all is selected. |
| `edge_ids` | `List[str]` | ✅ | `` | Edges by the ids select_edges gave with with_ids (they last across rebuilds); they are selected first. Not with edge_names |

**Sample call:**

```json
{
  "radius": 15.0,
  "edge_names": "MCP_Demo_Part",
  "edge_ids": []
}
```

---

### `add_chamfer`

Bevel edges of the active part with a chamfer: `distance` along one face at `angle` (45 by default).

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `distance` | `float` | ✅ | `` | Chamfer distance in millimeters, along one of the edge's faces |
| `angle` | `float` | — | `45.0` | Chamfer angle in degrees, between 0 and 90; 45 makes both legs equal to distance |
| `flip` | `bool` | — | `False` | Measure distance along the edge's other face (swaps the long and short legs of an angled chamfer) |
| `edge_names` | `List[str]` | ✅ | `` | Edges (or faces) to chamfer. Accepts a topology name (e.g. 'Edge<1>'), a coordinate hint in metres ('x,y,z') to select the nearest edge, or 'face:x,y,z' to select a whole face — which chamfers every edge bounding it in one call. Prefer 'face:' over a coordinate on an edge that sits exactly on a shared boundary between two faces (e.g. a hole rim flush with a flat face): the nearest-edge match there can silently resolve to a different, unrelated edge. Leave empty to use whatever is *currently selected* in the live SolidWorks UI (e.g. entities read back via get_selected_entities and left selected) without touching the selection — this is the most reliable option when the user has hand-picked specific edges, since it never round-trips through coordinates. Falls back to chamfering all edges only if nothing at all is selected. |
| `edge_ids` | `List[str]` | ✅ | `` | Edges by the ids select_edges gave with with_ids (they last across rebuilds); they are selected first. Not with edge_names |

**Sample call:**

```json
{
  "distance": 10.0,
  "edge_names": "MCP_Demo_Part",
  "edge_ids": []
}
```

---

### `create_sweep`

Sweep a closed profile sketch, or a circle, along a path to make a solid (Insert > Boss/Base > Sweep).

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `path` | `str` | ✅ | `` | The path: a sketch, or a curve feature such as a helix from create_helix |
| `twist_along_path` | `bool` | — | `False` | Twist along path |
| `twist_angle` | `float` | — | `0.0` | Twist angle in degrees |
| `merge_result` | `bool` | — | `True` | Merge with existing geometry |
| `circular_profile_diameter_mm` | `float?` | — | `None` | Sweep a circle of this diameter, mm, centred on the path: no profile sketch needed (a wire, a spring, a pipe) |

**Sample call:**

```json
{
  "path": "Helix/Spiral1",
  "circular_profile_diameter_mm": 2.0
}
```

---

### `create_helix`

Draw a helix or flat spiral curve on a new circle sketch (Insert > Curve > Helix/Spiral). Give two of pitch, height and turns; the helix runs along the plane's normal from the circle. The reply reads the curve's start, end and hand back from SolidWorks.

**Prerequisite:** SolidWorks running, an open part

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `plane` | `str` | — | `Top` | Plane of the base circle (Front, Top, Right or a part plane); axis = its normal |
| `center` | `List[float]` | — | `[0, 0]` | Circle centre [x, y] in the plane's sketch coordinates, mm |
| `diameter_mm` | `float` | ✅ | `` | Circle diameter, mm: the helix's (at its start if tapered) |
| `pitch_mm` | `float?` | — | `None` | Distance between turns, mm; give two of pitch_mm, height_mm, revolutions |
| `height_mm` | `float?` | — | `None` | Length along the axis, mm |
| `revolutions` | `float?` | — | `None` | Number of turns; may be fractional |
| `spiral` | `bool` | — | `False` | A flat spiral (pitch_mm, revolutions) instead |
| `start_angle_deg` | `float` | — | `0.0` | Start angle, degrees |
| `clockwise` | `bool` | — | `False` | SolidWorks' Clockwise option |
| `reverse_direction` | `bool` | — | `False` | Run against the plane's normal |
| `taper_angle_deg` | `float` | — | `0.0` | Taper, degrees: positive widens it, negative narrows it |

**Sample call:**

```json
{
  "plane": "Top",
  "diameter_mm": 20.0,
  "pitch_mm": 5.0,
  "revolutions": 4.0
}
```

---

### `create_spring`

Model a helical compression spring: a round wire swept along a helix, closed or ground ends. Closed ends add a dead coil at each end at pitch = wire (a variable-pitch helix); ground ends are also cut flat. The free length matches `calculate_spring` (p N + d plain, p N + 3d closed, p N + 2d closed and ground). The reply gives the coil counts, free length, wire length and volume, the hand SolidWorks built, and the measured volume before and after.

**Prerequisite:** SolidWorks running, an open part (best a new one)

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `wire_diameter_mm` | `float` | ✅ | `` | Wire diameter d, mm |
| `outer_diameter_mm` | `float?` | — | `None` | Outer coil diameter, mm; or mean_diameter_mm |
| `mean_diameter_mm` | `float?` | — | `None` | Mean coil diameter D (outer minus wire), mm |
| `pitch_mm` | `float` | ✅ | `` | Active coils' pitch, centre to centre, mm; over the wire |
| `active_coils` | `float` | ✅ | `` | Active coils N_a |
| `ends` | `Literal['plain', 'closed', 'closed_ground']` | — | `closed` | closed: a dead coil at each end; closed_ground: also cut flat; plain: none |
| `hand` | `Literal['right', 'left']` | — | `right` | Coil hand |
| `plane` | `str` | — | `Top` | Plane it stands on, at its origin; axis = its normal |
| `expect` | `object?` | — | `None` | Check after it: volume_mm3, bounding_box_mm [x, y, z], solid_body_count |

**Sample call:**

```json
{
  "wire_diameter_mm": 1.0,
  "outer_diameter_mm": 10.0,
  "pitch_mm": 3.0,
  "active_coils": 6,
  "ends": "closed_ground"
}
```

---

### `calculate_spring`

Size a helical compression spring without SolidWorks: rate k = G d^4 / (8 D^3 N_a), total coils, solid height, free length and pitch, and the force and Wahl-corrected shear stress at a working point and at solid. Warns for a spring index outside 4 to 12, active coils outside 3 to 15, a buckling-prone free length, or a load past solid.

**Prerequisite:** none (pure arithmetic)

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `wire_diameter_mm` | `float` | ✅ | `` | Wire diameter d, mm |
| `outer_diameter_mm` | `float?` | — | `None` | Outer coil diameter, mm; or mean_diameter_mm |
| `mean_diameter_mm` | `float?` | — | `None` | Mean coil diameter D (outer minus wire), mm |
| `active_coils` | `float` | ✅ | `` | Active coils N_a |
| `ends` | `Literal['plain', 'closed', 'closed_ground']` | — | `closed` | closed: a dead coil at each end; closed_ground: also cut flat; plain: none |
| `shear_modulus_gpa` | `float` | — | `69.0` | Shear modulus G, GPa: 69 stainless 302, 79.3 music wire |
| `pitch_mm` | `float?` | — | `None` | Active coils' pitch, mm; or free_length_mm |
| `free_length_mm` | `float?` | — | `None` | Free length, mm |
| `deflection_mm` | `float?` | — | `None` | Working deflection, mm |
| `length_mm` | `float?` | — | `None` | Working (compressed) length, mm |
| `force_n` | `float?` | — | `None` | Working force, N |

**Sample call:**

```json
{
  "wire_diameter_mm": 1.0,
  "outer_diameter_mm": 10.0,
  "active_coils": 6,
  "pitch_mm": 3.0,
  "deflection_mm": 5.0
}
```

---

### `create_loft`

Loft a solid through two or more closed profile sketches, in order (Insert > Boss/Base > Loft).

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `profiles` | `List[str]` | ✅ | `` | List of profile names or IDs |
| `guide_curves` | `List[str]?` | — | `None` | List of guide curve names or IDs |
| `start_tangent` | `str?` | — | `None` | Start tangent condition |
| `end_tangent` | `str?` | — | `None` | End tangent condition |
| `merge_result` | `bool` | — | `True` | Merge with existing geometry |

**Sample call:**

```json
{
  "profiles": [
    "Sketch1",
    "Sketch2"
  ]
}
```

---

### `insert_component`

Insert a part or sub-assembly file into the active assembly with its origin at a point in mm.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ | `` | Absolute path to the .sldprt or .sldasm to insert |
| `x` | `float` | — | `0.0` | X position in millimetres |
| `y` | `float` | — | `0.0` | Y position in millimetres |
| `z` | `float` | — | `0.0` | Z position in millimetres |
| `fixed` | `bool?` | — | `None` | true fixes the component, false floats it (also the first one, which SolidWorks fixes by itself); leave it out for SolidWorks' choice |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt"
}
```

---

### `add_mate`

Mate two components of the active assembly: coincident, concentric, parallel, perpendicular, tangent, distance or angle.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component_a` | `str` | ✅ | `` | First component instance name, as reported by list_components |
| `component_b` | `str` | ✅ | `` | Second component instance name |
| `entity_a` | `str?` | — | `None` | Named reference plane or axis on the first component, e.g. 'Front Plane'; defaults to 'Front Plane' when face_a is not given either |
| `entity_b` | `str?` | — | `None` | Named reference plane or axis on the second component; defaults to 'Front Plane' when face_b is not given either |
| `face_a` | `List[float]?` | — | `None` | [x, y, z] in mm on a face of the first component, in that part's own coordinates (as it was modelled), instead of entity_a: e.g. a point on a pin's round face for a concentric mate |
| `face_b` | `List[float]?` | — | `None` | [x, y, z] in mm on a face of the second component, in its own part coordinates, instead of entity_b |
| `mate_type` | `str` | — | `coincident` | coincident, concentric, perpendicular, parallel, tangent, distance or angle |
| `alignment` | `str` | — | `aligned` | aligned, anti_aligned or closest |
| `distance` | `float` | — | `0.0` | Distance in millimetres, for a distance mate |
| `angle` | `float` | — | `0.0` | Angle in degrees, for an angle mate |
| `flip` | `bool` | — | `False` | For a distance or angle mate: put component_b on the other side of the distance or angle (SolidWorks picks a side, not always the one you meant) |

**Sample call:**

```json
{
  "component_a": "example",
  "component_b": "example"
}
```

---

### `set_component_state`

Fix or float a component of the active assembly, or make a sub-assembly rigid or flexible.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component` | `str` | ✅ | `` | Component instance name, as reported by list_components |
| `fixed` | `bool?` | — | `None` | true fixes the component in place; false floats it so mates can move it; leave it out to keep it as it is |
| `flexible` | `bool?` | — | `None` | For a sub-assembly: true lets its own mates move inside this assembly (a crank that turns); false makes it rigid; leave it out to keep it as it is |

**Sample call:**

```json
{
  "component": "example"
}
```

---

### `set_component_visibility`

Hide or show components of the active assembly, as the tree's Hide and Show do.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `components` | `List[str]` | ✅ | `` | Component names as list_components gives them, e.g. ["cover-1"]; a part inside a sub-assembly as "hinge-1/pin-1" |
| `visible` | `bool` | ✅ | `` | true shows them, false hides them |

**Sample call:**

```json
{
  "components": [],
  "visible": false
}
```

---

### `replace_component`

Replace a component of the active assembly with another part or assembly file, keeping its place and the mates that still find their faces.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component` | `str` | ✅ | `` | The top-level component to replace, as list_components names it, e.g. 'Part1-1' |
| `file_path` | `str` | ✅ | `` | Absolute path to the .sldprt or .sldasm that takes its place |
| `configuration` | `str?` | — | `None` | The new file's configuration to use. Leave it out to match by name, SolidWorks' default |
| `all_instances` | `bool` | — | `False` | Replace every instance of the old file, not only this one |
| `reattach_mates` | `bool` | — | `True` | Let SolidWorks reattach the component's mates to the new file's faces; those that can't are listed in mate_errors |

**Sample call:**

```json
{
  "component": "Part1-1",
  "file_path": "C:\\Temp\\mcp_demo\\pump.sldasm"
}
```

---

### `get_appearance`

Read the colour and transparency of the active part, one of its bodies, or one component of the active assembly.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component` | `str?` | — | `None` | In an assembly: the component as list_components names it, e.g. 'valve-1'. One inside a sub-assembly is 'pump-1/spring-1' |
| `body` | `str?` | — | `None` | In a part: one solid body, as list_bodies names it; leave it out for the whole part |

**Sample call:**

```json
{}
```

---

### `set_appearance`

Colour the active part, one of its bodies, or one component of the active assembly, and set its transparency, for pictures and renders.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component` | `str?` | — | `None` | In an assembly: the component as list_components names it, e.g. 'valve-1'. One inside a sub-assembly is 'pump-1/spring-1' |
| `body` | `str?` | — | `None` | In a part: one solid body, as list_bodies names it; leave it out for the whole part |
| `color` | `str or List[int]?` | — | `None` | The colour, as hex '#1E6FD9' or [r, g, b] whole numbers 0-255. Leave it out to keep the colour (or the preset's) |
| `transparency` | `float?` | — | `None` | 0 solid to 1 fully clear; e.g. 0.75 for a clear housing |
| `preset` | `str?` | — | `None` | A ready look (colour, transparency, shine): clear, steel, aluminum, brass, black, white, red, orange, yellow, green or blue. color and transparency override it |

**Sample call:**

```json
{
  "component": "valve-1",
  "color": "#1E5AC8"
}
```

---

### `set_component_transform`

Place a component of the active assembly: put its origin at a point, turn it, and fix or float it.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component` | `str` | ✅ | `` | Component instance name, as reported by list_components |
| `origin_mm` | `List[float]?` | — | `None` | Where the component's own origin goes, [x, y, z] mm in assembly coordinates; leave it out to keep it where it is |
| `rotation_deg` | `List[float]?` | — | `None` | Turns [rx, ry, rz] in degrees about the assembly's X, then Y, then Z axis (right-hand rule), from unturned: [0, 90, 0] points the component's X axis along -Z. Leave it and matrix out to keep its turn |
| `matrix` | `List[List[float]]?` | — | `None` | The component's X, Y and Z axes in assembly coordinates, three rows of three numbers, orthonormal; instead of rotation_deg |
| `fixed` | `bool?` | — | `None` | true leaves it fixed, false floating; leave it out to keep its state (a fixed component is floated for the move and fixed again) |
| `turn_deg` | `float` | — | `0.0` | Then turn it this many degrees (right-hand rule about turn_axis) from where it is, about an axis through turn_pivot_mm: a lid opened 30 degrees about its hinge. Applied after origin_mm and rotation_deg or matrix |
| `turn_axis` | `str | List[float]?` | — | `None` | The direction of the turn's axis in assembly coordinates: 'x', 'y', 'z', '-x', '-y', '-z' or [x, y, z]; needed with turn_deg |
| `turn_pivot_mm` | `List[float]?` | — | `None` | A point on the turn's axis, [x, y, z] mm in assembly coordinates (a point on the hinge pin's axis); the origin when omitted |

**Sample call:**

```json
{
  "component": "example"
}
```

---

### `list_components`

List the top-level components of the active assembly by instance name, e.g. "bracket-1".

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `limit` | `int` | ✅ | `` |  |
| `offset` | `int` | ✅ | `` |  |

**Sample call:**

```json
{
  "limit": 10.0,
  "offset": 10.0
}
```

---

### `delete_feature`

Delete a feature or sketch from the active model, along with the features that depend on it.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | Feature or sketch name, e.g. 'Boss-Extrude1' or 'Sketch1' |
| `delete_absorbed` | `bool` | — | `False` | Delete the feature's own sketch too (a cut's profile); off leaves it in the tree and the reply names it |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `suppress_feature`

Suppress or unsuppress a feature, mate or component of the active model; suppressed ones stay in the tree but are not built.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | Feature, mate or component name, e.g. 'Fillet1', 'Distance1' or 'pump-1' |
| `suppress` | `bool` | — | `True` | True to suppress, False to unsuppress |
| `configurations` | `List[str] \| str?` | — | `None` | Configurations to change: "this", "all" or names, e.g. ["Pressed"]. Omit for the active one |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `rename_feature`

Rename a feature in the active model's feature tree.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `old_name` | `str` | ✅ | `` | Current feature name, e.g. 'Fillet1' |
| `new_name` | `str` | ✅ | `` | New feature name, e.g. 'MountingEdgeFillet' |

**Sample call:**

```json
{
  "old_name": "MCP_Demo_Part",
  "new_name": "MCP_Demo_Part"
}
```

---

### `select_feature`

Select a feature, sketch, plane or component by name in the active document.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `feature_name` | `str` | ✅ | `` | Feature, sketch, plane or component name, e.g. 'Boss-Extrude1', 'Sketch1', 'Front Plane' (an '@Part1' suffix is ok) |
| `append` | `bool` | — | `False` | Add to the current selection instead of replacing it |

**Sample call:**

```json
{
  "feature_name": "MCP_Demo_Part"
}
```

---

### `select_face_edges`

Select every edge of one face of the active part, ready for `add_fillet` or `add_chamfer` with no edge names.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `point` | `List[float]?` | — | `None` | A point on the face, [x, y, z] in mm |
| `side` | `str?` | — | `None` | Outward direction of the face: +X/-X/+Y/-Y/+Z/-Z or right/left/top/bottom/front/back (top=+Y, front=+Z, right=+X, as in SolidWorks' default views); picks the furthest flat face that way |
| `plane` | `str?` | — | `None` | Reference plane name, e.g. 'Front Plane'; picks the body face(s) lying on it |
| `edge_type` | `str` | — | `all` | 'all', 'linear' or 'circular' (e.g. hole rims) |
| `append` | `bool` | — | `False` | Add to the current selection instead of replacing it |

**Sample call:**

```json
{}
```

---

### `select_edges`

Select the edges of the active part that match rules, ready for `add_fillet` or `add_chamfer` with no edge names.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `feature` | `str?` | — | `None` | Take the edges of the faces this feature made, e.g. 'Cut-Extrude2' (the cut's walls and rims). Give at most one of feature, face_point, side, plane, between_faces and edge_ids; none takes every edge of the part |
| `face_point` | `List[float]?` | — | `None` | Take the edges of the face at this point, [x, y, z] mm |
| `side` | `str?` | — | `None` | Take the edges of the furthest flat face facing this way: top, bottom, front, back, right, left or +X..-Z |
| `plane` | `str?` | — | `None` | Take the edges of the face(s) lying on this plane, e.g. 'Top Plane' |
| `between_faces` | `List[List[float]]?` | — | `None` | Take the edges two faces share: a point on each, [[x, y, z], [x, y, z]] mm, e.g. where a wall meets a floor |
| `edge_ids` | `List[str]?` | — | `None` | Take the edges with these ids, as an earlier call with with_ids gave them. They last across rebuilds while the feature that made the edge stays |
| `body` | `str?` | — | `None` | Keep only this solid body's edges, by its name now (list_bodies: a feature renames the bodies it changes). With feature: that feature's edges on this body |
| `edge_type` | `str` | — | `all` | Keep 'all' (the default), 'linear' or 'circular' edges |
| `parallel_to` | `str | List[float]?` | — | `None` | Keep only straight edges along this direction: 'x', 'y', 'z' or [x, y, z] |
| `parallel_tolerance_deg` | `float` | — | `1.0` | How many degrees off parallel_to an edge may be (default 1) |
| `inside_box` | `List[List[float]]?` | — | `None` | Keep only edges wholly inside this box: [[xmin, ymin, zmin], [xmax, ymax, zmax]] in model mm |
| `min_length` | `float?` | — | `None` | Keep only edges at least this long, mm |
| `max_length` | `float?` | — | `None` | Keep only edges at most this long, mm |
| `convexity` | `Literal['convex', 'concave', 'tangent']?` | — | `None` | Keep only 'convex' edges (outer edges, hole rims), 'concave' ones (inside corners, a pocket's floor edges) or 'tangent' ones (where a fillet meets a face). Read after every other filter, about ten calls an edge; one whose faces don't read is left out |
| `with_ids` | `bool` | — | `False` | Also return edge_ids, one per selected edge (up to 100): ids that name the same edges after rebuilds, for edge_ids here or in add_fillet and add_chamfer |
| `any_of` | `List[Dict[str, Any]]?` | — | `None` | Several rules in one call: select the edges any of them matches. Each rule takes the keys above (a source and filters) and is laid over the ones given outside any_of, e.g. {'feature': 'Boss-Extrude1', 'any_of': [{'inside_box': [[0,0,0],[5,5,5]]}, {'inside_box': [[20,0,0],[25,5,5]]}]}. Each source's edges are read once, so this is much faster than one call per rule |
| `append` | `bool` | — | `False` | Add to the current selection instead of replacing it |

**Sample call:**

```json
{}
```

---

### `set_visibility`

Show or hide planes, axes, points, origins and sketches in the active document.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `visible` | `bool` | ✅ | `` | true shows them, false hides them |
| `names` | `List[str]` | ✅ | `` | Planes, axes, points, coordinate systems or sketches by their tree names, e.g. ['Plane1', 'Sketch3'] |
| `types` | `List[DisplayType]` | ✅ | `` | Every entity of these types in the document, as View > Hide/Show does: planes, axes, temporary_axes, origins, coordinate_systems, points, sketches |

**Sample call:**

```json
{
  "visible": false,
  "names": "MCP_Demo_Part",
  "types": []
}
```

---

### `edit_feature`

Change an existing feature in place: an extrude's or cut's depth, end condition or direction, a revolve's angle, a fillet's radius, a fillet's or chamfer's edges, an offset plane's distance.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | The feature to change, e.g. 'Cut-Extrude2' |
| `depth` | `float?` | — | `None` | Extrude or cut: the new depth, mm |
| `end_condition` | `str?` | — | `None` | Extrude or cut: Blind, ThroughAll, ThroughAllBoth, MidPlane or UpToNext |
| `reverse_direction` | `bool?` | — | `None` | Extrude, cut or revolve: true to go the other way |
| `angle` | `float?` | — | `None` | Revolve: the new angle, degrees |
| `radius` | `float?` | — | `None` | Fillet: the new radius, mm |
| `edges` | `Literal['selection']?` | — | `None` | Fillet or chamfer: 'selection' replaces all its edges with the edges selected now (select_edges or select_face_edges first) |
| `edge_rules` | `Dict[str, Any]?` | — | `None` | Fillet or chamfer: replace all its edges with those this select_edges query matches (it selects nothing). It takes select_edges' keys except append, any_of included, e.g. {'side': 'top', 'edge_type': 'linear'}. Not with edges |
| `offset` | `float?` | — | `None` | Offset plane (create_reference_plane's offset): the new distance from its reference, mm. Moves the plane and what is built on it |
| `flip` | `bool?` | — | `None` | Offset plane: true puts it on the other side of its reference, false on the first side (as create_reference_plane's flip) |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `get_feature_definition`

Read a feature's parameters without changing it: what `edit_feature` would edit.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | The feature to read, e.g. 'Boss-Extrude1' |

**Sample call:**

```json
{
  "name": "MCP_Demo_Part"
}
```

---

### `set_rollback`

Move the rollback bar before or after a feature, so new features go in there, or back to the end.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `before` | `str?` | — | `None` | Put the bar just above this feature, e.g. 'Fillet1' |
| `after` | `str?` | — | `None` | Put the bar just below this feature; neither moves it to the end |

**Sample call:**

```json
{}
```

---

### `rebuild_model`

Rebuild the active model and report each feature that fails, with the reason and a fix.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `top_level_only` | `bool` | — | `False` | Rebuild only the top level of an assembly (default: full rebuild including sub-assemblies) |

**Sample call:**

```json
{}
```

---

### `undo`

Undo the last operations in the active model (Edit > Undo).

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `count` | `int` | — | `1` | Number of operations to undo |

**Sample call:**

```json
{}
```

---

### `create_reference_plane`

Add a reference plane offset from, at an angle to, or on a plane or face, or through any point.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `reference` | `str` | — | `` | Name of the reference plane, e.g. 'Front Plane' or 'Plane1'; leave it out when giving face_point |
| `face_point` | `List[float]?` | — | `None` | [x, y, z] in mm on a flat face of the part (sloped or not), to use that face as the reference instead of a named plane |
| `offset` | `float` | — | `0.0` | Offset distance in millimetres. Non-zero for a named plane; 0 with face_point puts the plane on the face |
| `angle` | `float` | — | `0.0` | Angle in degrees between the new plane and the reference, about axis |
| `axis` | `str?` | — | `None` | Name of the axis the plane rotates about, e.g. 'Axis1' from create_axis; required with angle |
| `flip` | `bool` | — | `False` | Reverse the offset side or the angle direction |
| `point` | `List[float]?` | — | `None` | [x, y, z] in mm the plane passes through, with normal, instead of reference or face_point |
| `normal` | `List[float]?` | — | `None` | With point: the plane's normal [x, y, z], any length; [0.866, 0, 0.5] is a vertical plane at 30 degrees to the Right Plane |

**Sample call:**

```json
{}
```

---

### `create_axis`

Add a reference axis along the model's x, y or z through the origin, or through any point.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `reference` | `str` | — | `` | Principal axis direction through the origin: 'x', 'y' or 'z' (case-insensitive; a leading +/- is stripped); leave it out with point |
| `point` | `List[float]?` | — | `None` | Instead of reference: [x, y, z] in mm the axis passes through, with direction or second_point |
| `direction` | `List[float]?` | — | `None` | With point: the axis direction [x, y, z], any length; [0, 1, 0] is vertical |
| `second_point` | `List[float]?` | — | `None` | With point, instead of direction: another point [x, y, z] in mm on the axis |

**Sample call:**

```json
{}
```

---

### `create_reference_point`

Add a reference point on an edge (at a distance or percentage along it) or at the centre of a face.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `mode` | `str` | ✅ | `` | 'along_curve' (a point on an edge) or 'face_center' (the centroid of a face) |
| `x` | `float` | ✅ | `` | X of a point on the target edge/face, in mm |
| `y` | `float` | ✅ | `` | Y of a point on the target edge/face, in mm |
| `z` | `float` | ✅ | `` | Z of a point on the target edge/face, in mm |
| `distance` | `float?` | — | `None` | along_curve only: offset from the edge start in mm (give exactly one of distance or percent) |
| `percent` | `float?` | — | `None` | along_curve only: position as 0-100 of the edge length |

**Sample call:**

```json
{
  "mode": "example",
  "x": 10.0,
  "y": 10.0,
  "z": 10.0
}
```

---

### `mirror_feature`

Mirror solid bodies or features of the active part about a plane.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `features` | `List[str]` | ✅ | `` | Body or feature names to mirror. At least one required. For a body mirror these are the names as they appear under Solid Bodies, which for a lofted wing is the loft's own name |
| `mirror_plane` | `str` | ✅ | `` | Plane name to mirror about, e.g. 'Right Plane' |
| `merge` | `bool` | — | `True` | Merge the mirrored result with the original body |
| `mirror_bodies` | `bool` | — | `True` | Mirror whole solid bodies rather than individual features. Defaults to True, which is what works for anything built from a loft or sweep - a feature mirror only resolves when the feature's own sketch sits on the mirror plane |

**Sample call:**

```json
{
  "features": [],
  "mirror_plane": "example"
}
```

---

### `pattern_circular`

Repeat features of the active part around an axis, e.g. a ring of bosses or ribs.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `features` | `List[str]` | ✅ | `` | Names of the features to pattern. At least one required. |
| `axis` | `str` | — | `` | Name of the axis to rotate about, e.g. 'Axis1' as created by create_axis; leave it out with axis_point |
| `axis_point` | `List[float]?` | — | `None` | Instead of axis: [x, y, z] in mm the axis passes through, with axis_direction; the axis is made first (as create_axis with point) |
| `axis_direction` | `List[float]?` | — | `None` | With axis_point: the axis direction [x, y, z], any length |
| `count` | `int` | ✅ | `` | Total number of instances including the original. Must be at least 2 - a pattern of one is just the original feature |
| `angle` | `float?` | — | `None` | Total angle in degrees the instances are spread over evenly; a full 360 when neither angle nor step_angle is given |
| `step_angle` | `float?` | — | `None` | Instead of angle: degrees between neighbouring instances, e.g. 60 for instances every 60 degrees |
| `reverse_direction` | `bool` | — | `False` | Pattern the other way round the axis |

**Sample call:**

```json
{
  "features": [],
  "count": 10.0
}
```

---

### `pattern_linear`

Repeat features or bodies of the active part in a row or a grid: slots, holes, ribs.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `features` | `List[str]` | ✅ | `` | Names of the features to repeat (e.g. 'Cut-Extrude3'), or with `bodies` the solid bodies `list_bodies` names. At least one |
| `direction` | `str` | ✅ | `` | 'Direction 1: ' + _DIRECTION |
| `count` | `int` | ✅ | `` | Instances along direction, the original included (2 or more) |
| `spacing` | `float` | ✅ | `` | Millimetres between neighbouring instances along direction |
| `direction2` | `str?` | — | `None` | A second direction, for a grid, given the same way; omit for one row |
| `count2` | `int?` | — | `None` | Instances along direction2, the first row included (2 or more) |
| `spacing2` | `float?` | — | `None` | Millimetres between neighbouring rows along direction2 |
| `reverse_direction` | `bool` | — | `False` | Repeat the other way along direction |
| `reverse_direction2` | `bool` | — | `False` | Repeat the other way along direction2 |
| `bodies` | `bool` | — | `False` | Repeat whole solid bodies instead of features |

**Sample call:**

```json
{
  "features": [],
  "direction": "example",
  "count": 10.0,
  "spacing": 10.0
}
```

---

### `measure_clearance`

Measure the smallest gap between two components of the active assembly, in mm.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `component_a` | `str` | ✅ | `` | One component's instance name, as list_components reports it |
| `component_b` | `str` | ✅ | `` | The other component's instance name, e.g. 'latch-1' |
| `coarse` | `bool` | — | `False` | Measure only the 12 nearest face pairs by box, for a fast answer in a sweep: clearance_mm is then at most the gap's true value and at_least_mm what it is at least; complete says when they agree |
| `timeout_s` | `float?` | — | `None` | Stop measuring face pairs after this many seconds and return the best found so far, with at_least_mm and complete: false |

**Sample call:**

```json
{
  "component_a": "example",
  "component_b": "example"
}
```

---

### `create_thread`

Cut a real, printable ISO metric thread (SolidWorks' Thread feature) from a circular edge.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `size` | `str` | ✅ | `` | ISO metric size with its pitch, e.g. 'M10x1.5' or 'M30x1' |
| `edge_point` | `List[float]` | ✅ | `` | [x, y, z] mm on the circular edge (rod end or hole mouth), not its centre |
| `length_mm` | `float` | ✅ | `` | How far the thread runs from the edge, mm |
| `internal` | `bool` | — | `False` | True for a thread in a hole (Metric Tap profile) |
| `diameter_offset_mm` | `float?` | — | `None` | Print clearance: the edge is this much off the diameter the size needs (e.g. -0.5 for M30 on a Ø29.5 shaft, +0.3 for an oversized bore); the thread is cut on the edge's own diameter. Within one pitch. |
| `start_offset_mm` | `float?` | — | `None` | Start the thread this far back out of the material, before the edge (through a chamfer or lead-in beside it); negative starts it further in. The length stays length_mm. |

**Sample call:**

```json
{
  "size": "example",
  "edge_point": [],
  "length_mm": 10.0
}
```

---

### `create_hole_wizard_hole`

Make an ISO metric hole with SolidWorks' Hole Wizard: clearance, counterbore, countersink or tapped.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `kind` | `Literal['clearance', 'counterbore', 'countersink', 'tapped']` | ✅ | `` | 'clearance', 'counterbore', 'countersink' or 'tapped' |
| `size` | `str` | ✅ | `` | ISO metric size without a pitch, e.g. 'M3' or 'M5' |
| `face_point` | `List[float]` | ✅ | `` | The hole's centre, [x, y, z] mm on a flat face |
| `side` | `str?` | — | `None` | Check that the face points this way: +X/-X/+Y/-Y/+Z/-Z or top/front/... |
| `depth_mm` | `float?` | — | `None` | Blind depth from the face, mm; leave out for through all |
| `fit` | `Literal['close', 'normal', 'loose']?` | — | `None` | Screw fit: 'close', 'normal' (default) or 'loose'; not for tapped |
| `thread` | `Literal['cosmetic', 'modeled']` | — | `cosmetic` | Tapped only: 'cosmetic' (a callout) or 'modeled' (a real, printable thread) |

**Sample call:**

```json
{
  "kind": null,
  "size": "example",
  "face_point": []
}
```

---
