# Live Test Plan: Two Agents, Two SolidWorks

Checks `SOLIDWORKS_MCP_SOLIDWORKS_PID` (runbook #16 in `CLAUDE.md`,
`adapters/solidworks/instances.py`) on real SolidWorks. The unit tests fake
the running object table (ROT); what only a live run can show is listed
under [What this plan settles](#what-this-plan-settles). The attach-only
checks ran on 2026-12-19 ([results](#run-on-2026-12-19)), and so did the
steps with two SolidWorks ([results](#run-with-two-solidworks-on-2026-12-19)).

## Before starting

- Ask the user, at that moment. Every other Claude session using SolidWorks
  must be idle, and the user's open work saved: the test creates scratch
  parts in both SolidWorks (never saved, closed at the end).
- Start a second SolidWorks directly: `Start-Process "C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe"`.
  So far only a SolidWorks started this way had an entry of its own; ones
  started from the 3DEXPERIENCE launcher had none (COM pitfall #68). Record
  both:

  ```powershell
  Get-Process SLDWORKS | Select-Object Id, StartTime, MainWindowTitle
  ```

  Call the one started first **A** and the new one **B**. If B won't start,
  or A or B shows a license message, stop: this edition's license allows one
  session, and the feature can't help here.
- Record how each was started, and which ROT entries each has (COM pitfall
  #68). Both commands only read: the second reads the ROT's names and binds
  nothing. Run the second from this branch's worktree:

  ```powershell
  Get-CimInstance Win32_Process -Filter "Name='SLDWORKS.exe'" | Select-Object ProcessId, ParentProcessId, CreationDate, CommandLine
  ```

  ```powershell
  $env:PYTHONPATH = "$PWD\src"; & "C:\Users\gonza\Documents\Claude Sandbox\SolidworksMCP-python\.venv\Scripts\python.exe" -c "import pythoncom; from solidworks_mcp.adapters.solidworks.instances import SolidWorksProcesses, listed_solidworks; from solidworks_mcp.adapters.solidworks.sessions import SessionRegister, session_directory; named, shared = SolidWorksProcesses(pythoncom, SessionRegister(session_directory())).entries(); print('SLDWORKS.exe', sorted(listed_solidworks() or [])); print('own entries', sorted(named)); print('shared entries', len(shared))"
  ```

  The shared entry belongs to one of them (the server asks it which). What
  follows depends on the own entries:
  - both A and B have one, or one of them does: run the whole plan;
  - neither does: only the one holding the shared entry can be reached. Run
    step 10 alone, which checks the error names the other, and stop.
    Record both outputs for pitfall #68.

## Servers under test

Run this branch's code without merging it: three local MCP entries (for
example in a scratch folder's `.mcp.json`), each a Claude Code session of its
own. Replace `<A>` and `<B>` with the process ids.

```json
{
  "mcpServers": {
    "sw-a": {
      "command": "C:\\Users\\gonza\\Documents\\Claude Sandbox\\SolidworksMCP-python\\.venv\\Scripts\\python.exe",
      "args": ["-m", "solidworks_mcp.server", "--year", "2026"],
      "env": {
        "PYTHONPATH": "<this worktree>\\src",
        "SOLIDWORKS_MCP_SOLIDWORKS_PID": "<A>"
      }
    }
  }
}
```

- **T1**: `sw-a`, pinned to A.
- **T2**: the same with `SOLIDWORKS_MCP_SOLIDWORKS_PID` set to `<B>` (`sw-b`).
- **T3**: the same with `"auto"` and `"args"` ending in `"--hot-reload"`
  (`sw-auto`).

Each session loads only its own entry.

## Steps

Record each reply's `message`, `error_type` and `server_time_s`. The session
files say which SolidWorks each server took:

```powershell
Get-ChildItem "$env:LOCALAPPDATA\solidworks_mcp\sessions\*.json" | ForEach-Object { Get-Content $_ }
```

1. **Auto takes the SolidWorks started last.** Before T1 and T2, start T3
   and call `get_model_info`. Expect T3's session file to show B, not A
   (which has been open longer). If another session's file already names A,
   this only shows the claim is respected. End T3.
2. **Each pinned server binds its own SolidWorks.** In T1 and T2, call
   `get_model_info`. Expect one session file per server, `solidworks_pid` A
   for T1's and B for T2's.
3. **Parallel work.** Send T1 and T2, at the same time, the same small build:
   `create_part`, a 40 x 20 mm rectangle on Front, `exit_sketch`, a 10 mm
   `create_extrusion`, `verify_model` (expect volume 8000 mm³). Expect:
   - no `active_document_changed` in either session;
   - `Get-Process SLDWORKS | Select-Object Id, MainWindowTitle` shows each
     scratch part in its own SolidWorks;
   - the two builds overlap in time, and each takes about as long as the
     same build alone (time one alone first).
4. **Windows stay apart.** In T2, `set_solidworks_window` with `state:
   "minimize"`, then `create_part`. Expect B to stay minimized and A
   untouched (still in the state it was).
5. **A third server with auto finds none free.** Start T3 again and call
   `get_model_info`. Expect `solidworks_unavailable` whose message names
   both: `SolidWorks <A>: MCP server <T1's pid>; SolidWorks <B>: MCP server
   <T2's pid>`.
6. **Auto takes the one let go.** End T2's session (its server exits and
   its session file goes). In T3, call `get_model_info` again (wait 30 s
   first: a failed connect isn't retried sooner). Expect it to work, and
   T3's session file to show B.
7. **A hot reload keeps it.** In T3, `create_part`, then `reload_mcp_server`,
   then `list_open_documents`. Expect T3's scratch part still listed (the
   new server kept B) and its session file still B.
8. **A closed SolidWorks is not replaced.** Close B (discard the scratch
   parts). In T3 call `get_model_info`. Expect `solidworks_unavailable`
   saying the server stays on SolidWorks process B and to restart it; it
   must not bind A, where T1 is. Then in T1 call `get_model_info`: still A,
   working.
9. **A wrong process id says so.** Change T2's entry to a process id that
   isn't running, start it, call `get_model_info`. Expect
   `solidworks_unavailable` naming the setting and listing the SolidWorks
   running now (A).
10. **One out of reach is named.** When one of the two has no entry of its
    own and the other holds the shared entry, set T2's process id to the one
    out of reach, start it and call `get_model_info`. Expect
    `solidworks_unavailable` at once, saying that SolidWorks runs but can't
    be reached and which one holds the shared entry.

Clean up: close every scratch part without saving (`close_model` with
`save: false`, in the session that made it), end T1 to T3, and remove the
test entries.

## With one SolidWorks only (attach-only)

These need no second SolidWorks and create nothing; each server connects,
reads and is ended. Run the census command above first, then a test entry
(as in [Servers under test](#servers-under-test)) set to:

1. the SolidWorks' own process id, then `get_model_info`: works, also when
   it has no entry of its own (it is reached through the shared entry, which
   says it is that process);
2. `auto`, then `get_model_info`: works the same, and the server's session
   file names that process;
3. a process that runs but isn't SolidWorks (Explorer's), then one that
   isn't running: each fails at once with `solidworks_unavailable` saying
   which.

### Run on 2026-12-19

On SolidWorks 34392, started directly (it had `SolidWorks_PID_34392` and held
the shared entry). Scripts drove the adapter as a server does, with session
files in a scratch folder; no MCP entries were used:

- **1, its own process id:** passed. It bound through its own entry in
  0.031 s and, with that entry hidden from the census, through the shared
  entry in 0.037 s, after `GetProcessID` answered 34392 in 0.007 s. Both found
  frame window 200016, of process 34392, and wrote `solidworks_pid: 34392` in
  the session file, which disconnect removed.
- **2, `auto`:** not run as written. Two live servers (3060 and 17672) were
  bound to 34392, so `auto` refused in 0.01 s with `solidworks_unavailable`
  naming both, as step 5 expects. Taking a free SolidWorks is still to check.
- **3, a wrong process:** passed. For process 4 (System) the error said it
  isn't SolidWorks; for 999996 it said that process isn't running, and listed
  34392. Each took 0.01 s and bound nothing.

Still to run: these three through an MCP entry with `get_model_info`.

## Run with two SolidWorks on 2026-12-19

No SolidWorks was running (34392 had been closed), so with the user's OK two
were started directly from `SLDWORKS.exe`, 41 s apart: A, 26272 (frame
397574), then B, 15400 (frame 2298378). Each had its own entry within 8 s,
and both ran at once on this license (SOLIDWORKS Design Premium for
Students 2026 SP4.1). B opened with a box that has only OK, "A journal file
could not be created. Auto recover will not work. Another session of
SOLIDWORKS may already be running on this machine."; its frame came up once
OK was pressed. The branch's server (607a204) ran as T1 to T3, each started
over stdio by a script acting as the MCP client (T3 with `--hot-reload`),
not through Claude Code entries; the session files were the real ones.

- **1:** passed. T3's session file named B.
- **2:** passed. T1's file named A and T2's B. T2's snippet
  `return app.GetProcessID();` returned 15400 (run 6 ms, call 0.70 s).
- **3:** passed. T1 alone took 11.4 s, 5.5 s of it the first `create_part`
  in that SolidWorks. Then T1 and T2 at once: T1 7.0 s, T2 11.5 s (its first
  `create_part` in B 6.5 s), overlapping 7.0 s. No `active_document_changed`;
  `verify_model` passed in both (8000 mm³); A listed only T1's part and B
  only T2's. Two builds at once took no longer than each alone.
- **4:** passed. B stayed minimized through `create_part`; A stayed
  maximized; neither frame kept `WS_EX_NOACTIVATE`.
- **5:** passed in 0.001 s: `solidworks_unavailable` naming 15400 (MCP
  server 32208) and 26272 (MCP server 23104).
- **6:** passed. 31 s after T2 ended, T3 connected to B (1.9 s).
- **7:** passed. `reload_mcp_server` took 3.6 s; the new server (relay
  21188) wrote B in its file and listed T3's part.
- **8:** failed first, then passed after a fix. T3 closed the three scratch
  parts in B, and B exited 16 s after `WM_CLOSE`; T3's `get_model_info` then
  said `no_active_document`, "No active model", in 0.002 s. It looks for the
  active document before any COM call, so nothing noticed the exit. Since
  `11fd4d6`, a bound server's `connection_problem()` asks Win32 whether its
  SolidWorks still runs. Run again with B2, 38792, started directly beside
  A: `auto` took B2, B2 was ended by process id (a crash), and
  `get_model_info`, `list_open_documents` and `create_part` each answered
  `solidworks_unavailable` naming 38792 and saying to restart the server,
  in 0.01 s or less. T3's file still named B2, and A, checked by T1, had no
  documents. In the first run T1 kept working on A after B exited.
- **9:** passed in 0.001 s: pinned to 15400 once B had exited, the error said
  no SolidWorks with that process id runs and listed 26272.
- **10:** not run: every SolidWorks had its own entry.

B2's first close showed one more thing: `WM_CLOSE` closed its window, but
the process, which had never opened a document, kept running without
windows for over 7 minutes, idle and still in the ROT under both entries,
until it was ended. `auto` counted it as free and bound it. A, closed last,
exited 8 s after `WM_CLOSE`. Every scratch part was closed without saving,
and no SolidWorks or session file was left.

## What this plan settles

- How SolidWorks registers on this install: which sessions get an entry of
  their own (`SolidWorks_PID_<pid>`), by how they were started (pitfall #68),
  and that binding either entry gives a working `ISldWorks` whose
  `GetProcessID` is that session's.
- That two sessions can run at once under one 3DEXPERIENCE license.
- That two SolidWorks building at once don't slow each other much (16
  threads and 32 GB here; SolidWorks rebuilds are mostly single-threaded).
- The minimize keeper, dialog watchdog and busy check on the right window
  with two frames on screen (the unit tests use fake windows).
- `run_api_snippet` attaching to B by process id (step 2 with
  `SOLIDWORKS_MCP_ALLOW_API_SNIPPETS=1` in T2, and a snippet returning
  `app.GetProcessID()`), optional.
