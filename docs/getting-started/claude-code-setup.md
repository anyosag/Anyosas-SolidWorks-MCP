# Claude Code MCP Setup

This guide shows complete beginners how to connect Claude Code to the SolidWorks MCP server.

## What This Means

If you have never used Claude Code before, here is the simple version:

- Claude Code is a coding tool that runs in the terminal.
- MCP lets Claude Code connect to external tool servers.
- The SolidWorks MCP server gives Claude Code access to SolidWorks-related tools.

Once this is configured, Claude Code can discover and use the SolidWorks tools exposed by this project.

## Before You Start

Make sure these items are already done:

- You installed Claude Code.
- You can run the `claude` command in a terminal.
- You installed this project and its dependencies.
- If you want real SolidWorks automation, SolidWorks is installed on Windows.

If you have not done that yet, start with the [Installation Guide](installation.md).

## Choose the Setup That Matches You

| Your setup | What it is for | Recommended MCP type |
| --- | --- | --- |
| Windows only | Real SolidWorks automation on one machine | `stdio` |
| Linux / WSL only | Mock-mode development and testing | `stdio` |
| Linux / WSL client + Windows host | Real SolidWorks on Windows, Claude Code on Linux/WSL | `http` |

## Step 1: Open a Terminal in This Project

Claude Code project-scoped MCP servers are easiest for beginners because the configuration can live in the project itself.

1. Open a terminal.
2. Change into this repository folder.
3. Confirm the `claude` command works.

```bash
claude --version
```

!!! info "Screenshot to add"
    Capture the terminal showing the repository path and a successful `claude --version` command.
    Include:
    - The current working directory
    - The command that was run
    - The version output

## Step 2: Add the SolidWorks MCP Server

### Option A: Windows only (recommended)

Use this when Claude Code, the MCP server, and SolidWorks all run on the same Windows machine.

With [uv](https://docs.astral.sh/uv/) installed:

```powershell
uvx solidworks-mcp-python setup --client claude-code
```

Setup runs `claude mcp add --scope user solidworks`, with `uvx` by its full path. If `claude` isn't on your PATH, it prints that command for you to run. By hand, it is:

```powershell
claude mcp add --scope user solidworks -- uvx solidworks-mcp-python
```

Open SolidWorks before starting a Claude Code session, then run `/mcp` to check that `solidworks` is connected.

### Option B: Linux / WSL only

Use this for mock-mode development, docs, and tests.

```bash
claude mcp add --transport stdio --scope project solidworks -- make run
```

This path does not control the real SolidWorks desktop app.

### Option C: Linux / WSL client + Windows host

1. Start the MCP server on the Windows host:

```powershell
.\.venv\Scripts\python.exe -m solidworks_mcp.server --mode remote --host 0.0.0.0 --port 8000
```

1. On the Linux / WSL side, add the remote server:

```bash
claude mcp add --transport http --scope project solidworks http://YOUR-WINDOWS-IP:8000
```

Replace `YOUR-WINDOWS-IP` with the actual IP address of the Windows machine.

!!! info "Screenshot to add"
    Capture the terminal right after `claude mcp add ...` succeeds.
    Include:
    - The exact add command that was used
    - The server name `solidworks`
    - The success message from Claude Code

## Step 3: Verify the Server Was Added

Run:

```bash
claude mcp list
```

You should see `solidworks` in the list.

You can also inspect the server details:

```bash
claude mcp get solidworks
```

If you used `--scope project`, Claude Code may also create or update a `.mcp.json` file in the project root.

!!! info "Screenshot to add"
    Capture the output of `claude mcp list`.
    Include:
    - The server name
    - The transport type (`stdio` or `http`)
    - Any status information shown by Claude Code

## Step 4: Check the Server Inside Claude Code

Start Claude Code in the project:

```bash
claude
```

Then type:

```text
/mcp
```

This opens the MCP server list inside Claude Code.

Look for `solidworks` and confirm it is available.

!!! info "Screenshot to add"
    Capture the `/mcp` screen in Claude Code.
    Include:
    - The `solidworks` server name
    - Its status
    - Any available actions such as authenticate, refresh, or remove

## Step 5: Try a Safe Beginner Prompt

Start with a simple prompt that does not change anything:

- `List the SolidWorks tools currently available from MCP.`
- `Explain what the SolidWorks MCP server can do for a beginner.`
- `Show me the drawing-related tools from the SolidWorks server.`

If you are on a real Windows SolidWorks setup, you can then try:

- `Create a new part and explain each step before using any tool.`
- `Create a simple hole tutorial workflow and describe what happened.`

## Step 6: Understand Where Claude Code Saves MCP Config

Claude Code can save MCP servers in different places:

- `--scope local`: private to you for this project
- `--scope project`: shared in the repository through `.mcp.json`
- `--scope user`: available across projects for your user account

For beginners, `--scope project` is the easiest to understand because the config stays with the project.

## Optional: Pick Up Server Updates Without Restarting Claude

Add `--hot-reload` to the server's arguments, for example
`solidworks-mcp.exe --year 2026 --hot-reload`, or set
`SOLIDWORKS_MCP_HOT_RELOAD=1` in the server's `env` (older versions ignore
the setting, where they would refuse the flag). Claude then talks to a small
relay that runs the server as a child process. When the server's files
change (after a `git pull`, merge or checkout in the folder the package is
installed from), the relay waits until no call is running, starts the new
server, and stops the old one. Then it tells Claude the tool list changed, so
new and changed tools show up in the same conversation.

