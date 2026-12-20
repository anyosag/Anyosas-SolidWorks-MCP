# Workflows

Tool sequences for the common jobs, with the check to make after each
step. Values are examples; sizes are millimetres.

## A plate with a hole and rounded top edges

1. `create_part` with `name: "plate"`.
2. `create_sketch` with `plane: "Top"`.
3. `add_rectangle` from (-50, -30) to (50, 30).
4. `exit_sketch`.
5. `create_extrusion` with `depth: 10`. Check `measured_change`: the box
   should grow to 100 x 10 x 60 (a Top-plane sketch extrudes along y).
6. `create_sketch` with `plane: "Top"`, then `add_circle` at (0, 0) with
   `radius: 5`, then `exit_sketch`. The reply names the sketch, e.g.
   "Sketch2".
7. `create_cut_extrude` with `sketch_name: "Sketch2"`,
   `end_condition: "ThroughAll"`, `depth: 10`. Leave out
   `reverse_direction`: with all of the block on one side of the sketch
   plane, the cut goes that way (`direction_choice: "from_geometry"`); a
   sketch inside the part tries both sides and keeps the one that removes
   more. Here that is up into the block, the side the extrusion grew
   (`direction_flipped: false`). Check that the
   volume dropped by about π·5²·10 ≈ 785 mm³.
8. `select_face_edges` with `side: "top"` and `edge_type: "linear"`, then
   `add_fillet` with `radius: 2` and `edge_names: []`.
9. `verify_model` with `bounding_box_mm: [100, 10, 60]`,
   `solid_body_count: 1`, `feature_count: 3`, and a `volume_mm3` with a
   `relative_tolerance` wide enough for the fillets.
10. `set_material` (find the exact name with `list_available_materials`),
    then `save_part` with a `file_path` ending in `.sldprt`.

### The same plate in fewer calls

Steps 1-5 as one `execute_workflow` call:

```json
{"steps": [
  {"create_part": {"name": "plate"}},
  {"create_sketch": {"plane": "Top"}},
  {"add_rectangle": {"x1": -50, "y1": -30, "x2": 50, "y2": 30}},
  {"tool": "exit_sketch"},
  {"create_extrusion": {"depth": 10}}
]}
```

Check step 5's `measured_change`, then send steps 6-7 the same way.

## Sketching somewhere other than the three planes

`create_reference_plane` with `reference: "Top Plane"` and `offset: 10` makes
a plane 10 mm up; its name (e.g. "Plane1") goes into `create_sketch`.

- At an angle: `create_axis` first (its reply names the axis, e.g. "Axis1"),
  then `reference`, `angle` (degrees) and `axis`.
- On or off a face, sloped or not: `face_point`, a point on the face in mm,
  with `offset` (0 puts the plane on the face).
- Anywhere: `point` (mm) and `normal`, e.g. a vertical plane through a cell
  centre at 30 degrees: `point: [20, 0, 10]`, `normal: [0.5, 0, 0.866]`. A
  `warning` says when SolidWorks turned its normal the other way.
- An axis anywhere: `create_axis` with `point` and `direction` (or
  `second_point`), e.g. `point: [20, 0, 10]`, `direction: [0, 1, 0]` for a
  vertical axis through that centre; then `angle` and `axis` turn a plane
  about it. Both are built on a line in a 3D sketch of their own, so exit
  any open sketch first.

Every plane's reply has `axes`; `plane_axes` reads them for any plane
without opening a sketch. A plane made from a face or a point has sketch
axes you can't guess (x = +Z, y = (-0.5, 0.866, 0)): rather than working out
sketch coordinates, draw by model points.

## Drawing by model points on any plane

1. `create_sketch` on the plane.
2. Give `add_circle`, `add_line`, `add_rectangle`, `add_arc`,
   `add_centerline` or `add_outlines` `coordinates: "model"`, with the z
   values too (`center_z`, `z1`, `z2`; in `add_outlines` every point is
   `[x, y, z]`, arc centres too). Each point is projected onto the sketch
   plane; one more than 0.01 mm off it is refused, naming the point and its
   distance. The reply keeps sketch coordinates and adds `projection`.
