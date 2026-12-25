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

Reading the rig still costs a little: with `relatime` the first read of a file in 24 hours updates its atime,
which is an inode write. That is a few hundred KB for a suite's first run of the day. A `noatime` bind mount
of the rig for the job's length would remove it.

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
dashboard show budget, life fields, written and charged bytes per job.

The counter covers the whole device, and boards run their own services, which write too. So before a job
starts the lab samples the device's idle write rate (`idle_sample_secs`, default 60) and records
`net_est:<device>`, the bytes written minus that rate times the job's length. The flash budget still applies
to the raw count, so the estimate can only make the lab more cautious, never less.
Each poll also appends `time,bytes` to `wear-timeline.csv` in the job dir, which shows whether writes came
in a burst (often a service flushing) or steadily with the job.

### Numbers

Measured on real jobs:

| Job | Board | Device | Bytes written | Budget | Notes |
|---|---|---|---|---|---|
| perf bench, 6 metrics x 6 interleaved rounds, 11 m 21 s | CE5300 board | eMMC | 737,280 raw; ~0 net | 64 MiB | the idle rate predicts ~740 KB for that time |
| userspace gate, 96 dEQP + 293 piglit cases, 2 m 12 s | CE5300 board | eMMC | 339,968 raw; ~254,000 net | 64 MiB | the net is atime updates: piglit read 92 binaries for the first time in a day (`relatime`), and the timeline put the jump in the piglit step |
| userspace gate, 23 dEQP cases on two kits, 50 s | CE5300 board | eMMC | 3,796,992 raw | 64 MiB | far above the idle average (~54 KB for 50 s), not yet attributed: the board has no per-task I/O accounting; the timeline CSV is there to catch the next one |
| userspace gate, dEQP GLES2 + GLES3 on two kits, 2 h 56 m | CE5300 board | eMMC | 11,149,312 raw; ~0 net | 64 MiB | the board's services wrote 3.9 MB/h idle (324 KB in 5 min), about 11.4 MB over the job: the job's own writes are within that noise |
