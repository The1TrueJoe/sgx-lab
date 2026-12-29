# sgx-lab

A small board lab for the [powervr_sgx](https://github.com/The1TrueJoe/powervr_sgx) driver: it tests pull
requests on real PowerVR SGX hardware and reports back to GitHub, so maintenance does not depend on someone
remembering to run the boards by hand.

- **gate**: dEQP (and piglit) on the base branch and the PR head, same boot, same board; the cases that
  differ rerun twice per side, so a pass→fail is reported only when it is stable.
- **bench**: interleaved base/candidate rounds (ABBA), medians with a noise estimate, a regression only past
  max(2%, 3× the noise).
- **smoke**: driver load/unload cycles with dmesg checks.
- **custom**: a maintainer's script in the board's RAM work dir.

Results land as a commit status per core (`lab/sgx545-gate`, `lab/sgx545-perf`, ...) and one short PR comment
that names only the core and the SoC.

## Status per core

| Core | Board | Gate | Perf | Notes |
|---|---|---|---|---|
| SGX545 | CE5300 boards | in bring-up | in bring-up | userspace gates first; kernel gates via one-shot RAM boot (experimental) |
| SGX530 | OMAP3630 board | planned | planned | runs from SD; NAND never written |
| SGX535 | CE4100 board | planned | planned | boots its test kernel from RAM; NAND never written |

A core goes live (its labels start queueing jobs) once it has run end to end; see `live_cores` in
[docs/github.md](docs/github.md).

## How it fits together

```
  GitHub (labels, CI artifacts)                    maintainers / Claude sessions
          │  REST polling, no webhooks                      │  MCP over ssh
          ▼                                                 ▼
  ┌───────────────────────── lab host (a small Linux VM) ─────────────────────────┐
  │ poller → queue (SQLite) → scheduler → per-board lease → job thread            │
  │                                                     │                         │
  │  plugins: discovery · transport · power · board · source · suite · reporter   │
  │  core policy: flash budget · oops = stop · host-pause-safe deadlines          │
  └─────────────────────────────────────────────────────┼─────────────────────────┘
                                                        │ ssh, HTTP (RAM-boot payloads)
                                         boards: work dir in tmpfs, logs streamed off
```

- The lab host never runs PR code. Jobs fetch CI artifacts as data and run them on the boards.
- The core knows nothing board-specific: everything about a board is a plugin chosen in the site's
  inventory ([docs/plugins.md](docs/plugins.md)).
- Site data (addresses, hostnames, board names, plugs) lives in local config on the lab host, never in this
  repo ([docs/inventory.md](docs/inventory.md)).
- Boards are for the long term: tests run from RAM and every job records the bytes it wrote to flash
  ([docs/flash-wear.md](docs/flash-wear.md)).

## Add your board

1. Copy the closest file from [inventory/example](inventory/example) to your inventory dir
   (`/etc/sgx-lab/inventory/<name>.yaml`) and set its discovery (MAC and subnet), transport, power, board
   plugin, sources and suites.
2. If no built-in plugin fits (a new boot path, console or power switch), write one: a class with
   `@register(kind, name)` in `/etc/sgx-lab/plugins/<name>.py` or in a package with an `sgx_lab.plugins`
   entry point. [docs/plugins.md](docs/plugins.md) has the interface per kind.
3. `sgx-lab check-inventory` loads every board and its plugins; `sgx-lab find <name>` locates it.
4. Enroll the lab's ssh key on the board ([docs/operations.md](docs/operations.md)), queue a smoke job,
   then a gate with local kits.
5. Send a PR for a plugin that others can use.

## Docs

- [Architecture](docs/architecture.md): queue, leases, jobs, policies the core enforces
- [Plugins](docs/plugins.md) and [inventory schema](docs/inventory.md)
- [Flash wear](docs/flash-wear.md)
- [GitHub integration](docs/github.md): labels, statuses, who can trigger a run
- [Credentials](docs/credentials.md): the encrypted store and what to create
- [Web GUI](docs/gui.md): boards, usage timeline, queue, SSH keys, terminal
- [MCP server](docs/mcp.md) and [operations](docs/operations.md)

## License

MIT, see [LICENSE](LICENSE). Security reports: [SECURITY.md](SECURITY.md).