3. A rectangle's sides still run along sketch x and y, and an arc's
   `direction` is as seen looking against the plane's normal.

## Many holes or a whole outline in one call (a honeycomb deck)

`add_outlines` draws any number of outlines in one call, so a deck of 25
hexagonal holes is one call, not 150 `add_line` calls.

1. Extrude the plate first (`create_sketch` on "Top", `add_rectangle`,
   `exit_sketch`, `create_extrusion`).
2. `create_sketch` on "Top" again. Its reply's `sketch.axes.summary` says
   sketch y is model -Z there: work out the hole centres in sketch x and y.
3. `add_outlines` with one `{"points": [[x, y], ...]}` per hexagon (six
   corners; it closes them). For a shape with curves, give `start` and
   `segments` instead, e.g. a slot: `{"start": [0, -5], "segments": [{"to":
   [20, -5]}, {"type": "arc", "center": [20, 0], "to": [20, 5]}, {"to": [0,
   5]}, {"type": "arc", "center": [0, 0], "to": [0, -5]}]}`.
4. `exit_sketch`, then `create_cut_extrude` with `end_condition: "ThroughAll"`.
   Check the volume fell by the holes' total area times the thickness.

A blind cut's reply gives `cut_extrude.floor_area_mm2`. A `warning` that it
removed far less than floor area times depth means most of the depth was
outside the part (a sketch on an offset plane, or the wrong side): don't
build on it; `undo`, then fix the plane or depth, or use `"UpToNext"` or
`"ThroughAll"`.

## Before a 3D print

1. `verify_model` with the size and volume you expect.
2. `check_wall_thickness` with your printer's thinnest wall as
   `min_wall_mm` (0.8 mm is two 0.4 mm nozzle lines). Its `thin_spots` say
   where each wall is too thin; check a doubtful one with `measure_entities`.
   A wall meant to be thin (a snap-fit flexure) goes in `exclude_boxes_mm`
   as a box around it: its points are reported under `excluded` and don't
   count against `ok`.
3. `check_printability` with the `build_direction` you'll print in (the
   way the part grows from the plate; "y" for a part standing on its base
   with Y up). It lists islands, bridges, suction cups and the area needing
   supports; try each orientation you might print in and keep the one with
   the fewest. A pocket that opens toward the plate is a suction cup on a
   resin printer: turn the part over or vent the pocket. To let it choose,
   give `orientations` (26) instead of `build_direction`: it checks the part
   in the direction needing the least support and gives `rotate_to_z`, the
   turn that makes that direction +Z in a slicer. `min_feature_mm` (0.4 on
   resin) also lists the regions thinner than that, from the mesh; check one
   with `check_wall_thickness`.
4. `export_stl`. For a smoother mesh than the user's STL options give, pass
   `deviation_mm` (0.01 is fine for most prints) and `angle_deg`; `units`
   and `binary` set the file's units and format. They apply to this file
   only, and the user's options are put back.

## A bent plate or other wall from an open outline

Draw the outline as an open chain of `add_line` (the plate's centreline or
one edge), `exit_sketch`, then `create_extrusion` with `thin_feature: true`,
`thin_thickness` and `thin_side` (`"one_side"`, `"other_side"` or `"mid_plane"`).
`both_directions: true` extrudes half the depth each side of the sketch
plane; the reply's `end_condition` says `MidPlane`.

## A revolved part (a knob or a shaft)

1. `create_sketch` on "Front".
2. Draw half the profile with `add_line` (closed), and the axis with
   `add_centerline` along it.
3. `exit_sketch`, then `create_revolve` with `angle: 360`. It uses the sketch
   you just closed and the centreline in it.

## A ring of holes

1. One sketch on the face's plane: `add_circle` for the first hole at its
   radius from the centre.
