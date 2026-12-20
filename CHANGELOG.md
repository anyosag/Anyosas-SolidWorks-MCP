# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> Version history splits in two: the entries below `1.1.0` (`3.1.0` down to
> `1.0.0`) are the original TypeScript/winax implementation. The project is
> now a Python + pywin32 MCP server and restarted its own versioning; the
> `1.x` entries from `1.1.0` up are the current line. The release of
> 2026-11-09 was published as `2.0.0` and renumbered `1.6.0` on 2026-12-19,
> so the current line stays in `1.x`; the next release is `1.7.0`.

## [Unreleased]

> **Parallel agents on one server are not safe (live test, 2026-12-19).** Three
> subagents of one session built three scratch parts at once through its MCP
> server, each passing `document` on every call: sketches landed in other parts,
> `add_rectangle` failed with `no_active_sketch` right after `create_sketch`, one
> part's revolve used another's profile, and `create_cut_revolve` without
> `sketch_name` took another part's sketch; nothing reported
> `active_document_changed`. One after another the same parts were exact. The
> server keeps one open sketch (`currentSketch`), one sketch-entity registry and
> one last closed sketch (`_last_sketch_name`) for every caller, so one agent
> drives SolidWorks at a time (the GlauCO design notes, section 6, say how).

### Added

- **Each MCP server can drive its own SolidWorks.** Every server used to
  bind `SldWorks.Application`, one entry of the running object table, so all
  agents shared one SolidWorks and took turns (`active_document_changed`).
  `SOLIDWORKS_MCP_SOLIDWORKS_PID` in the server's environment picks the
  instance: through its own entry (`SolidWorks_PID_<pid>`), or through the
  shared entry after asking it `GetProcessID`, since not every SolidWorks
  has an entry of its own (COM pitfall #68; one that has neither is named in
  the error as out of reach). A process id binds
  that SolidWorks only, and `auto` binds a running SolidWorks no other live
  server is bound to, the one started last when several are free: the one
  just started for the agent, not the one the user has had open all along.
  Each server now writes the SolidWorks it binds to in its session file as
  it connects, and `auto` picks under a lock file, so two servers starting
  together take two. Unset, nothing changes. A bound
  server never starts SolidWorks and never reconnects to another one: when
  its SolidWorks exits, calls return `solidworks_unavailable` naming it.
  With `--hot-reload` the relay names itself to each server it starts
  (`SOLIDWORKS_MCP_RELAY_PID`), so a reloaded `auto` server keeps its
  predecessor's SolidWorks. Why a server isn't connected (that process isn't
  running, none is free) now reaches the reply of the call that failed for
  it, not only the log. A bound server's `run_api_snippet` attaches to its
  SolidWorks by process id. The minimize keeper, dialog watchdog and busy
  check already followed the bound SolidWorks' frame window
  (`adapters/solidworks/instances.py`). Live (2026-12-19, two SolidWorks
  started directly): steps 1 to 9 of
  `docs/agents/live-test-plan-two-solidworks.md` passed. Two builds at once
  took no longer than each alone, and an `auto` server whose SolidWorks
  exited named it in every reply and bound no other. That includes replies
  that never reach SolidWorks (`get_model_info` with no document used to
  say "No active model").
- **The server says which code it runs.** Its version is the release plus
  the commit of its checkout, e.g. `1.7.0+737.gf648dc2` (`.dirty` when files
  under `src/solidworks_mcp` differ from the commit); every merge changes it.
  It shows in the MCP handshake (`serverInfo.version`), in one startup log
  line, and in the new core tool `server_info`, which needs no SolidWorks and
  adds `checkout_head` when the checkout has moved on since the server
  started. After a hot reload the relay's log and the `reload_mcp_server`
  reply name the new version. The release version is read from
  `pyproject.toml` alone; `src/utils/bump_version.py X.Y.Z` sets it and
  `server.json` for a release.
