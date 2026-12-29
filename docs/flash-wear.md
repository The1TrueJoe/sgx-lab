# Flash wear

The boards are meant to last. The rule: **tests barely touch onboard flash.** Kernels, initrds, modules,
test payloads and every result live in RAM on the board; logs and results stream off over ssh; and every job
records how many bytes it wrote to the board's flash device, against a budget the core enforces.

## What lives where

| Thing | Where |
|---|---|
| Userspace kits (base, candidate) | `/tmp/sgxlab/<job>/kit-*` on a tmpfs, checked by `prep.sh` |
| dEQP/piglit results, runner logs | the job tmpfs, tarred back to the lab (qpa files deleted on the board) |
| Board log | `$D/log` on the tmpfs, streamed to the lab every 20 s |
| RAM-boot kernel (`kexec-tmpfs`) | fetched over HTTP from the lab into a tmpfs by a one-shot hook, then kexec'd |
| Test kernel modules | the job tmpfs |
| Test rig (deqp-runner, dEQP binaries, mustpass, piglit) | installed once, read only; jobs never rewrite it |

Reading the rig would still write: with `relatime` the first read of a file in 24 hours updates its atime,
an inode write that ext4 journals. A walk over the piglit tree touched 1,113 files and wrote 3.8 MB that way.
So `lab/box/rig.sh` binds each suite's rig dirs (`root`, `folder`, `libs`, or `rig_dirs`) over themselves
with `noatime` for the job and unbinds them at cleanup. It skips a dir that is already on tmpfs or `noatime`,
or that has mounts below it, and logs what it did.

`lab/box/prep.sh` mounts a tmpfs at `/tmp/sgxlab` unless that path already is tmpfs or ramfs, and the job
stops if the work dir is on anything else.

## RAM boot without copying the kernel to flash

`lab/box/S00labboot.in` is the only file a `kexec-tmpfs` boot writes: about 1.7 KB in the init dir, charged to
the job's budget. It runs at the start of boot (before services, where a kexec is reliable), deletes itself
and syncs first, so a hang recovers to the normal boot with a power cycle. Then it mounts a tmpfs, brings the
network up with `udhcpc`, fetches the job's kernel from `http://<lab>:8545/boot/<job>/<random token>/kernel`,
checks its md5 against the one baked into the hook, tells the lab it fetched it, and kexecs it with the
board's cmdline, which carries a marker argument so the lab can tell the boots apart.

Any failure falls through to the normal boot, which the job then sees as "not the test kernel". The lab
refuses a kernel whose config lacks the board's `require_config` lines, and arms the hook only from the
normal boot. A plain reboot returns the board to its installed kernel.

The test kernel may still mount a flash root read-write, and its services write what services write; that
shows up in the job's bytes-written count. The next step down is a read-only root plus a tmpfs overlay, or
a rootfs initrd over HTTP.

## Measuring

Each job snapshots `/proc/diskstats` and, for eMMC, `/sys/block/<dev>/device/{life_time,pre_eol_info}` before
and after on the same boot, and stores `bytes_written:<partition>` per job. The harness also reads
`/proc/diskstats` on every poll, so a runaway writer is stopped mid-job, not after. `wear_report` (MCP) and the
GUI's board cards show budget, life fields, written and charged bytes per job.

The counter covers the whole device, and boards run their own services, which write too. So before a job
starts the lab samples the device's idle write rate (`idle_sample_secs`, default 60) and records
`net_est:<device>`, the bytes written minus that rate times the job's length. The sample is two halves and
the lower one counts, so a single flush does not inflate it. If the board finished a lab job, was held by a
session through its legacy lock, or booted within `idle_quiet_secs` (default 300) of the sample, the tail of
that work would pass for idle writes: the job then records `idle_note` and no net estimate, only the raw
count. The flash budget still applies to the raw count, so the estimate can only make the lab more cautious,
never less.
Each poll also appends `time,bytes` to `wear-timeline.csv` in the job dir, which shows whether writes came
in a burst (often a service flushing) or steadily with the job.

### Numbers

Measured on real jobs:

| Job | Board | Device | Bytes written | Budget | Notes |
|---|---|---|---|---|---|
| perf bench, 6 metrics x 6 interleaved rounds, 11 m 21 s | CE5300 board | eMMC | 737,280 raw; ~0 net | 64 MiB | the idle rate predicts ~740 KB for that time |
| desktop-GL piglit gate (`piglit-gl`), 18 GL 3.0/3.1 groups, 3726 cases on two kits, 25 m 30 s | CE5300 board | eMMC | 0 raw | 64 MiB | the 60 s idle sample right after another session's run read 5.3 KB/s; the job itself wrote nothing |
| desktop-GL piglit gate (`piglit-gl`), 62 cases, Xorg in a chroot, 2 m 34 s | CE5300 board | eMMC | 0 raw | 64 MiB | kits, Xorg logs, keymaps and the shader cache in tmpfs, the chroot bound `noatime` |
| userspace gate, 96 dEQP cases, rig bound `noatime`, 1 m 50 s | CE5300 board | eMMC | 57,344 raw; ~9,000 net | 64 MiB | the first job with the bind; cleanup left no mount behind |
| userspace gate, 96 dEQP + 293 piglit cases, 2 m 12 s | CE5300 board | eMMC | 339,968 raw; ~254,000 net | 64 MiB | the net is atime updates: piglit read 92 binaries for the first time in a day (`relatime`), and the timeline put the jump in the piglit step |
| userspace gate, 23 dEQP cases on two kits, 50 s | CE5300 board | eMMC | 3,796,992 raw | 64 MiB | atime updates: 1,113 files in the piglit tree got their atime in the minute the piglit step ran, and the 17 writes averaged 223 KB, which is journal commits, not file data. The rig's `noatime` bind is the fix |
| userspace gate, dEQP GLES2 + GLES3 on two kits, 2 h 56 m | CE5300 board | eMMC | 11,149,312 raw; ~0 net | 64 MiB | the board's services wrote 3.9 MB/h idle (324 KB in 5 min), about 11.4 MB over the job: the job's own writes are within that noise |