2. `sketch_circular_pattern` with that circle's `id`, `count: 6`, and
   `center_x`/`center_y` for the centre (the sketch origin by default). It
   is a real sketch pattern: its reply's `pattern.dimensions` names the
   radius, angle and count dimensions (e.g. "D4@Sketch3"), which
   `set_dimension` changes later; `add_dimensions: false` makes plain copies.
3. `exit_sketch`, then one `create_cut_extrude`.

Or cut one hole and repeat the feature: `create_axis`, then
`pattern_circular` with the cut, the axis and `count`. Give `angle` to
spread them evenly (360 by default), or `step_angle` for the degrees between
holes (3 holes 60 degrees apart: `count: 3`, `step_angle: 60`);
`reverse_direction` goes the other way round.

## The same cut on every face of a hexagonal cage

1. One plane on one face (`create_reference_plane` with `point` and
   `normal`), one sketch on it drawn by model points, one
   `create_cut_extrude`.
2. `pattern_circular` with the cut, `axis_point` (the cage's centre),
   `axis_direction` (its axis, e.g. `[0, 1, 0]`) and `count: 6`. The axis is
   made first and kept (`pattern.axis_created`), so the next pattern about it
   can name it as `axis`. A pattern that fails removes the axis it made.

## Circles or polygons that cross or touch

SolidWorks won't extrude a sketch whose closed contours cross (two touching
rings, a hexagon over a circle): the error says `sketch_contours_intersect`.
Give `create_extrusion` or `create_cut_extrude` `regions: "all"` to build
every region they enclose, which SolidWorks unions into one solid. A contour
wholly inside another is filled too: draw holes in a sketch of their own and
cut them. Without `regions`, such a failure is retried this way when no
contour lies inside another, and the reply's `warning` says so.

## A fully defined sketch (one a person can edit later)

1. Draw the profile, then tie it down with `add_sketch_constraint` and
   `add_sketch_dimension`. Besides the ids the add_* tools and `edit_sketch`
   give, both take "Origin" and a point of an entity: "Circle_1.center",
   "Line_2.start", "Line_2.end".
2. Place each feature from the origin or from a fixed line: a hole is a
   `dimension_type` "horizontal" and a "vertical" from "Circle_1.center" to
   "Origin" (or "linear" to a line), plus a "diameter". Two circles take a
   "linear" centre to centre; a circle and a line, centre to line.
   `relation_type` "coincident" between a circle and a line (or the origin)
   puts the circle's centre on it; "fix" pins what nothing else holds.
3. A relation that added nothing and moved nothing, or a dimension that
   reads back another value (it became driven: something already fixed that
   size), is an error, not a success; `undo` removes such a dimension.
4. `check_sketch_fully_defined` gives the `definition_state`: under, fully
   or over defined, with the over-defining relations counted. It can't say
   which entities are still free: `get_sketch` with `detail` "summary" lists
   the circles, dimensions and relations (each naming its segment by index,
   which `edit_sketch` numbers from 1), so the free one is the one nothing
   names. On a large sketch use the summary rather than the full read.

## A row or grid of slots or holes

Cut (or extrude) the first one, then `pattern_linear` with its name in
`features`, `direction`, `count` (the original included) and `spacing` (mm):
8 slots 12 mm apart along x is `direction: "x"`, `count: 8`, `spacing: 12`.
`"-x"` goes the other way; a reference axis or plane name, or "x,y,z" mm on a
straight edge, works as a direction too. `direction2` with `count2` and
`spacing2` makes a grid. Check `measured_change`: the volume should change by
about (instances - 1) times the first feature's. A pattern that changes
nothing fails, and the empty pattern is deleted; try `reverse_direction`.
`bodies: true` repeats solid bodies (names from `list_bodies`).