- **From the GlauCO pump session (2026-12-19).** Each new tool is
  experimental until its probe (`tests/scripts/probe_glauco_*.py`) passes
  live; the live results are given with each.
  - **`import_model`** (files) brings a STEP, IGES, Parasolid or STL file in
    as a new part saved as .SLDPRT, as bodies of the active part, or as a
    component of the active assembly, through `ISldWorks.LoadFile4` with 3D
    Interconnect off and a STEP assembly mapped to one multibody part; the
    user's import options are put back after each call. The file is checked
    first (readable, its format, an STL's mesh; a solid mesh over
    `max_triangles` is refused), and an existing .SLDPRT is never replaced
    without `overwrite`. STL has no units: `stl_units` (default mm) and
    `stl_kind` (solid, surface or graphics). Live: 41/41.
  - **`set_appearance` and `get_appearance`** (engineering): colour and
    transparency of a part, one of its bodies, or one assembly component
    (whose part file keeps its own), from a hex value, [r, g, b] or a preset
    (clear, steel, aluminum, brass, black, white, red, orange, yellow, green,
    blue), read back after every write. **`replace_component`** (assembly)
    puts another part or sub-assembly file in a top-level component's place,
    keeps its position, and names the mates that failed to reattach or were
    removed. Live: 29/29.
  - **`cross_section`** (analysis) cuts the active part, or an assembly's
    components, by a plane on temporary bodies and gives each outline's
    area, perimeter, box and holes, and with an `axis` each outline's least
    and greatest radius from it. Lines and arcs are exact; other curves (the
    ellipses of an oblique cut) come from points and say `exact: false`. The
    loops are checked against SolidWorks' face areas (`check_mm2`). Live:
    28/28 (tube and arcs after the fix below).
  - **`linear_travel`** (assembly) slides a body or component along a
    direction and reports, each way, the first contact, what it hit and the
    face, and the free travel; it crosses free space in one jump using the
    measured gap and puts the component back. **`enclosed_volume`**
    (assembly) measures the cavities components (or a part's bodies) close
    between them, each with its volume, box and centre, and calls none closed
    a leak. Live: 23/23.
  - **`create_helix`** (features) draws a helix or flat spiral from two of
    pitch, height and turns, with start angle, clockwise, reverse and taper,
    and reads the curve's start, end and hand back. **`create_spring`** sweeps
    a round wire along a helix: plain, closed (variable pitch) or closed and
    ground ends, right or left hand, with its free length, wire volume and
    the hand built. **`calculate_spring`** gives rate, solid height, free
    length, force and Wahl-corrected stress without SolidWorks.
    `create_sweep` takes a helix or other curve as its path, and
    `circular_profile_diameter_mm` sweeps a circle with no profile sketch.
    Live: 37/37.
  - **Configurations.** `manage_configurations` (files) adds (a copy of the
    active one, made active), activates, renames and deletes configurations,
    and `list_configurations` says which is `active`. `set_dimension`,
    `get_dimension` and `suppress_feature` take `configurations` ("this",
    "all" or names) and reply `by_configuration`, so a dimension, a distance
    or angle mate's value, or a feature's, mate's or component's suppression
    can differ by configuration. `add_mate` returns the mate's `name`, and
    for distance and angle mates its `dimension`. Live: 27/27 (part 16,
    assembly 11).
  - **`open_model` checks references before it waits on a dead share.** Each
    network host in the saved reference paths (UNC or a mapped drive) is
    tried on port 445 within `SOLIDWORKS_MCP_SHARE_TIMEOUT_SECONDS` (default
    2; 0 turns it off). An open that would wait on one is refused at once
    (`host_unreachable`) unless `missing_references` is `"skip"` (an
    assembly in Large Design Review with the components that are there
    loaded, a drawing in detailing mode; "Search file locations" and "Load
    referenced documents" are off for the open and put back) or `"search"`.
    `list_references` lists `unreachable` paths without reading them. Live,
    with a reference repointed to a host that never answers:
    `list_references` named it in 2.3 s, the plain open was refused in
    0.01 s, and the skip open loaded the assembly without waiting.
  - **No commands into SolidWorks' low-memory box.** While SolidWorks shows
    "Your system is running critically low on committed memory", which Esc
    and `WM_CLOSE` don't close and which comes back with every command (28
    stacked on 2026-12-19, then SolidWorks crashed), calls are refused with
    `solidworks_low_memory`, quoting the box. Answer it in SolidWorks (No is
    its advice) and free memory.
- **`execute_workflow` takes `skip_repeated_saves`** (off by default). A step
  that saves a document in place is skipped, with status `skipped` and the
  step that saves for it, when a later step makes the same save and only
  modelling steps on that document run between them; the last save runs
  where it stands, so the file ends as it would without skipping. Saves of
  MMPLA_Base_v38 took 1.3 to 2.7 s each (2026-12-15). Nothing saves on its
  own anywhere in the server: those were the workflow's own save steps.
  Live (2026-12-15): of three saves around two cuts, the first two were
  skipped and the last one saved the file.
- **A signal for the user's Stage Manager while a tool drives SolidWorks.**
  Each outermost SolidWorks operation holds the named event
  `Local\StageManager.Automation.<SolidWorks process id>` (a manual-reset
  event, `CreateEventW`) and lets it go 2 s after the operation ends. While
  it exists, Stage Manager keeps SolidWorks in its strip unless the user
  brings it up (its card, its taskbar button, Alt+Tab), even with Explorer,
  Start or the desktop in front. Every MCP server on one SolidWorks opens
  the same name. No SolidWorks window is touched: Stage Manager releases a
  parked window whose styles or visibility change.
  `SOLIDWORKS_MCP_AUTOMATION_SIGNAL=0` turns it off. Agreed with Stage
  Manager's H71 (`adapters/solidworks/automation_signal.py`).
- **Hot reload.** `solidworks-mcp --hot-reload`, or
  `SOLIDWORKS_MCP_HOT_RELOAD=1` in the server's environment, runs a small
  relay that keeps the client connected while the server restarts: when the
  package's files change, or on the new `reload_mcp_server` tool, it starts
  a new server, replays the handshake and `enable_tool_groups`, stops the
  old one and tells the client the tool list changed. A new server that
  fails to start is dropped and the old one keeps going.
- **Stuck-call watchdog.** Under the relay, a tool call with no reply or
  progress for `SOLIDWORKS_MCP_HANG_SECONDS` (900; `0` turns it off) is
  answered with `operation_stuck`, as is every other call in flight, and
  the server is restarted. Four calls in the sampled sessions sat 30
  minutes until the client gave up.
- **`add_sketch_geometry`** draws many circles (`[x, y, r]`), lines,
  rectangles and centrelines from rows in one SolidWorks operation: one
  settle pause instead of one per entity, and about a third of the input to
  write. A row SolidWorks refuses rolls the call back. Experimental until
  its live test runs.
- **`server_time_s` in every reply**: the server's own time for the call,
  where `execution_time` covers only the COM operation. The server log gets
  one `Timing` line per call (pace, pre-checks, the COM work, post-checks);
  `SOLIDWORKS_MCP_TIMING=1` adds the breakdown to replies.
- **`export_image` returns the picture** in its reply (`inline`, on by
  default), as well as writing the file; `execute_workflow` returns the last
  one. Agents had been spending a turn reading each image back.
- **Replies carry what the next call would have read.** Document operations
  (`open_model`, `create_part`, `create_assembly`, `close_model`,
  `activate_document`, `save_as`, `save_body_as_part`) return
  `open_documents`, read in the same operation; `open_model` returns a
  `summary` of the feature tree; `add_mate` takes `check_interference`.
  The sampled sessions spent 153 turns on such follow-up reads.
- **`expect` on feature tools**: the checks `verify_model` takes, applied
  right after the feature. A miss is the new `expectation_failed` error,
  which stops a workflow at that step.
- **Calls without the `input_data` wrapper are accepted**, as are common
  alternative field names (`sketch_name` for `get_sketch`, `tool_names` for
  `describe_tool_inputs`); conflicting ones are refused. Each such slip had
  cost a retry turn.

- **`add_outlines`** draws whole outlines in the open sketch in one call:
  polygons from `points`, or chains of lines and arcs from `start` and
  `segments`, closed by default, any number per call (up to 2,000
  segments). A honeycomb deck of 25 hexagons was about 150 `add_line`
  calls; it is now one, with one settle pause instead of 150. Each segment
  starts exactly where the last ended, so the loop is connected, and a call
  SolidWorks refuses partway removes what it drew. Experimental until its
  live test runs.
- **`add_arc` takes `direction`** (`"ccw"`, the default, or `"cw"`), and its
  reply gives the `radius` and `sweep_deg`.
- **`create_sketch` reports the sketch's axes**: `sketch.axes` has sketch x,
  sketch y and the normal as model vectors, the origin in mm, and a summary
  ("sketch x = model +X, sketch y = model -Z" on Top). It is read from the
  sketch, so it holds for reference planes too.
- **`select_edges`** selects edges by rule, ready for `add_fillet` or
  `add_chamfer`: the edges of the faces a `feature` made (each once,
  though two faces share it), of one face, or of the whole part, filtered
  by `edge_type`, `parallel_to` an axis or direction, `inside_box` and a
  length range. The reply counts what each rule left, and when nothing
  matches the `not_found` error names the rule that removed them.
  Experimental until its live test runs.
- **`set_visibility`** shows or hides planes, axes, points, coordinate
  systems and sketches: by name, as the tree's Hide and Show do, or every
  one of a type, as View > Hide/Show does. The reply gives each type's
  previous state so it can be put back. Experimental until its live test
  runs.
- **`pattern_circular` takes `step_angle` and `reverse_direction`**:
  `step_angle` is the degrees between neighbouring instances (3 holes 60
  degrees apart is `count: 3`, `step_angle: 60`), `angle` stays the total
  spread, and `reverse_direction` patterns the other way round the axis.
  The reply gives `step_angle` and `total_angle`.
- **`execute_workflow` runs**, where it was a planned tool: a list of
  `{tool, arguments}` steps, in order through the same tools and error
  boundary, stopped at the first step that fails, with every step's result.
  With `rollback_on_error`, a failure deletes the features and sketches the
  earlier steps added to the document that was open at the start. A step
  that renames or deletes features, undoes, or moves the rollback bar can't
  be combined with a rollback. Experimental until its live test runs.
- **Editing an existing model in place**, instead of deleting and
  re-creating a feature, which took its dependents (two fillets on the dish
  rack) with it. Experimental until their live tests run:
  - `edit_feature` changes an extrude's or cut's `depth`, `end_condition`
    and `reverse_direction`, a revolve's `angle` and a fillet's `radius`
    through the feature's definition (`GetDefinition`, `ModifyDefinition`),
    and reads the values back after the rebuild.
  - `set_rollback` moves the rollback bar before or after a feature, so a
    new feature goes in mid-tree, and back to the end.
  - `edit_sketch` opens an existing sketch for editing with an id for each
    segment; `delete_sketch_entities` removes segments by id, and the `add_*`
    tools draw the new ones.
- **`check_wall_thickness`** measures the active part's thinnest walls
  before 3D printing: points sampled on every face, a ray cast inward from
  each (`RayIntersections`), the distance to where it leaves the solid. The
  reply gives the thinnest wall and where, and every spot under
  `min_wall_mm` (0.8 by default). Experimental until its live test runs.
- **`delete_feature` takes `delete_absorbed`** and reports
  `absorbed_sketches_left`: deleting a cut or boss leaves its own sketch, as
  SolidWorks does, and the reply now names it; `delete_absorbed: true`
  removes it too.
- **SolidWorks can stay minimized while tools run** (OpenSpec change
  `keep-solidworks-minimized`). If it is minimized when a tool starts, the
  server minimizes it again after any call that restored it and gives the
  keyboard focus back to the user's window. Screenshots (`export_image`) work
  while minimized and report `window_state`. Turn it off with
  `SOLIDWORKS_MCP_KEEP_MINIMIZED=0`. A background keeper undoes restores
  caused by any SolidWorks call, and while SolidWorks is minimized each call
  stops its window being activated, so it can't take the foreground even for
  an instant (`SOLIDWORKS_MCP_BLOCK_ACTIVATION=0` turns that off).
- **`set_solidworks_window`** minimizes or restores the SolidWorks window.
- **Dialog watchdog.** A modal SolidWorks dialog that stays open during a
  call is cancelled after `SOLIDWORKS_MCP_DIALOG_TIMEOUT_SECONDS` (default 5)
  and reported as `error_type: solidworks_dialog`, with its text, instead of
  hanging the server. It never answers Save or Don't Save.
- **The assembly save guard knows this session's own saved edits.** A
  user's part that this session has already saved, and that nobody has saved
  since (its file's modified time is unchanged), counts as this session's
  work: later assembly saves write it without asking again. A part saved
  elsewhere in the meantime asks, as before.
- **A blind cut that mostly missed the part says so.** `create_cut_extrude`
  measures the cut's floor (its planar faces facing along the sketch normal)
  and reports `cut_extrude.floor_area_mm2`. When it removed less than half
  of floor area times depth, the reply carries a `warning`: most of the
  depth was outside the part, as with the dish rack's cut from an offset
  plane that took 1.13 mm³ of 9.05 mm³.
- **`export_stl` takes mesh settings for one file**: `resolution` (coarse,
  fine or custom), `deviation_mm` and `angle_deg` (which make it custom),
  `units` and `binary`. SolidWorks keeps these as the user's STL options;
  they are set for the export, read back, and put back afterwards, and the
  reply's `export.mesh` says what was applied and whether the user's options
  were restored. Left out, the user's options are used as before. SolidWorks
  derives the resolution from the tolerances (custom is ignored until one is
  written, measured on 2026), so custom needs `deviation_mm` or `angle_deg`.
- **`export_image` takes `hide` and `zoom_box_mm`.** `hide` hides planes,
  sketches, axes, origins, points or coordinate systems for that picture
  only and shows them again afterwards, even when the picture fails.
  `zoom_box_mm` zooms to a box of the model (two corners, mm) instead of
  fitting the whole model. The reply gives `hidden` and `zoom_box_mm`.
- **Every document tool takes `document`**: the title, file name or path of
  an open document. The server makes it the active document before the tool
  runs, and refuses the call (`not_found`) when it isn't open; nothing is
  activated when it already is this session's active document. Two clients
  on one SolidWorks no longer need `activate_document` before each call.
  Tools that open, create or list documents, or work on files on disk, don't
  take it.
- **A warning when another MCP server works on the same document.** Each
  server records the document it works on in
  `%LOCALAPPDATA%\solidworks_mcp\sessions` (`SOLIDWORKS_MCP_SESSION_DIR`
  overrides). When this session starts on a document another live server on
  the same SolidWorks is using, that reply carries a `warning` naming the
  other server's process.
- **Long operations can't hang the next call or outlive their client.** On
  the dish rack, a client killed during `add_fillet`'s edge walk left
  SolidWorks at 100% CPU, and the next two calls each waited 1800 s. A COM
  call already made can't be abandoned (pywin32 has no `CoCancelCall`), so:
  - each call first asks SolidWorks' window, through Win32 only, whether it
    answers. A SolidWorks still busy is given
    `SOLIDWORKS_MCP_BUSY_WAIT_SECONDS` (default 30) to finish; then the call
    returns `error_type: solidworks_busy` at once, without running;
  - the server's own loops (picking fillet and chamfer edges, `select_edges`,
    `add_outlines`, `check_wall_thickness`) stop between COM calls once the
    call has run `SOLIDWORKS_MCP_OPERATION_TIMEOUT_SECONDS` (default 900;
    `0` means no limit), with `error_type: operation_stopped`. A stopped
    `add_outlines` removes what it drew;
  - a thread watches the stdio pipe, reading nothing; once the client has
    gone, those loops and `execute_workflow` stop at their next step
    (`SOLIDWORKS_MCP_WATCH_CLIENT=0` turns it off);
  - `execute_workflow` reports progress before each step, which keeps a
    client's timeout from expiring on a long workflow and lets it cancel
    between steps.
- **`add_sketch_constraint` takes `midpoint`, and its schema lists every
  relation.** `relation_type` was a bare string, and the MMPLA Lid build
  (2026-12-06) couldn't tell which names it took, nor tie a point to a
  line's middle. It is now one of `horizontal`, `vertical`, `parallel`,
  `perpendicular`, `tangent`, `coincident`, `concentric`, `midpoint`,
  `equal`, `symmetric`, `collinear` and `fix`, in any case; another name is
  `invalid_input` listing them. `midpoint` is `swConstraintType_ATMIDDLE`
  between a point and a line, and a circle given to it ties its centre.
  Checked live (`tests/scripts/probe_mmpla_fixes.py`, 2026-12-07): a
  circle's centre and a line's start both land at a fixed line's middle.
- **`export_image` says when a top or bottom view shows a flat part's
  side.** SolidWorks' standard views are Y-up, so `top` and `bottom` look
  along Y; the MMPLA Lid, modelled Z-up, came out as a side view from
  `bottom`. When `up_axis` is left out, the adapter reads the model's box
  for those two views (`GetPartBox`, or `GetBox` for an assembly), and a
  model whose Z size is at most half its smaller X or Y size gets a
  `warning` to give `up_axis: "z"` (or `"y"` to keep the view). The reply's
  `data.model_size_mm` has the size. Checked live the same way: a Z-up
  100 x 80 x 12 mm plate's `bottom` showed only its 12 mm edge and got the
  warning; with `up_axis: "z"`, or for the same plate modelled Y-up, no
  warning.

### Changed

- **`export_image` steps in `execute_workflow` summaries** are the
  message, the file check's verdict (`format_ok`, `size_px`) and the time,
  under half their old size, with the path once instead of three times;
  `detail: "full"` keeps the whole reply.
- **`list_features` with `max_assembly_depth: 0`** lists the assembly's own
  tree only (it listed every component's features, 259 rows in the GlauCO
  session); a negative depth is refused.
- **`close_model` with `close_leftovers`** also closes the parts the closed
  assembly held when they have windows of their own, unless they have
  unsaved changes or another open document uses them (`leftovers.in_use`),
  and names what it closed. It had reported "closed 0" with the parts still
  open.
- **`execute_workflow` checks every step before running any**, and returns
  all the problems at once with each tool's fields; a step may be written
  `{"add_circle": {...}}`, and `arguments` need no `input_data` wrapper. Its
  reply has a top-level `execution_time`, and the final "all steps done"
  progress notice is gone (it raced the reply).
- **`execute_workflow` draws runs of sketch-entity steps in one operation**:
  consecutive `add_line`, `add_circle`, `add_rectangle`, `add_arc` and
  `add_centerline` steps pay one settle pause, not one each (1,433 pauses in
  the sampled sessions). A reference may name an entity's point:
  `"$steps.c.circle.id.center"` is `"Circle_1.center"`.
- **Features in one workflow share geometry reads.** A feature's "after"
  volume and box are the next feature's "before" while only steps that
  can't change solids ran between them (sketches, planes, selections,
  renames, reads): one read and one settle pause fewer per feature. Only
  within one `execute_workflow` call; anything else reads afresh.
