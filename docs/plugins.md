# Plugins

Everything board-specific is a plugin. A board's inventory names one plugin per kind and its options:

```yaml
board: {plugin: kexec-tmpfs, cmdline: "...", flash_budget_bytes: 16777216}
```

The lab loads the built-ins (`lab/plugins/`), then every `*.py` in the site's `plugins_dir`
(`/etc/sgx-lab/plugins`), then Python entry points in the group `sgx_lab.plugins`. A plugin is a class:

```python
from lab.plugins import Plugin, register

@register("power", "my-relay")
class MyRelay(Plugin):
    # self.conf: the board's block for this kind, minus "plugin"; self.board: the whole board entry
    def cycle(self, reason, off_secs=12): ...
    def state(self): ...
```

`sgx-lab plugins` lists what is loaded; `sgx-lab check-inventory` instantiates every board's plugins.

## Kinds

### discovery: where is the board

`locate() -> address or None`. Built-ins: `mac-sweep` (conf `mac`, `subnet`: neighbor table, then a ping
sweep; DHCP may move boards), `static` (conf `address`).

### transport: run commands, move files

`run(cmd, timeout, input=None, check=False, retries=3, binary=False)` returning a `CompletedProcess`,
`out(cmd)`, `push(local, remote)`, `push_tar(tgz, dir)`, `pull_tar(dir, tgz)`, `alive()`, `addr(refresh)`.
Raise `BoxGone` when the board cannot be reached and `NotEnrolled` when it refuses the lab's key.
Built-ins: `ssh` (conf `user`, `port`, `legacy_rsa`). Declared, not written yet: `adb`, `serial-ssh`.

### power: switch a board off and on

