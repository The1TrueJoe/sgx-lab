# Inventory

The inventory is site data and stays out of this repo. The lab reads one YAML file per board from
`inventory_dir` (default `/etc/sgx-lab/inventory`), plus `plugs.yaml` there. Settings are in `lab.yaml`
(`/etc/sgx-lab/lab.yaml` or `$SGXLAB_CONFIG`). Examples: [inventory/example](../inventory/example).

## A board

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | the local name; used in the lab, never in public text |
| `core` | yes | `sgx530`, `sgx535`, `sgx545`, ... |
| `soc` | yes | `CE5300`, `OMAP3630`, ... |
| `public_name` | yes | how public text names the board: "a CE5300 board" |
| `photo` | no | file name in the site's `photos_dir` shown on the GUI card ([gui.md](gui.md)) |
| `discovery` | yes | plugin and options ([plugins.md](plugins.md)) |
| `transport` | no | default `{plugin: ssh}` |
| `power` | no | default `{plugin: none}` |
| `board` | no | default `{plugin: running}`; includes `flash_budget_bytes` |
| `sources` | for gate/bench | `{userspace: {...}, kernel: {...}}`, plus roles that suites name with `source:` |
| `suites` | for jobs | `{<suite>: {options}}`; the key is the plugin name unless `plugin:` is given. A suite's `root`, `folder` and `libs` are bound `noatime` for each job; `rig_dirs: [...]` lists other dirs instead |
| `storage` | no | `device` (whose writes are counted, e.g. `mmcblk0`), `never_write` (documentation for people) |
| `idle_sample_secs` | no | seconds the lab samples the device's write rate before a job starts, as two halves keeping the lower (default 60; 0 skips) |
| `idle_quiet_secs` | no | a board busy or booted this recently before the sample gets no net estimate (default 300) |
| `bench_quiet` | no | for bench jobs: `mode` `stop` (default), `chrt` or `both`; `stop: [...]` init.d service names without the `Snn` prefix, stopped before the idle sample and started again after the job (also after a failed or cancelled one); `chrt_prio` (default 10, 1-49) runs the bench `SCHED_FIFO`, with RT tasks capped at 95% of the CPU for the job if the board had no cap. The result's `quiet` records what was done. A job's `quiet: false` or `quiet_mode` overrides it |
| `small_ram` | no | `true`/`false` overrides the automatic check (MemTotal under `small_ram_kb`, default 1048576 kB in lab.yaml). A small-RAM board extracts one kit at a time, so base and candidate are never extracted together, and streams each from the lab (an HTTP server for the job's length, on the lab's address toward the board) into `tar`, so no tarball sits in its tmpfs; if the board cannot reach the lab, or the job param `stream_kits` is false, the tarballs go to its tmpfs instead |
| `policy` | no | `auto_power_cycle`, `unattended_reboot`, `unattended_ramboot` (all default false), `max_job_hours`, `power_off_secs` |
| `legacy_lock` | no | a lock name the board had in an older scheme: only added to the public-text scrubber's words |
| `hazards` | no | free text shown in `box_status` |

## plugs.yaml

```yaml
plugs:
  <alias>: {powers: <board name>, may_cycle: true, subnet: <cidr>}
  <alias>: {powers: <anything>, may_cycle: false, note: never switch}
```

A power plugin switches a plug only when it is listed with `may_cycle: true` and `powers:` the board asking.

## lab.yaml

See [inventory/example/lab.yaml](../inventory/example/lab.yaml) and `lab/config.py` for every key. The ones a
site always sets: `inventory_dir`, `repo`, `maintainers`, `allow_authors`, `live_cores`, `reporter`,
`http_allow`, `private_words` (words that must never reach public text: house names, host names, project
names; every board's `name` and `legacy_lock` are added automatically).