To repeat a pattern (rings of vents in a grid, or mirrored), name the
pattern: it carries its seeds, the first vent included. SolidWorks refuses
a pattern listed beside its own seeds, so a seed listed with it is left out
and named in `left_out` and the reply's `warning`. A chamfer listed with
its hole keeps both: only a pattern or mirror carries other features.

## Starting a feature at a depth, and drafted or mid-plane cuts

- `start_offset_mm` on `create_extrusion` or `create_cut_extrude` starts it
  that far from the sketch plane: positive along the sketch normal (the side
  `create_extrusion` grows into), negative against it. Under a block that grew
  up from the Top Plane, a Top Plane sketch with `start_offset_mm: 2` starts
  2 mm inside the block, with no `create_reference_plane`. Check the bounding
  box and volume in `measured_change`.
- `end_condition: "MidPlane"` on `create_cut_extrude` cuts `depth` mm in
  total, half each side of the sketch plane (a slot through the middle of a
  wall).
- A `draft_angle` tapers inward (narrower at the far end, a cut narrower as
  it goes deeper); `draft_outward: true` flares it. A lead-in, wider at its
  mouth, is a drafted cut sketched at the mouth with the default inward
  draft.

## A conical groove or seat

1. `create_sketch` on a plane through the axis (e.g. "Front" for an axis
   along y), draw the cross-section of the material to remove as a closed
   outline (`add_outlines`), and the axis with `add_centerline` (or make one
   with `create_axis`).
2. `exit_sketch`, then `create_cut_revolve` (`angle` 360 by default; give
   `axis_entity` for a reference axis). Check the volume dropped.

## Standard holes and printable threads

1. Make the plate, then call `create_hole_wizard_hole` with `kind`
   (`clearance`, `counterbore`, `countersink`, `tapped`), a bare `size`
   (`M3`) and `face_point`, the hole's centre on a flat face. Leave out
   `depth_mm` for a hole through all.
2. Read the sizes back from `data.hole`: they come from SolidWorks' ISO
   tables, not from the server. Check `measured_change`.
3. `data.position.dimensions` names the dimensions that place the hole;
   `set_dimension` on one moves it.
4. A tapped hole has a cosmetic thread. For a thread that prints, give
   `thread: "modeled"`: the hole is drilled at the basic minor diameter of
   the coarse pitch and threaded (`data.thread`).
5. Another pitch, or a thread on a rod: `create_thread` with `size`
   (`M30x1`), `edge_point` (a point on the circular edge, not its centre)
   and `length_mm`. Inside a hole (`internal: true`), drill the ISO basic
   minor diameter first (D - 1.0825 P: Ø8.376 for M10x1.5); on a rod, make
   it the nominal diameter. A modeled thread slows every later rebuild.
6. For print clearance, an undersized rod or oversized bore takes
   `diameter_offset_mm` (-0.5 for M30x1 on a Ø29.5 shaft). The thread runs
   from the edge into the material, and its groove reaches about one
   profile width past `length_mm` (0.875 P outside, 0.75 P inside): check
   `data.extent.range_mm` next to a shoulder or floor. `start_offset_mm`
   starts it before the edge, through a chamfer or lead-in beside it. A
   thread that starts at the edge (or 0.2 mm past a chamfer) has a partial
   first turn there, as at its far end, and a mating nut binds on it at
   every angle: start it at least a pitch outside the part (`start_offset_mm`
   1.0 for M5x0.8) and add that to `length_mm`. `data.extent` is where the
   thread's faces are, so it starts where the thread first cuts material,
   not at a start offset in the air: started 1.3 mm above a chamfer's foot,
   an M5 post's extent began at the chamfer, 0.73 mm below the start.