- **`measure_clearance` measures the whole components first**, in one call
  (0.4 s where the face search took 8.5 s on average), and searches face
  pairs only when that gives no distance or `faces: true` asks for the
  nearest faces.
- **`select_edges` refuses an unscoped scan of a large part.** Without a
  `feature`, more than `SOLIDWORKS_MCP_EDGE_SCAN_LIMIT` edges (500) returns
  `edge_scan_too_large` at once, with the count and the time the scan would
  take; `scan_whole_part: true` scans anyway. Unscoped scans took 33 of the
  tool's 42 minutes in the sampled sessions.
- **`select_edges` reads and selects edges through `IDispatch.Invoke`.**
  pywin32 wrapped every face, edge, curve and vertex read, two round trips
  each, and flagged each name called on it, one more. On a copy of
  TubeRack_v9 (4,283 faces, 10,055 edges) a query with five feature
  sources and an `inside_box` took 421 s for 946 edges, most of it
  wrapping and flagging objects read once. Members are now called through
  `Invoke` with each DISPID read once (`adapters/solidworks/raw_dispatch.py`);
  the faces and edges kept are wrapped from the first one's type info,
  without a round trip; and without `append` the edges are selected in one
  `MultiSelect2` call (3.9 s against 23.5 s one by one), still all or
  nothing: when it doesn't select every edge, they are selected one by one,
  which names any that refuse. Piece by piece, an edge is described in
  44.7 ms (was 102.5) and a face box read in 4.3 ms (8.9), measured with
  Blender rendering alongside. `select_face_edges`, `get_selected_entities`
  and `query_geometry` read through the same paths. Timed end to end on
  2026-12-15 (`tests/scripts/probe_select_edges_speed.py`): the same
  TubeRack_v9 query took 113 s (was 421 s), the probe plate's 260 rims
  19.8 s (69.6 s), and `MultiSelect2` 2.8 s against 18.3 s one by one.
- **`select_edges`' `convexity` rule reads through `IDispatch.Invoke` too.**
  Each edge's two faces came back wrapped, about two round trips each, with
  a name flagged on the edge and another on the face: about 13 round trips
  an edge between a flat face and a curved one, counted from the code,
  against 6 or 7 now. MMPLA's query for its 1,778 well rims took 273 s in
  its session (MMPLA_Base_v38, 2026-12-15, old code). On a copy of
  MMPLA_Base_v39 rolled back to the same point it took 120.6 s, about 49 s
  of it convexity (27 ms an edge), 43 s describing edges and 15 s face
  boxes.
