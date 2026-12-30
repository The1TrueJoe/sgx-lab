# Architecture

## Pieces

| Module | Does |
|---|---|
| `lab/service.py` | the service: scheduler tick every 5 s, job threads, poller thread, HTTP server |
| `lab/db.py` | SQLite (WAL): jobs, leases, board health, events, wear samples, GitHub bookkeeping |
| `lab/leases.py` | one exclusive lease per board, one first-come line per board shared by jobs and sessions, session TTLs |
| `lab/jobs/` | the harness (`base.py`) and the job types: gate, bench, smoke, custom |
| `lab/plugins/` | every board-specific behavior, by kind (see [plugins.md](plugins.md)) |
| `lab/compare.py`, `lab/stats.py` | case classification and noise-aware metric comparison |
| `lab/report.py` | public text: status descriptions and the PR comment, scrubbed |
| `lab/poller.py` | reads PR labels from the GitHub REST API |
| `lab/mcp.py` | MCP server on stdio, started over ssh |
| `lab/httpd.py` | RAM-boot payloads for running jobs, and the web GUI ([gui.md](gui.md)); LAN only |
| `lab/webapi.py`, `lab/terminal.py`, `lab/sshkeys.py`, `lab/ws.py`, `lab/web/` | the GUI's data, terminal, key management, WebSocket and static files |
| `lab/box/` | the shell scripts that run on boards (busybox-safe) |

## A job's life

`queued` → `resolving` (artifacts fetched and packed on the lab host; retried every 5 min while CI is still
building) → `waiting-box` (in line for a lease on a board that can run it) → `running` → `done`, `failed`,
`error` or `cancelled`.

On a board, a job works in `/tmp/sgxlab/<job>`: `prep.sh` refuses to continue unless that path is tmpfs or
ramfs. The board script runs detached under `flock /tmp/gpu.lock`; the lab polls every 20 s, streams the log,
watches dmesg for oopses and `/proc/diskstats` for flash writes, and pulls `out/` back as a tarball at the end.

A held lock does not fail silently: `start.sh` ends the job with `done 75` and the log names the holder
(`GPU lock held by pid N (cmd)`). `prep.sh` frees a lock a process of an earlier job still holds, since the job has
the board's lease. Cancel, a timeout, an oops and a restart's reclaim run `reap.sh`: it stops the job's process
group, every process rooted in its chroot or working in its dir, and any holder of the lock, then checks the lock
is free (a reclaim that finds it still held keeps the board).

## Policies the core enforces

These hold whatever a plugin does:

- **Oops means stop.** A new oops, BUG or GPF in dmesg kills the run, captures dmesg, and marks the board
  `needs_attention`, which keeps its lease until a person clears it (`clear_attention`). No forced reboot,
  no sysrq. An unreachable board is power-cycled only if its inventory sets `policy.auto_power_cycle` and
  its power plugin allows it.
- **Flash budget.** Each board plugin declares `flash_budget_bytes` per job. Plugins charge their own
  deliberate writes before making them (`job.charge()`); the harness adds the bytes the storage device
  wrote during the job, and stops the job and holds the board when the sum passes the budget.
- **Host pauses.** The lab host may be a VM that is saved and resumed at any time. Deadlines use the
  monotonic clock and extend by any gap where wall time jumped; leases live in the database and are never
  dropped on a pause; after a pause the harness re-locates the board and checks it before going on.
- **Restarts.** A job that was running when the service restarted ends as `error` and its board is held for a
  look, because the lab cannot know what state the board was left in.

## Trust

- PR artifacts are data on the lab host and code on the boards. The lab never builds or runs PR code itself,
  and the lab host must not be a self-hosted runner for a public repo.
- Fork PRs need a maintainer's approval label per head commit ([github.md](github.md)).
- The MCP server is reachable only over ssh with a key; the HTTP server answers only the `http_allow`
  subnets, serves boot payloads only to running jobs (random token per boot), and the GUI only behind its
  login (default admin/admin, [gui.md](gui.md)), with Origin checks on POSTs and the terminal.
- Custom scripts come from MCP or the CLI, never from a PR.