7. Mating threads touch where each one's last turn ends. Keep the other
   part's teeth a pitch clear of each thread's end (a thread relief below a
   shoulder, a longer chamfer on a rod's tip), then `check_interference`
   with the two `components`.
8. Threading several posts or holes: cut each with its own `create_thread`
   (they come out in the same phase). SolidWorks made no pattern of a Thread
   feature.

## Labels: raised or engraved text

`emboss_text` does it in one call: `text`, `depth` (mm), `plane` (or
`face_point` on a flat face, with `x`, `y` counted from that point), `height`
(mm) and `mode` (`"emboss"` or `"engrave"`). Check `measured_change`: an
emboss adds volume, an engrave removes it. The reply's `sketch.axes` says
which way sketch x and y point, to place the next label.

Step by step: `create_sketch`, `add_sketch_text` (`x`, `y`, `height`,
`font`, `angle`; a sketch of its own: a profile and text in one sketch won't
extrude), `exit_sketch`, then `create_extrusion` or `create_cut_extrude` with
that `sketch_name`.

## Changing an existing model

1. `open_model`, then `list_features` and `list_model_dimensions`. On a long
   tree, `list_features` with `include_standard: false` leaves out the
   folders, origin and default planes, and `last` gives only the newest
   features.
2. Change it where it stands; don't delete and re-create a feature, which
   takes its dependents (fillets, patterns) with it:
   - an extrude's or cut's depth, end condition or direction, a revolve's
     angle, a fillet's radius: `edit_feature` with `name` and the change;
   - a feature that stands on an offset plane, to move it: move the plane
     with `edit_feature` (`offset` in mm, `flip` for the other side) rather
     than cutting or adding material; its reply gives a point of the plane
     before and after;
   - any other dimension: `set_dimension` with the full name (e.g.
     "D1@Boss-Extrude1") and the new value in its `units` (mm, degrees, or
     a count);
   - a profile: `edit_sketch`, `delete_sketch_entities` with the ids it
     lists (ids change each time a sketch is opened, so use the latest
     reply's; `all: true` deletes the whole profile), the `add_*` tools for
     the new shape, then `exit_sketch` (draw before you exit: SolidWorks
     deletes a sketch exited empty);
   - a fillet or chamfer whose edges an edit removed (it fails to rebuild):
     `select_edges` for the new edges, then `edit_feature` with its `name`
     and `edges: "selection"` (or the rules as `edge_rules`). It keeps its
     name, radius and place in the tree; its reply says how many edges
     SolidWorks took;
   - a new feature mid-tree: `set_rollback` with `after` the feature it
     builds on, add it, then `set_rollback` with no input.
3. `rebuild_model`: an error names each failing feature and how to fix it.
4. `verify_model` with the new expected size.

### Parametric parts with equations (one parameter in several places)

1. Variables first: `set_equations` with `equations` such as
   `['"W" = 40mm', '"well_d" = 1.2mm']`. Write the unit: a bare number is in
   the reply's `document_units`.
2. Link dimensions to them in the same call or the next:
   `'"D1@Sketch3" = "well_d"'`, `'"D1@Boss-Extrude1" = 2 * "W"'` (full names
   from `list_model_dimensions` or a sketch pattern's `pattern.dimensions`;
   names in double quotes). Solve order is automatic, so the order of the
   list doesn't matter. A refused equation changes nothing (`invalid_input`
   names it).
3. To change the design, `set_equations` with the variable's new value
   (`'"W" = 50mm'`): it replaces the old one in place. Check
   `measured_change` (volume, box, bodies) and `failing_features`.
4. `list_equations` shows them all; `broken: true` marks one that names a
   deleted dimension. `delete_equation` with the name it sets or its
   `index` removes it (a freed dimension keeps its value).

A dimension an equation drives shows `driven_by` in `list_model_dimensions`,
and `set_dimension` refuses it: change the equation instead.

To turn a feature off without deleting it, `suppress_feature`. After
`delete_feature`, call `list_features`: dependents may have gone too.
Deleting a cut or boss leaves its own sketch (the reply's
`absorbed_sketches_left` names it); `delete_absorbed: true` removes it too.

To hide planes, axes or sketches (before a screenshot, say), use
`set_visibility` with `types`; its reply gives each type's `before`, so a
second call can put them back.

## Reading a model without changing it

To look inside someone's file, `open_model` with `read_only: true`:
SolidWorks then saves nothing over it (the reply says whether it really is
read-only; a file already open for editing isn't). Then:

- `get_feature_definition` with a feature's `name`: an extrude's depth and
  end condition, a fillet's radius, a pattern's count, a sketch's text
  (string, font, height). It never opens the feature for editing.
- `get_sketch` with a sketch's `name`: its plane and segments in sketch mm,
  text included, without entering the sketch (`edit_sketch` does, and can
  mark the part changed).
- `measure_entities` on two faces: for parallel planes, `distance_m` is the
  gap between them (`normal_distance_m`), not the distance between centres.

### What is near a point (a hole, a latch's faces)

`query_geometry` with `point_mm` and `radius_mm` lists the faces and edges
within the radius, nearest first, without selecting anything: a hole's
cylinder with its axis, `center_mm` and radius, a wall's normal, an edge's
ends and length. Put the point in the hole or on the face you mean, with a
radius a little over the size you expect.

- The first call on a changed part starts from SolidWorks' picks around the
  point: fast, but it says `complete: false`, and a face the picks don't
  reach can be missing. `read_all: true` lists every one; it reads the
  part's face boxes once, and later calls on the unchanged part are fast
  and complete.
- An edge's `id` goes to `select_edges`, `add_fillet` or `add_chamfer` as
  `edge_ids`.

`list_references` with a `file_path` lists what a part, assembly or drawing
uses, and whether each file is there, without opening it. To move or rename
a file and keep the assemblies and drawings that use it working,
`move_document` (a `dry_run` first lists what it would change; the files
involved must be closed).

## An assembly

1. Save each part first (`save_part`): `insert_component` takes a file path.
2. `create_assembly`, then `insert_component` for each part, with the
   position of its origin in mm (`fixed: false` to float the first one).
   To put a part at an exact place and angle without mates (a stand-in at a
   height, a copy stacked above), `set_component_transform` with
   `origin_mm`, and `rotation_deg` or `matrix`; it reads the placement back.
3. `list_components` for the instance names (e.g. "plate-1").
4. `add_mate` between components. Each side is a reference plane or axis
   name (`entity_a`: "Front Plane", "Axis1") or a face (`face_a`: a point on
   it, in mm, in that part's own coordinates, as you modelled it). A pin in a
   hole: `concentric`, a point on the pin's round face and one on the hole's
   wall.
   The first part inserted is fixed. To let mates move it, or to hold a part
   still, use `set_component_state` (`fixed`); to let a sub-assembly's own
   mates move in the main assembly (a crank that turns), `flexible: true`.
5. `check_interference` (or `check_interference: true` on the last
   `add_mate`, which adds the overlaps to its reply), then `verify_model` with `component_count`,
   `mate_count` and `no_interference: true`. `check_interference` lists the
   `top_pairs` that overlap most (components, count and volume); fix the
   largest first. It intersects the components' bodies in the background,
   so it can run many times in a row (a sweep of thread phases). A
   lightweight component makes it use SolidWorks' Interference Detection,
   which can show for a moment: `method` is then `"interference_detection"`
   and `note` says why. For a gap that must stay open
   (a latch's 0.25 mm play), `measure_clearance` with the two components
   gives the smallest gap and where it is, measured between the whole
   components in one call; `faces: true` also names the two nearest faces
   (a slower search, face pair by face pair). `export_image` with `section`
   (a plane and an offset) shows it cut open. In that face search,
   `coarse: true` (or a `timeout_s`) answers sooner with two bounds, the gap
   being at most `clearance_mm` and at least the reply's lower bound;
   `complete` says when they are the same.
6. `save_assembly`, or `pack_and_go_assembly` for a self-contained folder.

## Variants in one file: configurations (a pump at rest and pressed)

1. `list_configurations` gives the names and the `active` one.
   `manage_configurations` names the first one (`action: "rename"`,
   `new_name: "Rest"`), then adds the other (`action: "add"`, "Pressed"): a
   copy of the active configuration, made active. `activate` switches;
   `delete` removes one that isn't active.
2. A value in some configurations: `set_dimension` with `configurations`,
   `"this"`, `"all"` or names (`["Pressed"]`); `by_configuration` in the
   reply reads each back. A distance or angle mate's value is a dimension:
   `add_mate` replies with the mate's `name` and its `dimension`
   ("D1@Distance1"). `get_dimension` with `configurations: "all"` reads it
   in every configuration.
3. A feature, mate or component on in one configuration and off in
   another: `suppress_feature` with `configurations`. A component is changed
   in each configuration in turn, and the one that was active comes back.
4. With several configurations, always give `configurations`: without it
   `set_dimension` leaves the choice to SolidWorks.

## Pictures: a Z-up part, any side, a cover off

- A part modelled with +Z up stands on end in the standard views:
  `export_image` with `up_axis: "z"` turns them so +Z is up (front looks
  from -Y, top from +Z). No throwaway assembly is needed.
- Any other side: `view_direction`, the direction from the model toward
  you ([1, -1, 1] is a Z-up isometric), and `up`, the direction shown
  upward. Leave out `view_orientation` then. `view_axes` in the reply says
  which model directions came out right, up and toward you. `zoom_box_mm`
  still zooms to a box of the model in that view.
- An assembly without a part in the way (a cover off): `hide_components`
  hides components for that picture only and shows them again, also when it
  fails. To keep them hidden, `set_component_visibility` with `visible:
  false`; `visible: true` shows them again. Don't move a part aside instead:
  hiding keeps its place and mates.

## A hinge, latch or lid that turns: where it stops, how close it passes

1. Find the hinge axis: its direction (`axis`: "z", or [x, y, z]) and a
   point on it (`pivot_mm`, the pin's centre), in the assembly's coordinates
   for components or the part's for bodies of one part.
2. `rotation_clearance` with the part that turns as `moving`, the one it
   must clear as `other`, and `range_deg` from where it is now (0): [0, 180]
   for a lid that only opens. It steps out both ways, narrows each contact
   to `tolerance_deg`, and reports the first-contact angle each way (the
   open stop), the smallest gap and `closest_pass`, a near miss on the way
   (a latch clearing a wall). Faces resting together at the start don't
   count as contact; an overlap does.
3. A thin wall can be passed between two steps: the reply says how far a
   point moves per step. Lower `step_deg` for thin parts.
4. In an assembly the component is moved while it runs and put back after.
   Mates that fix its angle stop it: suppress them (keep the concentric one)
   and run again. In a multibody part nothing moves (temporary copies).
5. To leave a component opened at an angle, `set_component_transform` with
   `turn_deg`, `turn_axis` and `turn_pivot_mm`; it turns from where the
   component is.

## A plunger's stroke, a button's press, a screw-in depth

1. `linear_travel` with the part that moves as `moving` and the direction
   it moves in as `axis` ("z", or [x, y, z]). `axis_frame: "moving"` reads
   the direction in the component's own axes (a plunger modelled along its
   part's Z). `range_mm` [0, 30] looks one way only.
2. It steps out from where it is, crosses free space in one jump when the
   gap is known, and narrows each contact to `tolerance_mm`. Each way gives
   the first contact, what it hit and the face, and the free travel up to
   the end of the range; the stroke is the free travel between two stops.
3. A part it already overlaps where it is (a press fit, a seal modelled
   compressed) is left out and listed in `left_out`. Name the parts to
   check in `others` to keep everything else out.
4. A wall thinner than `step_mm` can be passed between two steps: lower it
   for thin parts. In an assembly the component is moved while it runs and
   put back after; mates aren't solved between steps.

## A chamber's volume, and a dose (rest minus pressed)

1. `enclosed_volume` with the `components` that close the chamber (a cap's
   bore, a valve, a piston) gives each closed cavity's volume in mm³ and ml,
   its box and its centre. It works on copies; nothing is added.
2. No closed cavity means the chamber leaks: a gap between two of the parts,
   or an opening. `measure_clearance` between neighbours finds a gap.
   `box_mm` limits the search to a box; space the box cuts through counts
   as open.
3. A dose: measure at rest, move the piston to where it is pressed with
   `set_component_transform`, measure again, and take the difference. Then
   put the piston back.

## Fill lines and volumes by a plane

`volume_by_plane` with a `plane` (or `point_mm` and `normal`) gives the
volume, and the mass when a density is known, above and below it, per body,
without cutting the part. Above is the side the normal points to. With
`enclosed: true` it also gives what the part holds filled to that line, in
ml (a cup's pocket below a fill line). For fill marks at several heights,
call it once per plane (`create_reference_plane` with an offset makes them).

## A cross-section: bores, seals and flow areas

`cross_section` with a `plane` (or `point_mm` and `normal`) cuts temporary
copies of the part's bodies, or an assembly's components in its coordinates,
and reports the section from SolidWorks' geometry: each outline (loop) with
its area, perimeter and box, which loops are holes (`hole`, and `inside`: the
loop around it, across bodies too), and the net area. Give `axis` (and
`axis_point_mm`) for each loop's least and greatest distance from it: a tube
cut square gives two circles, its outer radius and its bore; a piston in a
bore shows the gap as the bore's least radius less the piston's greatest.
Don't slice an STL for this: lines and arcs come out exact, and the reply
compares the loops with SolidWorks' own face areas. An oblique cut through
a cylinder gives ellipses, read from points (`exact: false`); `include`
limits it to some bodies or components.

## A part's mass without a library material (a resin)

`set_density` with `density_g_cm3` (1.15 for a typical resin) gives the part
its own density, saved with it; mass properties and `verify_model` then use
it. A part with a material is refused unless `remove_material` takes it off.
If the reply says SolidWorks doesn't use it, `get_mass_properties` with
`density_g_cm3` gives the mass at that density from the volume.

## One part's shape cut into another (a lid over raised labels)

Work in one multibody part, not an assembly:

1. Open the part to cut (the lid) and `insert_part` the mating part (the
   holder), with `translate_mm` (and `rotate_deg`) to where it sits.
2. `list_bodies` for the body names: the lid, and the holder's bodies.
3. `make_mating_negative` with the lid as `target`, the raised features as
   `tools` and the fit's `clearance_mm` (0.15 for a print). It reports the
   volume removed and the residual overlap (what of the tools still lies in
   the lid), which should be about 0. It can take a few seconds per tool.
4. `body_clearance` between a tool and the lid confirms the gap; then
   `delete_keep_body` removes the holder's bodies.

`combine_bodies` adds, subtracts (no clearance) or intersects bodies;
`move_copy_body` places them; `split_body` cuts a body along a plane or sketch.

## A drawing

The whole drawing in one call: `generate_drawing_package` with the saved
model's `model_path`. It makes an A3 drawing with views, dimensions, title
block and notes, checks nothing overlaps, and saves it with a PDF.

Step by step instead:

1. `create_drawing`, then `create_drawing_view` for each view.
2. `insert_model_dimensions`, then `arrange_dimensions` (it reports any
   overlap it couldn't clear; `set_sheet_scale` gives more room).
3. `auto_center_marks`, `add_note`, and for an assembly `insert_bom_table`.
4. `save_file` with a `.slddrw` path, and `export_pdf`.

## Exporting

`export_step`, `export_stl` and the other `export_*` tools write the active
document; the file extension decides the format, so name it to match.
Each reads the file back and fails with `export_invalid` when it is missing,
empty or not that format. An export with something selected writes only the
selection, so they clear the selection first (and every feature tool clears
what it selected when it ends). `export_image` saves a picture in a chosen
view: useful to show the user the result.