- **`between_faces` and `face_point` find the face with SolidWorks' own
  picks.** Finding the face at a point read every face's box first, and
  again after every rebuild: on MMPLA_Base_v38 (about 8,800 faces) each
  `between_faces` query took 78-83 s, nearly all of it boxes. `select_edges`
  now picks at the point: `SelectByID2`, then, since that picks along the
  view (live it gave the face in front or nothing), `SelectByRay` along
  +-X, +-Y and +-Z from 0.01 mm behind the point, as `holes.pick_face` does.
  A face is kept when it passes within 0.01 mm of the point and lies on the
  query's bodies, and every pick is taken back at once, so the selection is
  as it was; when no pick holds, the boxes find the face as before. A point
  on the edge between two faces may give either face. Live (2026-12-15), at
  points on 20 faces of each test part, every pick found the face the boxes
  find, in 0.10-0.14 s a point against 1.2 s (the probe's plate), 16.9 s
  (TubeRack_v9, 4,283 faces) and 15.3-22.3 s (MMPLA_Base_v39) for the boxes.
  MMPLA's ear `between_faces` query took 2.7 s on a copy of MMPLA_Base_v39
  (about 80-90 s in its session).
- **`create_thread` and `create_hole_wizard_hole` no longer rebuild the whole
  part.** Each thread ended with a forced rebuild of every feature
  (`ForceRebuild3`), and a modeled tapped hole made up to four. On
  MMPLA_Base_v38 (1,778 filleted wells) a workflow of four threads, a
  rebuild and a save ran over 10 minutes. They now rebuild only what the new
  feature left out of date (`EditRebuild3`), as `get_mass_properties` and
  the body tools do, and still name a feature that fails in
  `failing_features`; `rebuild_model` stays a full rebuild. Live
  (2026-12-15): `test_live_sw_hole_wizard.py`'s hole and thread volumes
  still match (17 of 18; the one refusal test that fails asks for faces at
  points in the air over its countersink), and MMPLA's four M5 threads took
  9.2-10.0 s each on a copy of MMPLA_Base_v39 rolled back above them,
  against 60-73 s in its session (`tests/scripts/probe_mmpla_speed.py`).
- **`create_thread` finds its edge with SolidWorks' own picks.** Finding the
  circular edge at `edge_point` read every face's box, again for each
  thread, since each thread changes the part (tens of seconds a thread on
  MMPLA_Base_v38, estimated from 4.3 ms a box). It now picks at the point
  first, as `between_faces` does, and keeps the edge when it is circular and
  within 0.01 mm, on a part with one solid body, more than 0.02 mm from the
  edge's ends. Anywhere else it searches by boxes as before, which still
  names every circular edge that close. Live, the picks found all four of
  MMPLA's thread edges on the heavy copy.
- **Workflow summaries keep a read step's answer.** In `execute_workflow`'s
  default `detail: "summary"`, a read step now keeps what it was run for:
  `verify_model`'s checks and bounding box, each `list_*` tool's list,
  `get_feature_definition`'s parameters, `get_sketch`'s sketch and the like
  (17 tools). A mass-properties step keeps its volume, surface area, mass
  and centre of mass, and leaves out the six moments of inertia. The MMPLA
  Base session called `verify_model` after each workflow to get volumes the
  summary had dropped (fixed for mass properties on 2026-12-07, not yet
  merged where it ran). Live (2026-12-15), a workflow's summary kept the
  volume, `verify_model`'s checks and box, and both lists.
- **`delete_feature` no longer lists the whole feature tree twice.** It
  follows the feature's children before deleting and checks each by name
  afterwards, listing the tree only when the count changed by a different
  number (about 6 s saved a delete).
- **Trial features no longer play SolidWorks' error sound.** A cut left
  without a direction built both sides of its sketch to compare them, and
  the side with nothing to cut is a rebuild error, so SolidWorks played
  "Rebuild Error" for every such cut although the trial was deleted. Now a
  cut whose part lies all on one side of the sketch plane (a sketch on a
  face, or on a plane outside the part) goes that way once, read from the
  bodies' boxes (`direction_choice: "from_geometry"`). The trials that
  remain (a sketch inside the part, a requested side that finds no
  material, an Indent tried before shifted copies) run with "Enable sounds
  for SolidWorks events" off, and the user's setting is put back after;
  `SOLIDWORKS_MCP_QUIET_TRIALS=0` leaves the sounds alone.

- **BREAKING: `pattern_circular` no longer takes `equal_spacing`.** With it
  off, SolidWorks read `angle` as the step between instances, not the total
  the description promised, so 60-degree steps needed `angle: 300`. Give
  `angle` for the total or `step_angle` for the step; a call that still
  sends `equal_spacing` gets `invalid_input` saying so.
- **BREAKING: `execute_workflow`'s `steps` are `{tool, arguments}` pairs**,
  and it no longer takes `parallel_execution` (SolidWorks takes one call at
  a time) or `error_handling` (it stops at the first failure). It never ran
  before, so no working call changes.
- **Faster per call** (docs/agents/mcp-speed-review.md): the settle pause is
  now a gap kept *before* the next SolidWorks call, so an agent's own turn
  usually covers it, and read-only calls open no gap
  (`SOLIDWORKS_MCP_SETTLE_MODE=after` restores the fixed sleep). A document
  already flagged is no longer flagged again on every `get_model_info`, and
  method DISPIDs are reused between objects of the same interface and
  document type, after a canary check (`SOLIDWORKS_MCP_DISPID_MEMO=0` turns
  that off). On SolidWorks 2026 this cut `get_model_info` from 6.4 s to 0.2 s
  in a live plate build, and the build's server time from 39 s to 22 s. `get_mass_properties`
  rebuilds only what is out of date, and `list_features` walks the tree once
  when that finds every feature.
- **Faster start**: the server answers the client's handshake before
  connecting to SolidWorks, then attaches in the background (a tool call
  connects, and launches SolidWorks, if that hasn't happened). The optional
  agent and database modules load only when used, and the SolidWorks method
  table is cached instead of importing the 6.3 MB gen_py wrapper. Mock
  startup went from 4.8 s to 3.4 s.
- **Smaller tool list**: planned tools are hidden unless
  `SOLIDWORKS_MCP_SHOW_PLANNED_TOOLS=true`, and listed schemas leave out
  nullable wrappers and input aliases (calls still accept both;
  `SOLIDWORKS_MCP_COMPACT_TOOL_SCHEMAS=false` lists them as before). 48k
  tokens became 34k.
- The API docs index is kept in the server's cache folder, not the folder
  the client happened to start the server in, and is parsed once.
- **A boss SolidWorks built nothing from says why it usually happens.**
  Before, "Failed to create extrusion feature" without crossing contours got
  the generic `operation_failed` hint. On the TubeRack build (2026-11-23),
  closed loops that didn't touch kept failing this way, and `regions: "all"`
  didn't help. The loops ended exactly on a wall plane, but the opening
  edges they met sat 0.003 to 0.03 mm off it. The faces were nearly
  coincident, and SolidWorks can't merge them. Every boss built once it ran
  0.3 mm into the solid. The failure is `feature_not_built` now, and its
  hint names that cause and fix, says to reuse the exact coordinates of
  earlier features, and adds a draft angle that closes the profile before
  the depth. Contours that cross keep their own hint.
- **A chamfer SolidWorks built nothing from says why it usually happens.**
  On the TubeRack build (2026-11-24), `add_chamfer` on a face
  (`'face:x,y,z'`) whose boundary mixed concave inside-corner edges with
  convex end edges failed every time, while the convex edges alone and the
  concave edges alone both built. "Failed to create chamfer" is
  `feature_not_built` now, not `operation_failed`, and its hint says to
  select one kind with `select_edges` (`convexity`), chamfer it with no
  `edge_names`, and chamfer the other kind in a second call; or to try a
  smaller distance.

### Fixed

- **Thread revolutions read as millimetres.** A dimension whose type
  SolidWorks doesn't name was taken as a length, so a SweepThread's D5 of 3
  turns read 3000 mm. A dimension is now also judged by its display
  dimension (angular) and by whether a nonzero `Value` equals its
  `SystemValue`; such a dimension is a `number` with no unit in
  `get_feature_definition`, `get_dimension`, `set_dimension` and
  `list_model_dimensions`. Live: a thread ended after 2.25 revolutions reads
  D5 = 2.25 with no unit (SolidWorks gives its type as -1).
- **`set_dimension` with `configurations: "all"`** left a configuration
  that held its own value unchanged (live: Pressed stayed 6 mm when 8 was
  set in all); `SetSystemValue3`'s "all configurations" skips such a one.
  Each configuration still at its old value is now set again by name and
  read back.
- **`suppress_feature` on a component** no longer reports a false failure
  when no configurations are given.
- **`cross_section` read a slot's half circle wrong** (47.85 mm² instead of
  76.27). `ICurve.Evaluate2` at the edge's `GetCurveParams2` range misses
  every edge on SOLIDWORKS 2026 (COM pitfall #67); points are now read with
  `IEdge.Evaluate2` or a range checked against the edge's ends and middle,
  and a half circle's side is picked by which middle the edge holds.
- **`add_mate`'s walk to its new mate** stops at the first entry whose type
  isn't text. On test mocks the walk never ended, and one test worker grew
  to 69 GB, which took the machine's memory and crashed SolidWorks.
- **A circular pattern or mirror of a small feature on a big part succeeds.**
  Both took a volume change under 0.01 % of the part (0.1 % for a mirror)
  for "nothing", so rings of 0.5 mm wells on MMPLA_Base_v38 (about
  27,000 mm³, 2026-12-15) failed though SolidWorks built them, and stopped
  their workflow; `add_fillet` had the same trap at 1e-7. Now SolidWorks'
  error code on the new feature fails it, any change the geometry summary
  shows counts, and the feature's faces decide when the volume can't be read
  (`adapters/solidworks/built_check.py`). The part is read with the summary
  instead of `get_mass_properties`: no rebuild, and inside `execute_workflow`
  one read per pattern instead of two. The reply adds `faces_made`. Live
  (2026-12-15, `tests/scripts/probe_mmpla_speed.py`): on a 27,000 mm³
  plate a ring of 24 wells 0.5 mm across succeeds (-1.3548 mm³, 46 faces,
  1.1 s) and a mirror of one well (-0.0589 mm³); a ring about an axis
  500 mm away and a mirror about a plane 400 mm away are refused, naming
  SolidWorks' error flag. `add_fillet`'s change wasn't checked live.
- **`execute_workflow`'s summary keeps measurements.** It kept a step's
  scalars and those of each object one level down, so a
  `get_mass_properties` step came back with only
  `mass_properties.principal_axes: null` (MMPLA Lid, 2026-12-06): volume,
  mass and centre of mass are `{value, units}`-style objects one level
  further. A summary now also keeps any object of scalars that carries
  `units`.
- **A chamfer or fillet point given in mm says the points are metres.**
  `add_chamfer` and `add_fillet` take `'x,y,z'` and `'face:x,y,z'` in
  metres while every other input is mm, and a point given in mm failed as
  "No face passes through (20000, 10000, 6000) mm". A missed point more than
  1 m from the origin now adds that the points are metres and the point to
  give (`'face:0.02,0.01,0.006'` for 20, 10, 6 mm), and the field's listed
  description starts with the unit. The units themselves are unchanged.
  Checked live: `face:50,40,12` on a 12 mm plate was refused with the
  point to give, and that point chamfered the face.
- **A section picture taken while SolidWorks is minimized warns.** One came
  out unreadable on the MMPLA Lid build, though other pictures render while
  minimized (COM pitfall #38). `export_image` with a `section` and
  `window_state: minimized` now says to restore SolidWorks with
  `set_solidworks_window` (asking the user first, since it comes up on their
  screen), take the picture again and minimize it. It doesn't restore it
  itself, which would undo the user's choice to keep it minimized.
- **`check_interference` runs in the background.** It used SolidWorks'
  `InterferenceDetectionManager`, which keeps the assembly in the
  Interference Detection display until it is done, and a user saw it come
  up on screen at every call, many in a row in a thread-phase sweep. It now
  intersects the components' solid bodies in the geometry kernel: each part
  component's bodies, copied into place by its `Transform2` and intersected
  with `IBody2.Operations2`, with nothing shown. Each overlapping piece is
  one interference with its volume, as before, and components whose boxes
  don't overlap cost no intersection. SolidWorks' detection still runs,
  unchanged, for `coincident` and when the kernel can't answer (a
  lightweight component, a body that doesn't read, an intersection that
  fails); the reply's `method` says which ran (`body_intersection` or
  `interference_detection`) and a `note` says why. `verify_model`'s
  `no_interference` and `add_mate`'s `check_interference` use the same
  check. The mock adapter answers from its components' boxes instead of
  `None`. Checked live on SOLIDWORKS 2026 (`tests/scripts/probe_interference.py`,
  2026-11-22): the same counts and volumes as SolidWorks' detection for a
  pair, a turned copy, touching bars and a row of ten, in 0.26 to 0.32 s
  against its 1.1 to 2.0 s, with the window left as it was.
- **`close_model` refuses a document named in its input instead of closing
  the active one.** Its input model dropped unknown fields, so in a workflow
  `close_model {"title": "DishRack_Base_TrussA"}` became `{}` and closed the
  active document, `DishRack_Top_TrussC`, unsaved changes and all (Dish Rack
  truss build, 2026-11-23). Unknown fields are refused now, and `title`,
  `name`, `path` or `file_path` get an `invalid_input` saying to name the
  document with `document`; a workflow refuses the step before any step runs.
  Checked live on SOLIDWORKS 2026 (`tests/scripts/probe_truss_fixes.py`,
  2026-11-23): `title` and `path` were refused with both open parts left
  open, a workflow with that step ran none of its steps, and `document`
  closed that part alone.
- **`create_reference_plane` with a point and a normal makes the plane
  through that point, or none.** The plane is built square to a 3D sketch
  line from the point and coincident with the line's start, and the start
  was selected by its coordinates, which takes the first point along the
  view through them. On the Dish Rack truss build, `{"point": [-28.4,0,0],
  "normal": [-1,0,0]}` made a plane through X = +28.4, where an earlier
  plane's line started; the reply said `through_point: false` but kept the
  plane, and the same point with the normal `[1,0,0]` then failed to select
  at all. The start point is now selected as itself (`GetStartPoint2`,
  `Select4` with its mark), with the coordinates only as a fallback, and a
  plane that doesn't pass through its point is deleted with its sketch and
  the call refused, naming the offset-and-flip way instead. Checked live on
  SOLIDWORKS 2026 (`tests/scripts/probe_truss_fixes.py`, 2026-11-23), seen
  along X: the truss's three planes and four more went through their points
  (0.0 mm off, read back with `plane_axes`), each start selected by
  `Select4`. With the old pick by coordinates put back in the probe, both
  planes asked through X = -28.4 were made 56.8 mm off, through +28.4, and
  were deleted and refused, the tree as before; a plane made 10 mm off its
  point was deleted with its 3D sketch.
- **A save to a new path no longer closes another document of that name.**
  Before writing to a path, the save closed any document of the target's
  file name, `CloseDoc("X.SLDASM")`, to free the file. With Windows hiding
  extensions a part and an assembly of one name are both titled `X`, so
  saving the assembly as `X.SLDASM` closed the open part `X` without saving
  it (found by the Aggrewell probe on SOLIDWORKS 2026). Now only a document
  whose file is the target itself is closed, by its path when its title is
  shared.
- **`check_interference` with two or more `components` reports only the
  interferences between them.** It kept every interference of any listed
  component, so a nut and its tray listed gave back the tray's overlaps with
  all the other nuts (Aggrewell enclosure v2). One component still gives
  every interference it is in; two or more give those among them, as
  SolidWorks' Interference Detection checks among the components selected.
- **A pattern of a Thread feature that SolidWorks refuses says so.** A
  `pattern_circular` of an M5 post's thread made nothing
  ("FeatureCircularPattern5 returned nothing"), and one `create_thread` per
  post worked. The message now names a listed Thread feature (`SweepThread`)
  and the `hint` says to thread each post or hole with its own
  `create_thread`. The mock's thread features have SolidWorks' type name.
- **The docs say how to start a thread that mates.** A thread starting at
  its edge, or just past a chamfer, has a partial first turn, and a printed
  M5 nut and post never cleared at any angle; started 1 mm outside the part
  with the length extended, they had a 100 degree zero-interference window.
  `create_thread`'s description and the thread workflow now say to start a
  pitch outside (`start_offset_mm` at least P, added to `length_mm`), and
  the skill notes that a `$steps` path follows the tool's reply
  (`create_thread`'s feature is `data.feature`).
- **A pattern listed beside its own seeds is made without them.** On the
  Aggrewell enclosure lid, a `pattern_linear` of the vents that listed each
  ring's hole, chamfer and circular pattern failed ("FeatureLinearPattern5
  returned nothing"), and so did a `mirror_feature` of the same eight
  features ("InsertMirrorFeature returned nothing"): a pattern or mirror
  carries its own seeds, and SolidWorks refuses them listed again.
  `pattern_linear`, `pattern_circular` and `mirror_feature` now read, before
  selecting, each listed pattern's parents (`IFeature.GetParents`, which
  changes nothing, where `AccessSelections` would roll the model back) and
  its seed count, follow a pattern of a pattern down to the inner seeds,
  and leave out every other listed feature these repeat. The reply names
  them in `left_out` (`feature` and `patterned_by`) and in a `warning`.
  Planes, axes and sketches among the parents are not seeds, and a plain
  feature carries nothing: a chamfer listed with its hole keeps both. When
  a pattern has more parents than seeds (the feature a direction edge
  belongs to is one too), those listed stay in, and are left out only if
  SolidWorks refuses the call with them. If SolidWorks still makes nothing
  while a pattern is listed, the `hint` says so. Checked live on SOLIDWORKS
  2026 (`tests/scripts/probe_aggrewell_fixes.py`, 2026-11-22): a circular
  pattern's parents are its seeds and its axis, its seed count is 2, and a
  linear pattern, a mirror and a nested pattern each left the seeds out with
  the volume exact. A linear pattern along a plate edge has the plate's
  feature as a parent too, so its hole was unsure, and SolidWorks took the
  hole and that pattern listed together.
- **An assembly's bounding box is its solids'.** `verify_model` and the
  other readers of the geometry summary boxed an assembly with
  `IAssemblyDoc.GetBox(0)`, which can be loose and counts more than solids:
  one holding a part with a `create_axis` axis (a line in a 3D sketch) read
  10 mm tall where its solids are 7.2 mm. The box is now that of the shown,
  unsuppressed components' solid bodies: each body's extreme points along
  the assembly's axes, placed by its component's `Transform2` (the bodies
  come in their part's coordinates), as a part's box already was. Hidden and
  suppressed components are left out, with everything below them.
  `bounding_box_method` says `component_extreme_points`; a lightweight
  component, or anything else that can't be read, falls back to `GetBox(0)`
  (`assembly_box`). Checked live on SOLIDWORKS 2026 (2026-11-22): `GetBox(0)`
  read a 7.2 mm block with a `create_axis` line as 10 mm tall; the new box
  was exact for one block, a turned copy, and the copy hidden or suppressed.
- **A part and an assembly of one name are no longer taken for each
  other.** With Windows hiding file extensions, the Aggrewell enclosure's
  `Enclosure_v2_Tray_with_Stamps.SLDPRT` and `.SLDASM` were both titled
  `Enclosure_v2_Tray_with_Stamps`; `close_model` with that `document` closed
  both (`CloseDoc` closes every document of the name it is given), and the
  next call with `.SLDASM` was `not_found`. Now a name that more than one
  open document answers to is refused (`invalid_input`), naming each by its
  file name: a file name with its extension, or a full path, picks one. The
  activation check compares the document's path, not its title, and
  `ActivateDoc3` gets the file name with its extension (then the path) when
  another document has the title, as its help advises. `close_model` closes
  such a document by its full path, or if that leaves it open and it is the
  active one, with `CloseDoc("")`; failing both it closes nothing and says
  so. Its reply's `closed` lists the documents the close took, read before
  and after, with a `warning` when there was more than the one, or none.
  Closing leftovers and the Save Bodies clean-up close by path the same way
  when a title is shared, and `list_open_documents` marks the active
  document by its path (by title it marked both active). Checked live on
  SOLIDWORKS 2026 (2026-11-22), with the titles indeed extensionless:
  `ActivateDoc3` and `CloseDoc` each take a full path and act on that
  document alone, and `CloseDoc("X.SLDPRT")` closes only the part.
- **STL export no longer fails before it works.** `Extension.SaveAs2` was
  called with six arguments and Python `None` where it takes an interface
  pointer, so every export logged a type mismatch and fell back to
  `SaveAs3`. It now gets its eight arguments (COM pitfall #63).
- **The relay can't freeze on a stalled server.** It no longer writes to the
  server while holding its lock, closes a stuck server's input on a thread of
  its own, and keeps the answer to a call sent during a reload.
- **`add_fillet` on the current selection fillets it.** With `edge_names`
  empty (after `select_edges`, `select_face_edges` or a pick in SolidWorks),
  it built nothing: the volume check before the fillet read mass
  properties, which rebuilds the part, and a rebuild clears the selection.
  The volume is now read without a rebuild. Found by the first live run of
  this branch's tests.
- **`add_fillet` names the fillet it made.** On SolidWorks 2025 and later
  `FeatureFillet3` returns a number, not the feature, so the reply said
  "Fillet" and `edit_feature` then found no such feature; the name now comes
  from the feature tree ("Fillet1").
- **`create_sketch` on a missing plane is `not_found`.** SolidWorks' "Type
  mismatch" from a last selection attempt was copied into the message, and
  its HRESULT made the error `com_type_mismatch`.
- **`set_dimension` writes angles and counts in their own units.** It took
  every value as millimetres, so a circular pattern's instance count of 2
  was written as 0.002 and its 180-degree spacing as 0.18 rad, and the
  pattern failed to rebuild. The unit now follows what the dimension
  measures (`IDimension.GetType`): millimetres for a length, degrees for an
  angle, a whole number for a count. The value is read back after the
  rebuild, and one SolidWorks keeps (a driven dimension, or one set by an
  equation) is an error instead of a success. `get_dimension`,
  `set_dimension` and `list_model_dimensions` report `units` and `kind`.
- **`create_sketch` on a plane the part doesn't have** sketched on the Top
  Plane and reported success. It is now a `not_found` error, and the reply's
  `plane` is the plane actually used.
- **`create_sketch` with `"XY"` or `"XZ"`** opened the wrong plane: XY gave
  the Top Plane and XZ the Front. In SolidWorks, and now here, XY is the
  Front Plane and XZ the Top Plane (YZ was already the Right Plane).
- **`construction: true` on `add_line`, `add_circle` and `add_rectangle`**
  was ignored on SolidWorks: the reply said construction, but the geometry
  was normal and split the profile. The tools now set
  `ISketchSegment.ConstructionGeometry` on what they drew, and fail if
  SolidWorks won't take it.
- **The server reconnects after SolidWorks restarts.** Before, once
  SolidWorks was closed or crashed, every call failed with
  `RPC_S_SERVER_UNAVAILABLE` until the MCP server was restarted. Now each call
  first checks, without COM, that the SolidWorks it connected to is still
  running. If it has exited, the server binds to the running SolidWorks with
  `GetActiveObject`; it never starts one. That one call returns
  `error_type: solidworks_reconnected` without running, since the documents it
  worked on are gone, and the next call works. With no SolidWorks running,
  calls return `solidworks_unavailable` until the user starts it.
- **A tool no longer changes a document someone else made active.** If the
  user, or another program driving the same SolidWorks (such as a second MCP
  client), switches the active document between this session's calls, the
  next call doesn't run. It returns `error_type: active_document_changed`,
  naming both documents, until the session calls `activate_document`; before,
  it acted on the other document. Opening, creating, activating, closing and
  listing documents always run, and a session with no document of its own
  still takes whatever is active.
- **`export_image` with `view_orientation: "current"` keeps the view.** It
  no longer zooms to fit, so a close-up can be exported; named views still
  turn the model and zoom to fit. A new optional `zoom_to_fit` input
  overrides the zoom either way (the dashboard preview asks for it), and the
  result reports `zoomed_to_fit`. The `orientation` alias is now applied: it
  was ignored, so `orientation: "current"` exported an isometric view.
- **A cut with no direction given keeps the side that removes more.** On
  the same plane, `create_cut_extrude` used to cut the opposite side from
  `create_extrusion`: `FeatureCut4`'s `Dir=False` goes against the sketch
  normal, and a boss's goes along it. It flipped only when nothing was built,
  so from an offset plane it took a 1.13 mm³ sliver where 9.05 mm³ was meant.
  Now, with `reverse_direction` left out, it cuts along the normal (the
  extrusion's side), measures, tries the other side, and keeps the one that
  removed more (a tie keeps the extrusion's side). That costs up to two more
  cuts and a delete. A `reverse_direction` you set cuts exactly as before
  (true: along the normal, false: against it), flipping once only if it
  finds no material. The result adds `direction_choice` and
  `volume_removed_mm3`.
- **`add_fillet` and `add_chamfer` pick many coordinate edges in one pass.**
  Each edge's bounding box is read once, every point is matched in Python,
  and only edges near a point are measured. 133 points no longer cost 133
  walks over every edge (over 30 minutes). The same edge is chosen as before.
  The model is rebuilt once, before anything is selected, and `add_chamfer`
  no longer re-reads the body for every point.
- **Saving an assembly no longer shows "Save Modified Documents".** Saves
  are silent and write the assembly's modified parts too. If that would
  overwrite the user's own modified part files, nothing is written and the
  tool returns `confirmation_required` with the files; call again with
  `overwrite_modified_references: true` once the user agrees. Saves no
  longer fall back to the dialog-prone legacy `Save()`, and saving a
  never-saved document in place is refused with a message instead of
  opening Save As.
- **Exports pass the right save options.** They passed `2` believing it
  was `swSaveAsOptions_Silent`; it is `Copy`. They now pass `Silent | Copy`.
- **Activating an assembly whose parts changed no longer asks to rebuild
  it.** Every `ActivateDoc3` call passed `swUserDecision`, which shows "Models
  contained within the assembly have changed. Would you like to rebuild the
  assembly now?". The box took the foreground and held the call for 5 s.
  Documents are now activated without a rebuild and then rebuilt with
  `EditRebuild3` when they need it, which shows no SolidWorks window at all
  (`swRebuildActiveDoc` avoided the box but showed a "Loading..." dialog that
  took the foreground). Your own rebuild preference is unchanged.

## [1.6.0] - 2026-11-09

### Added

- **`solidworks-mcp-python selftest`** (#179; `--selftest` works too).
  With SolidWorks running, it builds a part, an assembly, a drawing view
  and a STEP export through the MCP tools, checks each against a hand
  calculation, and prints a report with a link that opens the new
  Compatibility report form already filled in. It never touches a
  document you had open. The docs list the releases checked so far.
- **Tools the U-joint needed** (#209), each checked on SolidWorks 2026:
  - `add_mate` takes a face as a point on it (`face_a`, `face_b`) in that
    part's own coordinates, so a pin mates concentric in its hole;
  - `set_component_state` (new) fixes or floats a component and makes a
    sub-assembly rigid or flexible, keeping its other settings;
  - `create_reference_plane` makes planes at an angle about an `axis`, and
    from a face (`face_point`), sloped or not; `create_axis` now names the
    axis it made;
  - `add_chamfer` takes an `angle` and `flip`;
  - `create_extrusion` takes `thin_side` for thin walls, and an open
    outline makes a bent plate.
- **Every tool accepts a plain dict** (#209). A script calling a tool
  function with a dict gets the same validation as an MCP client; the
  export file tools no longer need `format_type`.

- **Support levels for every tool** (#79). Each tool is `stable` (checked
  live, no known fault), `beta` (a known fault or partial COM coverage),
  `experimental` (not yet checked live) or `planned` (not implemented),
  in one table, `tools/support_levels.py`. The level is in the tool's tags
  (`level:beta`); a beta or experimental tool's description opens with it,
  and its successful results carry it as `warning`. A check keeps the table
  in step with the code. Today: 81 stable, 24 beta, 10 experimental, 40
  planned. `tutorial_simple_hole` is now planned: its cut step fails on
  SolidWorks.
- **Progress bars and a progress page** (#79). The README opens with an
  image of the tools by level and the share of the core SolidWorks COM API
  the adapters reach (208 of 2,838 methods), counted from a committed
  snapshot of the type library. The docs site's new Progress page lists
  every tool with its level and reason, filterable by level and family.
  `python -m solidworks_mcp.progress.generate` regenerates both; a test
  fails when they're stale.

- **`reset_circuit_breaker`** (#208). Re-opens operations the server paused
  after repeated failures, all of them or one by name; the `circuit_open`
  hint now names it.

- **The U-joint demo** (#175, #207). SolidWorks' U-Joint sample, written up
  as a prompt and built by Claude Code (Opus 5.5, medium effort) in 294
  tool calls, is the top demo in the README and on the Demos page, beside
  the original. The same prompt with and without the agent skill made the
  same parts; the skill page records the comparison.
- **The monitor stand, printed.** The monitor-stand demo now shows the
  stand on the printer.

- **An agent skill for using the server** (#175). `solidworks-mcp skill
  install` puts the `solidworks-mcp` skill in Claude Code's skills folder
  (`--project` or `--dir` for others); it covers the build order, units
  (and the inputs that take metres), choosing faces and edges, checking
  results with `verify_model`, recovering from errors, the tools that don't
  work yet and the known faults. The server also serves it as
  `skill://solidworks-mcp/SKILL.md` and sends short usage instructions when
  a client connects. A test fails if the skill names a tool that is gone or
  recommends one that can't run.
- **The server takes `--year`**, the installed SolidWorks release it works
  with (`uvx solidworks-mcp-python --year 2026`). It is required for real
  SolidWorks and `setup` writes it into every client entry, from the newest
  installed release or `setup --year`. Started without it, the server logs a
  warning and uses the newest installed release, so existing entries keep
  working; rerun `solidworks-mcp-python setup` to add it.
- **Every tool carries MCP behaviour hints and a family tag.** Clients now
  see a title for each tool and whether it is read-only, destructive or
  idempotent, so they can ask before a call that deletes or overwrites.
  Each tool is also tagged with its family (`modeling`, `drawing`, ...).
  The hints live in one table, `tools/tool_hints.py`; a tool without an
  entry fails to register. A written standard for tool descriptions
  (`docs/agents/tool-description-standard.md`) and a test that checks it
  come with them; the descriptions themselves are rewritten in the next
  changes (#82).
- **Clearer descriptions for every tool.** Each of the 154 now says what
  the tool does, when to use it and which tool to use instead, what it
  needs, what it changes (or that it is read-only) and what it returns, and
  names its required inputs; the check now covers every module. The 39
  tools that no adapter implements yet say so up front ("Not available yet
  ... planned for a future release"), and inputs a tool ignores are named as
  unused. `add_drawing_view` and `create_technical_drawing` are no longer
  marked destructive: neither overwrites anything. The tool catalog pages
  carry the new summaries (#82).

### Fixed

- **The beta tools' faults** (item 7 in the work queue):
  - `calculate_mass_properties` reported moments of inertia in kg·m²
    under a kg·mm² label; the values are now kg·mm², matching the label.
  - `pattern_circular` and `mirror_feature` reported a pattern or mirror
    of a cut (a ring of holes) as an error; any change in volume now
    counts, and the reply gives `volume_change`.
  - `delete_feature` names every feature it removed, dependents included,
    and can delete a sketch a feature uses: the features built from it go
    with it. SolidWorks refused that delete before.
  - `create_extrusion` and `create_revolve` use the sketch `sketch_name`
    names (a missing name fails, listing the sketches), and
    `create_revolve` turns about the reference axis `axis_entity` names.
  - `create_sketch` gives the sketch the `sketch_name` you ask for. SolidWorks
    won't rename an open sketch, so `exit_sketch` names it and replies with
    the final name; `create_sketch` replies with SolidWorks' name and
    `name_on_exit`.
  - `create_part` assigns its `material`; `get_material` also reports the
    density; `check_interference` honours `include_hidden`; `save_as`
    keeps an existing file unless `overwrite` is on; `execute_macro` runs
    `repeat_count` times; `sketch_tutorial_simple_hole` points at
    `create_cut_extrude`.
  - On SolidWorks versions without `IMassProperty`, the products of
    inertia Ixz and Iyz were swapped.
  - The agent guides' examples no longer send `direction: "cut"` to
    `create_extrusion` (use `create_cut_extrude`) or a sketch line as
    `create_revolve`'s `axis_entity`, which takes a reference axis.
  - `create_part`, `create_assembly` and `create_drawing` say that `name`
    is only a label: SolidWorks names a new document itself.
  - The 23 tools these fixes cover are now `stable`, each checked by a
    live test (`tests/live/test_live_sw_beta_tools.py`).
  - `delete_feature` asks the agent to check with the user first, and its
    reply carries a `warning` naming everything else it deleted (a
    sketch takes the features built from it).

- **`create_extrusion`'s reply says what was built** (#209): the end
  condition SolidWorks used (`MidPlane` for `both_directions`), and the
  thin wall. It used to echo `direction: blind`, so an agent concluded
  `both_directions` was ignored.

- **One failed call could pause a tool for good** (#208). The server's router
  fell back to the VBA adapter, which called back into the router, so one
  failed `create_extrusion` counted as many failures and opened the circuit
  breaker at once; every retry did the same. The fallback is gone (it only
  re-ran the same COM call).
- **`check_interference` repeated an old result** (#209). Its result was
  cached for 60 seconds while components moved; it is no longer cached.

- **The live chamfer and fillet tests treat the faces they name** (#199).
  They assumed the test block's height ran along Z; it runs along Y, so they
  chamfered a side face where they meant the face with the hole, and their
  loose checks didn't notice. Points now come from the measured bounding
  box, and each test checks the removed volume against the exact value
  within 0.001 mm³ (all match to 0.0001 live). The calls that must be
  refused have their own test file.
- **An `add_chamfer` or `add_fillet` entry that selects nothing is logged
  as one warning line**, not a traceback. The error returned is unchanged.
- **The API lookup tools answer from SolidWorks' own type library** (#195).
  `lookup_api_method`, `lookup_api_interface`, `find_related_api_members`
  and `search_solidworks_api_help` used to answer from a hand-typed list of
  about 100 names, many of them wrong: `IModelDoc2.SaveBMP` was "not a
  member", and the made-up `SaveBitmapWithVariableSize` was found. They now
  cover every SolidWorks interface (497 on SolidWorks 2026), and
  `lookup_api_method` returns each member's parameters, which ones are
  outputs, its return type and a description. A name in the wrong case is
  found under its real spelling, with a note.
- **API lookups no longer rebuild the index on every call.** On a machine
  without a `Public\Documents\SOLIDWORKS <year>` folder, or with one left by
  an older release, each lookup rebuilt and rewrote the 3 MB index. Lookups
  now find the index by the type library they read, and report that
  library's year.
- **`discover_solidworks_docs` honours `include_vba: false`**, which it
  ignored.

### Changed

- **BREAKING: inputs that did nothing are refused** (item 7). A call that
  sends one gets an `invalid_input` error naming what to use instead:
  - `create_extrusion.direction` (use `end_condition`) and
    `create_revolve.direction` (use `both_directions`);
  - `create_assembly.components` (use `insert_component`);
  - `create_drawing.model_path` and `.sheet_format`, and
    `create_technical_drawing`'s `template`, `sheet_size`, `sheet_format`,
    `title`, `output_path`, `scale` and `auto_populate_views` (use
    `generate_drawing_package`, `save_file` or `set_sheet_scale`);
    `create_technical_drawing` takes `projection` instead;
  - `save_file.force_save`; `options` on the five `export_*` tools;
  - `check_interference.tolerance` and `.check_all_components`;
  - all four `calculate_mass_properties` inputs;
  - `execute_macro`'s `parameters`, `execution_parameters`, `target_file`,
    `execution_mode`, `pause_on_error` and `log_execution`.
  `add_drawing_view` refuses an `operation` other than `add`. Moments of
  inertia from `calculate_mass_properties` are a million times larger
  than before, because they are now in the kg·mm² their label always said.

- **Building the API index needs SolidWorks installed, not running**, and
  never starts or calls SolidWorks. The lookups build the index themselves,
  and an index written by an older version is rebuilt automatically. Without
  a SolidWorks type library on the machine they answer "no match" and say
  why, instead of guessing.
- **`discover_solidworks_docs` no longer returns the whole index**, which is
  now megabytes. It returns a summary, the type library it read and the
  saved file. `auto_discover_if_missing` is no longer needed but is still
  accepted.
- **The docs tools' descriptions tell an agent how to use them**: what they
  need, that nothing has to be run first, what `index_status` means, and an
  example input.

## [1.5.0] - 2026-11-01

The first release on PyPI. Install with `uvx solidworks-mcp-python setup`;
nothing to clone.

### Added

- **On PyPI, GitHub Releases and the MCP Registry** as
  `solidworks-mcp-python` (`io.github.andrewbartels1/solidworks-mcp-python`
  in the registry). `uvx solidworks-mcp-python` starts the server and
  `uvx solidworks-mcp-python setup` connects your MCP clients. The PyPI page
  shows the README with its GIFs and links intact (#172).

- **Guided install: `install.ps1` and `solidworks-mcp setup`.** One script
  creates the `.venv`, installs the server and runs the setup command.
  Setup finds the installed SolidWorks versions and your MCP clients
  (Claude Desktop in all three of its config locations, Claude Code,
  VS Code, Cursor, LM Studio), checks that the server starts, and adds a
  `solidworks` entry that runs the installed `solidworks-mcp.exe` by full
  path, with no paths to type. It changes only that entry: other servers'
  entries are never shown or changed, the file is backed up first, written
  in one step and read back to check it. Older entries for this server
  (`run-mcp.ps1` and the like) are offered for removal. `--dry-run`,
  `--yes`, `--client`, `--remove`, `--replace-old` and `--mock` are
  supported. The README's install and client sections now lead with it,
  and the docs Installation page has a Troubleshooting section.
- **Demos page** in the docs: every demo GIF with what it checks, its
  prompt, its tool calls (all 58, with arguments, for the README demo) and
  the test that made it. The README's Demos section shows the GIFs in a
  grid, each linking to its entry.

GD&T on drawings (first step of #182):

- **`add_gtol`** adds a feature control frame (position, flatness,
  perpendicularity, parallelism, surface profile, concentricity) with a Ø
  zone, a material condition and up to three datums. It goes on a drawing
  dimension (the usual place for a hole's position tolerance), on an edge
  with a leader, or free on the sheet. The frame is read back, so one
  SolidWorks did not fill in is an error.
- **`add_datum_tag`** puts a datum feature symbol (A, B, C, ...) on a drawing
  edge.

Drawing layout:

- Each model dimension is kept in the view that shows most of the model's
  dimensions, so a plate sketched on Top is dimensioned in its plan rather
  than edge-on in the front view.
- A diameter or radius leader stays on its feature when its text is moved,
  and its text steps outward from the feature; a leader no longer runs
  through another dimension's text.
- The layout re-plans, from the real geometry, whatever is still in
  conflict after the first pass (up to three passes).
- `insert_bom_table` slides a table placed by the sheet's anchor back onto
  the sheet (`moved_onto_sheet`).
- Dimensions that do not touch share a row: the hole positions at each end
  of a plate sit in one row, its overall length in the next.
- A dimension's text width counts each SolidWorks code (`<MOD-DIAM>` for
  Ø) as one symbol, not as ten characters.
- `generate_drawing_package` lays the dimensions out again on the finished
  sheet, clear of each view's caption and note as drawn, before checking it.
- `add_gtol` on a dimension lays the view out again with the frame counted
  as part of that dimension, so the frame does not land on its neighbours.
- `generate_drawing_package` takes `include_bom` (assemblies): the BOM goes
  in the top of the isometric view's cell, with the isometric fitted below.
- `generate_drawing_package` draws the front, plan and side views with hidden
  lines visible (dashed), so through holes show in the front and side views;
  `hidden_lines_visible` reports each view as read back.
- A hole note with its GD&T frame may sit inside the part, near its hole on a
  short leader, when it is well inside the view and clear of every feature
  the dimensions start from; `add_gtol` tries there first. The overlap check
  allows the same and nothing else inside a view.
- Notes inside views (SolidWorks puts a caption into the active view) are
  kept clear of, as well as notes on the sheet.
- On an assembly, `generate_drawing_package` leaves the model's own
  Material property alone: a link to an assembly's material showed
  "<not specified>".
- View captions read FRONT VIEW, TOP VIEW, SIDE VIEW and ISOMETRIC VIEW
  (were FRONT ELEVATION, PLAN, SIDE ELEVATION, ISOMETRIC).
- `add_gtol` finds a part's dimension on an assembly drawing, where its name
  can carry the component (`D3@Sketch1@Demo Plate-1@...`).
- The README opens with a recorded demo: a prompt answered in 58 tool calls,
  from sketch to an assembly drawing with GD&T and a BOM.
  `tests/scripts/live_demo.ps1 -Record` records a live test (changed frames
  only, captions as each step starts) and builds a sped-up GIF.

Model verification (#173):

- **`verify_model`** checks the active part or assembly against what you
  expected, in one call. It covers mass and volume within a tolerance,
  overall size, feature count and solid-body count; for assemblies also
  component count, mate count and no interference. Each check reports
  expected, actual and pass/fail. A value that cannot be measured reports
  `null`, never a pass. With no expectations it reports what it measured.
- **`measured_change`** on `create_extrusion`, `create_revolve` and
  `create_cut_extrude`: volume, overall size and body count before and after
  the feature. A feature that succeeds without changing the volume gets a
  `warning`.
- New adapter read `get_model_geometry_summary`: bounding box from each
  body's exact extreme points, solid-body count, volume, component and mate
  counts. It never rebuilds the model or clears the selection.

Packaging (#172):

- **PyPI and MCP Registry release.** Pushing a `v*` tag builds the package,
  publishes it to PyPI, creates the GitHub Release from this changelog and
  publishes `server.json` to the official MCP Registry. Both registries use
  the workflow's GitHub identity; no tokens are stored.
- **`uvx solidworks-mcp-python`** runs the server without cloning the repo
  (new `solidworks-mcp-python` entry point alongside `solidworks-mcp`).
- The server now reports the package version to MCP clients instead of
  FastMCP's default.

Engineering-data tools, contributed by @SaiqKamran (#117) and signed off live
against SolidWorks 2026:

- **`list_model_dimensions`** (#131): every dimension's editable full name
  (`D1@Sketch1`), value and system value, optionally for one feature.
- **`measure_entities`** (#132): area, perimeter, length, radius, distance
  and angle of one or two faces, edges or vertices.
- **`get_material`** (#133) and **`set_material`** (#134): read and assign a
  part's library material; the assignment is read back, and an unknown name
  is `not_found`.
- **`list_available_materials`** (#135): search the configured and built-in
  `.sldmat` libraries.
- **`get_custom_properties`** (#136) and **`set_custom_property`** (#137):
  read and write title-block/BOM properties, with resolved `$PRP:` values.
- **`export_flat_pattern`** (#138): a sheet-metal part's flat pattern to DXF
  or DWG.

Drawing-dimension tools, also contributed by @SaiqKamran (#117) and signed
off live against SolidWorks 2026:

- **`insert_model_dimensions`** (#144): the model's dimensions on the active
  drawing's views, each shown once; pictorial views are skipped unless named.
- **`arrange_dimensions`** (#145): moves dimensions outside the views in rows
  and checks the real geometry for overlaps; any that remain are listed in
  the error.

Drawing-package tools, the last part of @SaiqKamran's #117:

- **`insert_bom_table`** (#148): a bill of materials for an assembly drawing
  view (top-level, parts-only or indented), snapped to the sheet's BOM anchor
  with the library `bom-standard` template by default.
- **`set_sheet_scale`** (#149): sets the active sheet's scale and reads it back
  from the sheet.
- **`generate_drawing_package`** (#150): a complete A3 drawing of a part or
  assembly in one call: ISO sheet format, third-angle views plus an isometric
  at the largest standard scale that fits, model dimensions shown once and laid
  out with `arrange_dimensions`, a filled title block, view captions and a
  NOTES block, checked for overlaps on the read-back geometry, saved as
  `<drawing number>.SLDDRW` plus a PDF.

### Changed

- **The README installs with `uvx`.** Install uv, then run
  `uvx solidworks-mcp-python setup`. Every client config in the README runs
  `uvx solidworks-mcp-python`, with no local paths. Installing from a clone
  with `install.ps1` is on the docs Installation page. Use
  `solidworks-mcp-python`, not `solidworks-mcp`: `uvx solidworks-mcp`
  installs a different project.
- **The SolidWorks badge says "tested on 2026".** Other versions may work
  but haven't been tested, and the README now says so.

### Fixed

- **`solidworks-mcp setup` run through `uvx`** writes an entry that runs
  `uvx solidworks-mcp-python`, by uvx's full path, instead of a launcher in
  uv's cache folder, which stops working when uv cleans its cache. The
  start-up check still runs the launcher that is running setup.
- **`--help`** lists one line per option, instead of a garbled docstring.
- **Docs deploys are no longer skipped.** Pull-request docs builds have their
  own concurrency group, so they can't cancel a queued `main` deploy (#194).
- **`create_cut_extrude`**: a blind cut from a sketch inside the body (for
  example a circle on the Front Plane of a mid-plane block) returned no
  feature on SolidWorks 2025 and 2026. One-way cuts are now single-ended; when
  the requested direction finds no material (a sketch on a face, or on a plane
  at the edge of the body) the cut is retried the other way and the reply says
  so with `direction_flipped`. A cut that builds nothing either way fails with
  the new `feature_not_built` error type, which names what was tried (#193,
  COM pitfall #35).

Found in the live sign-off of the drawing-package tools on SolidWorks 2026:

- **`generate_drawing_package`** builds the sheet in separate COM steps
  (sheet, views, layout, dimensions, notes, check, title block), each followed
  by the settle pause; one long burst of drawing calls is the pattern that
  crashed SolidWorks 2026 (COM pitfall #26).
- **`generate_drawing_package`**: the DWG NO. and TITLE are shrunk to fit
  their title-block boxes, so a long drawing number no longer runs into the
  size box. A field that still does not fit is reported as an overlap. The new
  `title_block_text_height_mm` option sets a smaller text height.
- **`insert_bom_table`**: the table grows up from its bottom-left corner, so
  on a sheet with no format it no longer hangs below the sheet. The result
  includes the table's box, and a table that runs off the sheet is an error.

## [1.4.0] - 2026-10-22

Minor release. New tools and a uniform error contract; every change is
additive for MCP clients. Every new tool and fix was signed off live against
SolidWorks 2026.

### Added

- **`select_feature`** (#106): select a feature, sketch or plane by name
  (bare or `Name@Part`, optional append).
- **`select_face_edges`** (#119): find a face by side, point or reference
  plane and select its edges, optionally only circular or linear ones.
  Chains into `add_chamfer(edge_names=[])`.
- **`rebuild_model`** (#106): `ForceRebuild3` plus the feature errors
  SolidWorks reports, each with severity, error code, parent features and a
  hint.
- **`list_drawing_views`** (#106): the active drawing's view names.
- **Error contract** (#123): every tool runs inside one error boundary, and
  every error payload carries `error_type` and an actionable `hint` alongside
  `status`, `message` and `execution_time`. The categories are listed in the
  tool catalog.
- **Live demo runner** (#127): `tests/scripts/live_demo.ps1` runs one live
  test and prints its `[evidence]` lines.

### Fixed

- `exit_sketch` closes a sketch left open in SolidWorks even when the server
  lost track of it (#120).
- COM calls from the wrong thread are refused with a clear
  `com_wrong_thread` error instead of a cryptic `AttributeError` (#121).
- `create_drawing` falls back to a blank A-size drawing when no template is
  configured (#122).
- A short settle pause after every COM operation; back-to-back calls crashed
  SolidWorks 2026 in its idle-time refresh.

### Changed

- `save_assembly(include_references=True)` copies the assembly and its
  dependencies directly. Its tool-layer Pack-and-Go never worked on
  SolidWorks 2026 and was removed, along with the `native_pack_and_go_error`
  response field (#125).
- Depends on `pydantic-ai-slim[openai,anthropic,mcp]` instead of the full
  `pydantic-ai`; the server only uses those providers (#126).
- Docs build with `strict: true`; `mkdocs` is pinned below 2 (#46).
- Honest 100% coverage with no `# pragma: no cover`, and a test tree that
  mirrors `src/` (#124).

### Security

- `certifi` 2026.10.19 (drops compromised emSign roots), `pillow` 13.0.0,
  `virtualenv` 21.14.13; `aiohttp` is no longer a dependency (#126).

Tool count 134 → 138.

## [1.3.0] - 2026-10-13

Minor release.

### Added

- **`add_chamfer` tool** (#110): equal-distance chamfers on named or
  currently selected edges, wired through every adapter layer.
- **`get_selected_entities` tool** (#112): read which faces, edges and
  vertices are highlighted in the live SolidWorks UI, with their geometry.

### Fixed

- `create_cut_extrude` works again: the real `FeatureCut3` signature, and an
  explicit or tree-verified sketch instead of a guessed one (#109).
- The circuit breaker is per operation, so one failing tool no longer blocks
  the others (#109).
- `auto_center_marks` counts centre marks with the correct
  `swAnnotationType_e` value on R2026x (#107).
- `export_image` captures its own document's window, not whichever one is in
  front (#112).

### Security

- Pinned transitive `httpx2`/`httpcore2` and bumped `uv.lock` past the
  October 2026 Trivy CVEs; Dependabot added (#108, #111).

Tool count 132 → 134.

## [1.2.0] - 2026-09-06

Minor release — new tools, all additive and backward compatible. All three
verified live against SolidWorks 2026.

### Added

- **`create_reference_point` tool** (#58) — reference points on the active
  part: `along_curve` (a point on the edge under a coordinate, at a distance
  or percentage of its length) or `face_center`. Completes the reference-
  geometry set alongside `create_reference_plane` / `create_axis`.
- **`save_body_as_part` tool** (#62) — extract one named solid body from a
  multibody part to a standalone `.sldprt` via `CreateSaveBodyFeature`; the
  response lists every solid body found so an unknown name reports the real
  options.
- **`auto_center_marks` tool** (#63) — run SolidWorks' automatic centre-mark
  insertion (holes / fillets / slots) on a named drawing view, reporting the
  centre-mark count before and after.
- **Tutorial: "Smart Dimensions, Reference Points, Save Bodies & Centre
  Marks"** — a prompt-driven walkthrough of the three new tools plus
  `add_sketch_dimension`, captured from a live SolidWorks 2026 MCP session
  (real `export_image` screenshots), with the exact prompt text and the
  tool-call sequence each prompt produces.

Tool count 129 → 132. Also corrects a long-stale `drawing.py` tool count
(reported 8, 12 tools were actually registered → now the true 13).

## [1.1.0] - 2026-09-06

Minor release — new tools, all additive and backward compatible.

### Added

- **`rename_feature` tool** (#59) — rename a feature on the tree via the
  settable `IFeature.Name` property, with read-back verification and a
  name-collision guard. Wired through every adapter layer with mock + tool
  tests and `tests/test_live_sw_wave2.py`; verified live against SW 2026.
- **`set_units` tool** (#60) — set the document linear unit system
  (`mm`/`cm`/`m`/`in`/`ft`, plus aliases). Sets `swUnitSystem` and reads it
  back from the document to confirm adoption; the swconst integers were
  transcribed from a live `swconst.tlb` (the published API help omits them).
  `create_part`'s previously-ignored `units` parameter now routes through
  the same helper.
- **`list_open_documents` / `activate_document` tools** (#61) —
  `list_open_documents` is a read-only `ISldWorks.GetDocuments` enumeration
  (`title`, `path`, `type`, `is_active`); `activate_document` resolves a
  target by title / path / file name, calls `ActivateDoc3`, and verifies
  against `ActiveDoc`.
- **Granular API-lookup tools** (#64) — `lookup_api_method`,
  `lookup_api_interface`, `find_related_api_members` in the docs-discovery
  layer (`lookup_api_enum` split to a follow-up).
- **SoC `script_line` capture** (#28) — every `ToolCallRecord` now stores the
  rendered SolidWorks-as-Code line at write time; a startup `ALTER TABLE`
  check backfills the column on existing local databases.
- **Config toggles** — `SOLIDWORKS_MCP_SOC_LOGGING_ENABLED` (off by default)
  and `SOLIDWORKS_MCP_DOCS_INDEX_AUTO_REFRESH` (on, 21-day staleness).

### Fixed

- Tools that read `adapter.currentModel` now resync from `ISldWorks.ActiveDoc`
  first (shared `_sync_current_model_from_active`, factored out of the #91
  fix), so `set_units` / `rename_feature` / `get_model_info` work for
  documents opened in the SolidWorks UI rather than through a tool.

## [3.1.0] - 2026-03-11

### Fixed
- **Critical: SelectByID2 Type Mismatch** (Issue #8) - Replace `null` with `undefined` for COM optional parameters across all `SelectByID2` and `SaveAs` calls. COM interprets `null` as VT_NULL which causes DispInvoke type mismatch errors.
- **Sketch Selection Strategy** - Prioritize feature tree traversal (`FeatureByPositionReverse` + `GetTypeName2`) over `SelectByID2` for sketch selection. This approach is more reliable and avoids COM selection issues entirely.
- **Mass Properties Null Safety** - Add null coalescing guards in analysis tools to prevent `TypeError` when calling `.toFixed()` on sketch-only documents that return null for numeric properties.

### Removed
- Dead refactored modules (`index.refactored.ts`, `modeling-refactored.ts`, `api-refactored.ts`, `tsconfig.refactored.json`) that were never integrated
- Incomplete clean architecture directories (`src/application/`, `src/commands/`, `src/infrastructure/`) that added complexity without being wired into the server
- Duplicate `.eslintrc.json` (project uses `eslint.config.js` flat config)
- Unused package.json scripts (`build:refactored`, `dev:refactored`, `start:refactored`, `migrate`)

### Added
- `CLAUDE.md` project guide for AI contributors

### Changed
- Moved 7 analysis/architecture docs from repo root to `docs/` directory
- Updated package.json description and keywords to reflect actual architecture

## [3.0.9] - 2025-09-10

### Fixed
- **Critical: Winax Module Loading** - Reverted to simple ES module import pattern that matches working version
- **COM Object Access** - Fixed GetTitle/GetType/GetPathName property access on Document objects
- **Part Creation** - Use NewPart() method instead of NewDocument() with template

### Changed  
- **Installation Method** - Documented that local installation is required due to winax native module compilation
- **README Documentation** - Added clear warnings and explanations about winax installation requirements

### Technical
- Removed complex eval-based winax loading in favor of direct import
- Cleaned up test files and debugging artifacts
- Updated documentation to reflect installation limitations

### Known Issues
- Global npm installation does not work due to winax native module requirements
- Each Windows system must compile winax locally during npm install

## [3.0.8] - 2025-09-10

### Fixed
- **COM Object Method Access** - GetTitle/GetType are properties on Document objects, not Application
- **Part Creation** - Added fallback to NewDocument when NewPart fails

## [3.0.1 to 3.0.7] - 2025-09-10

### Fixed
- Multiple attempts to fix winax module loading and COM object creation
- Winston logger file-only output to prevent MCP protocol corruption
- Zod schema to JSON schema conversion for Claude Desktop tool visibility

## [2.2.0] - 2025-08-19

### Fixed
- **Critical: Handlebars Helper Registration** - Added all necessary Handlebars helpers (eq, ne, lt, gt, lte, gte, and, or, not) to fix VBA generation tools
- **Template Name Mismatch** - Fixed batch_export template mapping and created proper batch_export.vba template
- **Rebuild Model API** - Updated to use correct SolidWorks API methods (ForceRebuild3, EditRebuild, Rebuild) with fallback strategies
- **Close Model Error Handling** - Added safe error handling for title retrieval preventing COM object access errors
- **Export File Robustness** - Enhanced export functionality with format-specific handling and retry logic
- **Mass Properties Extraction** - Improved getMassProperties with comprehensive error handling

### Added
- batch_export.vba template for batch export operations
- Debug scripts (debug-server.mjs, debug-wrapper.mjs, test-fixes.mjs) for troubleshooting
- SWChecklist.md comprehensive testing checklist
- zod-to-json-schema dependency for schema validation
- ensureCurrentModel helper method in api.ts

### Improved
- Enhanced error handling across all API methods with multiple fallback strategies
- Better COM object access patterns for Windows SolidWorks compatibility
- Template compilation with proper error recovery
- API compatibility for different SolidWorks versions

## [2.1.0] - 2025-01-11

### Added
- **Massive VBA Generation Expansion** - Added 5 new comprehensive VBA generation modules
- **Part Modeling VBA Tools** - Reference geometry, advanced features (sweep, loft, boundary), patterns, sheet metal, surface modeling
- **Assembly Automation VBA** - Complete mate types, component management, interference analysis, configuration management
- **Drawing Automation VBA** - View creation, dimensioning, annotations, tables, sheet format management
- **File Management & PDM VBA** - Batch operations, custom properties, PDM vault operations, design tables
- **Advanced Features VBA** - Configurations, equations, simulation setup, API automation, error handling

### Improved
- Fixed TypeScript compilation errors for better CI/CD stability
- Added proper type definitions for dotenv
- Corrected template string interpolation in VBA code generation
- Enhanced error handling in VBA generation

### Technical
- Added 3,300+ lines of sophisticated VBA generation code
- Modular architecture with domain-specific modules
- Full TypeScript support with Zod validation
- Comprehensive error handling and logging capabilities

## [2.0.1] - 2025-01-11

### Fixed
- Repository URLs corrected to GitHub repo
- Package-lock.json added for CI/CD
- ESLint errors resolved

## [2.0.0] - 2025-01-11

### Added
- Complete architecture rewrite with enterprise features
- Macro recording and playback system
- SQL integration for design tables
- PDM vault management
- Knowledge base with ChromaDB integration
- State management system
- Cache management
- Advanced resource registry

## [1.0.0] - 2025-01-08

### Added
- Initial release of SolidWorks MCP Server
- Full SolidWorks API integration via COM
- VBA script generation from templates
- Support for modeling operations (create, modify, dimension control)
- Drawing automation tools
- Multi-format export capabilities (STEP, IGES, STL, PDF, DXF, DWG)
- Analysis tools (mass properties, interference, geometry checks)
- Batch processing capabilities
- Automatic Claude Desktop configuration
- Comprehensive TypeScript implementation
- Windows-native COM integration via winax

### Features
- 25+ MCP tools for SolidWorks automation
- Handlebars-based VBA template system
- Support for SolidWorks 2021-2025
- One-command npm installation
- Auto-configuration of Claude Desktop
- Type-safe TypeScript architecture

### Documentation
- Comprehensive README with examples
- Installation guide
- Contributing guidelines
- VBA template examples