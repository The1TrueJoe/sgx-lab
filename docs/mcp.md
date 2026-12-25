# MCP server

`sgx-lab mcp` speaks MCP (JSON-RPC 2.0, newline-delimited, protocol versions 2025-06-18, 2025-03-26,
2024-11-05) on stdio. Clients start it over ssh, so the only way in is an ssh key the service user accepts:

```bash
claude mcp add sgx-lab -- ssh -o BatchMode=yes <service-user>@<lab-host> /srv/sgx-lab/app/bin/sgx-lab mcp
```

| Tool | Does |
|---|---|
| `list_boxes` | boards: core, SoC, address, health, lease, plugins, suites, sources |
| `box_status` | one board: live check, policy, flash budget, hazards, recent events |
| `queue_job` | gate, bench, smoke or custom; `pr`, `cand_sha` or `cand_run` vs `base_branch` or `base_sha`/`base_run`; `params` |
| `job_status`, `list_jobs` | job state, phase, builds, result, events |
| `job_logs` | `which=lab|board|dmesg|events|files` or a path under the job dir |
| `cancel_job` | stop a queued or running job (the board script is killed) |
| `acquire_board` | take a board for a session: `box`, `holder` (the session's name), `purpose`, `ttl_min`, `wait_s`; returns a lease id, or who holds it and your place in line |
| `renew_board`, `release_board` | extend a lease; give the board back, or with `attention=<what happened>` leave it held for a person |
| `my_leases` | sessions' leases and places in line (one holder or all) |
| `power_cycle` | explicit power cycle through the board's power plugin (refused while a job runs, and while a session holds the board unless `lease` is its own) |
| `clear_attention` | after a person checked a held board: mark it ok and drop the dead job's lease |
| `wear_report` | flash budget, eMMC life fields, bytes written and charged per job |
| `results_diff` | gate details by class, or two jobs' candidate results side by side |
| `lab_health` | service heartbeat, poller, reporter, token expiry, plugins, session leases, active jobs |

Poll job status every few minutes, not in a tight loop: gates take hours. Every lease call is also a CLI
subcommand (`sgx-lab lease acquire|renew|release|list`), for clients without the MCP ([boards.md](boards.md)).

`ab_bench` queues an A/B bench of any two CI builds (SHA, run id, or a base branch) in one boot; `bench_report` reads a finished bench as a table with medians, change, spread and verdict. See docs/plugins.md.