`cycle(reason, off_secs)`, `state()`. Raise `PowerRefused` for anything the plugin's own config does not
allow. Built-ins: `none`, `kasa-hs1xx` (TP-Link Kasa HS100/HS110, legacy local protocol, found by alias; the
site's `plugs.yaml` must list the alias with `may_cycle: true` and `powers: <board>`). The core asks for an
automatic cycle only when the board's `policy.auto_power_cycle` is set; an explicit MCP `power_cycle` is
refused while a session or a running job holds the board.

### board: how the kernel under test gets onto the board

Attributes: `flash_budget_bytes` (per job; the core enforces it), `boots_kernels`.
Methods: `check_kernel(dir)`, `boot_test(job, dir) -> release`, `restore(job)`, `on_test_kernel(job)`,
`release_gpu(job)`, `load_modules(job, dir)`. Call `job.charge(nbytes, what)` before any deliberate flash write.

| Plugin | What |
|---|---|
| `running` | tests on the kernel the board runs now; writes nothing |
| `kexec-tmpfs` | one-shot network RAM boot: a small init hook (the only flash write, charged) deletes itself, pulls the kernel over HTTP into a tmpfs and kexecs it; a plain reboot returns to the installed kernel. Options in the class docstring: `cmdline`, `ramboot_marker`, `require_config`, `guard_arg`, `env_file`, `extra_var`, `carry_prefix`, `iface`, `initrd_file`, ... |
| `uboot-sd-oneshot` | planned: U-Boot boards running from SD |
| `ce4100-ramboot` | planned: CE4100 boxes whose firmware verifies its kernel; test kernel and initramfs from RAM |

### source: where builds come from

`fetch(side, params) -> (dir, info)` with side `base` or `cand`; `info` has `run`, `sha`, `source`. A board
has one source per role (`userspace`, `kernel`, plus any role a suite names with `source:`; that suite's kit
lands on the board as `kit-<role>-base` and `kit-<role>-cand`). Raise `NotReady` while CI is still building (the job retries)
and `Missing` when it never will.

| Plugin | What |
|---|---|
| `github-actions` | conf `repo`, `workflow`, `artifact`, `members` (what goes to the board), `branch` (base default `dev`), `deb` (a glob: take the kit from that .deb's `deb_root`, default `opt/sgx`; data only, no maintainer scripts). Finds the run for a commit, or the base branch's newest green run. Artifacts are cached by run id, so a run staged with `tools/stage-artifact.sh` works without a token on the lab host. |
| `local` | directories already under `cache_dir` |
| `release` | an asset of a public GitHub release, downloaded anonymously |

### suite: a test, parsed to a common shape

`script` (in `lab/box/`), `env(job, kits)`, `rig_check()` (paths that must exist on the board), `parse(out, kits)`.
Shapes: `cases` (gates: per-list `{kit: {test: status}}` plus reruns), `metrics` (bench:
`{metric: {kit: [values]}}`, plus `lower_better`), `plain`.

| Plugin | Shape | What |
|---|---|---|
| `deqp` | cases | mustpass lists through deqp-runner; conf `root`, `mods` |
| `deqp-direct` | cases | dEQP as one process per restart, no deqp-runner, for single-core boards: a crash restarts it on the cases not yet run (a `CRASHED` line, status `Crash`); a watcher stops the job if the GPU firmware stops and logs GPU resets. conf `root` (board dir with `deqp-<mod>` and `<list>.txt`), `mod`, `lists`, `source`, `status` (debugfs glob), `setup` (shell snippet, e.g. loading the module). Job params `lists`, `filter`, `rerun_max`, `base_scope`, `base_cache`. By default (`base_scope: fails`) a gate runs the candidate on every case and the base only on the cases the candidate did not pass, since nothing else can regress; such a list reports its fixes and base pass count as not measured (`all` runs both in full). A gate reuses the base kit's results for a list when the lab has them for the same board, kernel, dEQP build, filter and kit contents (`<cache_dir>/gate-base/`, newest 12 keys; the board checks the case list matches and the cases that differ are rerun on both kits); lists a job finishes clean are kept, also when it times out. `base_cache: false` runs the base anyway |
| `piglit` | cases | piglit-runner on EGL surfaceless; conf `root`, `folder`, `libs`, `profile` |
| `piglit-gl` | cases | desktop-GL piglit under Xorg/GLX (modesetting + glamor) in a chroot that holds piglit, Xorg and glvnd; the kit stays in the job tmpfs, bound into the chroot, and so do the chroot's keymap cache and the shader cache. conf `chroot`, `runner`, `folder`, `libs` (chroot paths), `source`, `drm_driver`, `connector`, `edid` (forces the connector on with no monitor; undone at the end), `include` (regexes), `env`, `pass_min`. Job params `env` ({NAME: value}, no spaces or shell characters) and `include` replace/merge over the conf's for one job: e.g. `{"env": {"SGX_DEBUG": "gs,hangabort", "MESA_GL_VERSION_OVERRIDE": "3.2", "MESA_GLSL_VERSION_OVERRIDE": "150"}, "include": ["^spec@glsl-1\\.50@", "^spec@arb_geometry_shader4@"]}` |
| `sgx-bench` | metrics | the kit's own perf programs |
| `glmark2` | metrics | glmark2 on the board; conf `bin`, `args` |
| `app-fps` | metrics | app scripts run on the board itself on the kit's libraries (`apps/<name>.sh`, each prints `fps <n>`). conf `apps` |
| `x-apps` | metrics | app scripts on a desktop: Xorg (modesetting + glamor) on each kit in a chroot, one app at a time, rounds alternating base and candidate. Opt-in: queue with `suites: [name]` and `apps: [...]`. conf `chroot`, `source` (a source role holding the mesa `.deb`), `drm_driver`, `connector`, `edid`, `secs` (60; job param `app_secs`), `env`, `apps` |
| `smoke` | plain | driver load/unload cycles |
| `custom` | plain | a maintainer's script |

All metric suites of a board share one interleaved `bench.sh` run, so every metric sees the same rounds.
A board's own services can take enough CPU to make frame times bimodal (about a third of a single-core
OMAP3630 board), so a board can name services to stop for the run, or run it `SCHED_FIFO` (`bench_quiet` in
[inventory.md](inventory.md)). The PR comment says which, as a count; a board left held after a wedge keeps
them stopped until someone runs `sh /tmp/sgxlab/<job>/quiet.sh off /tmp/sgxlab/<job>` or reboots it.

On a four-thread CE5300 board the services take about a tenth of one CPU at idle. One pair of benches there,
the same build on both sides, 6 rounds each:

| Metric | Services stopped | Services running |
|---|---|---|
| micro-fill | 483.0 (±1.2%) | 470.1 (±1.5%) |
| micro-tex | 485.3 (±2.0%) | 476.7 (±1.5%) |
| micro-verts | 250.0 (±0.6%) | 247.2 (±1.0%) |
| micro-fill-blend | 165.7 (±0.2%) | 164.3 (±0.4%) |
| micro-rows | 72.05 (±0.3%) | 71.5 (±0.4%) |
| bigscene-ms | 102.0 | 102.0 |

Stopping them moved fill and texture rates up about 2% and lowered the noise on the rest. Within one job both
kits share the same conditions, so it matters most when results from different jobs are compared.

### reporter: where results go

`pending(job_row, desc)`, `post(job_row, status, result, board)`. Public text comes from `lab/report.py`,
already scrubbed. Built-ins: `dry-run` (writes `status.json` and `comment.md` into the job dir),
`github-status` (commit status plus PR comment; needs the `github-token` secret), `none`. The job dir, the MCP
tools and the dashboard always have the full results.


## App scripts (`app-fps`, `x-apps`)

A script is `apps/<name>.sh` in the site's `apps/` dir (next to its `inventory/`), else one that ships in
`lab/box/apps/`. It runs on the board (x-apps: inside the chroot, `DISPLAY=:0`) with `KIT` (the kit under
test), `JOB` (the job dir), `SECS` (the measuring window) and prints one `fps <n>` line; the metric is
`x-<name>`. Shipped: `glmark2` (score), `stk-forward`, `stk-deferred` (SuperTuxKart 1.4, lighthouse, four
karts, three AI laps; deferred needs `app_secs` of 480 or more because it compiles shaders for ~230 s),
`firefox-webgl2` and `firefox-webgl32` (Firefox ESR kiosk on a full-window WebGL 2 page; the second sets
`MESA_GL_VERSION_OVERRIDE=3.2` so Firefox gets a desktop core 3.2 context). FPS comes from `swapcap`
(`support/swapcap.c`, built once in the chroot with `cc`, LD_PRELOADed): it counts swaps per second and the
script takes the median after the warm-up lines. A script that gets fewer than 5 samples fails the round.

## A/B bench of any two builds

`ab_bench(base, cand, box|core, rounds, secs, suites, apps)` over MCP, or
`sgx-lab ab BASE CAND [--box B] [--rounds 6] [--suites x-apps] [--apps stk-forward,firefox-webgl2]` over ssh.
`base` and `cand` are a commit SHA, a CI run id, or (base only) a branch such as `dev`. Rounds alternate
base and candidate (ABBA) in one boot; nothing is posted to GitHub. Read the result with `bench_report(job)`
or `sgx-lab report JOB`: per metric the medians, the change, the noise, the min to max over the rounds and
the verdict (a change counts beyond max(2%, 3 x noise); noise = 1.4826 x MAD).

## piglit-gl: GPU faults per test

Job param `faults: "fail"` (or `"all"`) adds a pass after the main runs: each test that did not pass (or every
test) runs alone, one runner (`--jobs 1`) per test on one Xorg, and the `powervr_sgx` job page fault, reset and
timeout lines in dmesg are counted around it. The result has `faults: {kit: {test: lines}}` (tests with none are
dropped), the gate comment lists the worst 15, and `out/piglit-gl-faults-<kit>.csv` has `test,faults,status` for
every test it ran. `faults_max` (300) caps the tests. A fault that only appears with 3 tests in parallel is not
seen alone: run the main pass with `jobs: 1` too to rule that out.