- Open SolidWorks documents stay open. The server's own session memory, such
  as which document it was working on, starts fresh. Groups turned on with
  `enable_tool_groups` are turned on again.
- A new server that fails to start is dropped, and the old one keeps
  running. Its error goes to the server log.
- The `reload_mcp_server` tool does the same on demand.
- A call with no reply or progress for 15 minutes is treated as stuck: a
  SolidWorks call that never returns blocks the server, so it can't answer.
  The relay answers that call, and any other call still waiting, with an
  `operation_stuck` error, then kills the server and starts a new one, so
  Claude gets an error instead of waiting half an hour. Documents stay open
  in SolidWorks.
- `SOLIDWORKS_MCP_HANG_SECONDS` in the server's `env` sets that limit (900
  by default; `0` turns the watchdog off). Keep it above your longest silent
  call: a large `save_assembly` has taken almost 10 minutes.
- `SOLIDWORKS_MCP_HOT_RELOAD_WATCH=0` stops the file watching, so only the
  tool reloads.
- The relay's own code (`relay.py`) is the only change that still needs a
  Claude restart.

## Which Version Is a Session's Server Running?

The server reports its release version plus the git commit of the checkout
it runs from, for example `1.7.0+737.gb4d6d1f`: release `1.7.0`, commit
`b4d6d1f`, the 737th commit in its history. Every merge to `main` adds
commits, so the number grows with each merge and nobody edits a version by
hand. `.dirty` at the end means the package's files differ from that commit
(uncommitted edits in `src/solidworks_mcp`). An installed copy with no git
checkout reports the release version alone, and one where git isn't on the
`PATH` leaves out the number (`1.7.0+gb4d6d1f`).

Three places show it:

- **Ask Claude** "which SolidWorks MCP version is running?". It calls the
  `server_info` tool (always listed; it needs no SolidWorks), which returns
  the `version`, `commit`, `branch`, `dirty`, `commit_date`, `commits`,
  `started_at`, `python`, `pid` and `path` of the server now running. When the
  checkout has moved to another commit since the server started, it adds
  `checkout_head`, the commit a reload or restart would run.
- **The server log** has one line at each start, for example
  `Starting SolidWorks MCP Server 1.7.0+737.gb4d6d1f (main, 2026-12-15T21:53:51-05:00) from C:\...\SolidworksMCP-python`.
  With hot reload, the relay adds `reloaded; version ...` after each reload,
  and the `reload_mcp_server` reply ends with `It now runs version ...`.
- **The MCP handshake** (`serverInfo.version` in the `initialize` reply).
  A client reads it once, when it connects, so after a hot reload it still
  shows the first server's version; `server_info` shows the current one.

To compare with the checkout, run `git -C <checkout> log -1 --oneline` there:
the short commit id is the one after `.g`. With hot reload, the server
restarts only when files under `src/solidworks_mcp` change, so after a merge
that changed only docs or tests it still reports the earlier commit, whose
server code is the same (`server_info` gives the new one as `checkout_head`).

The release version itself (`1.7.0`) changes only for a release, in
`pyproject.toml` and `server.json`: `python src/utils/bump_version.py 1.8.0`
sets both.

## Troubleshooting

### `claude` command is not found

Claude Code is not installed correctly or is not on your `PATH` yet.

### Tools return blank images or simulated data

The server is running in **mock mode** — `--real` is missing from the args.
Remove and re-add the server with the corrected command from Option A above,
or edit `.mcp.json` directly to add `"--real", "--year", "2026"` after the
`.ps1` path, then restart Claude Code.

### The MCP server was added, but it does not start

Common causes:

- The `.venv` environment is missing or incomplete.
- The project dependencies are not installed.
- SolidWorks is not open (required when `--real` is set).
- `make` is not installed on Linux / WSL.
- The Windows host server is not actually running for the HTTP setup.

### Claude Code cannot reach the Windows host

Check these items:

- The Windows machine is running the remote MCP server.
- The Windows firewall allows the chosen port.
- You used the correct Windows IP address.
- You did not leave `localhost` in the command when Claude Code is running on a different machine.

### I want to remove the server and try again

Use:

```bash
claude mcp remove solidworks
```

Or let setup do it: `uvx solidworks-mcp-python setup --client claude-code --remove`. Then re-run the correct `claude mcp add ...` command, or setup.

## Optional: What the Project `.mcp.json` File Looks Like

If you use `--scope project`, Claude Code creates a `.mcp.json` file in the
repository root. Setup uses user scope instead, so the server is available
in every folder. Don't keep both: the tools would load twice. A `stdio`
example for real SolidWorks automation:

```json
{
  "mcpServers": {
    "solidworks": {
      "command": "C:\\path\\to\\SolidworksMCP-python\\.venv\\Scripts\\solidworks-mcp.exe",
      "args": []
    }
  }
}
```

Add `"--mock"` to `args` for simulated data without SolidWorks.

A typical remote HTTP example looks like this:

```json
{
  "mcpServers": {
    "solidworks": {
      "type": "http",
      "url": "http://YOUR-WINDOWS-IP:8000"
    }
  }
}
```

## Good Next Steps

- If you have not already done it, set up [VS Code MCP](vscode-mcp-setup.md) too.
- Use the [Quick Start](quickstart.md) guide for beginner-friendly examples.
- Use [Platform and Connectivity](../user-guide/platform-connectivity.md) if your editor and SolidWorks are on different machines.
