# Operations

## Install (lab host, Debian or Ubuntu)

```bash
sudo useradd -m -s /bin/bash sgxlab
sudo install -d -o sgxlab -g sgxlab /srv/sgx-lab
# copy the checkout to /srv/sgx-lab/app (deploy/push.sh does this from a workstation), then:
sh /srv/sgx-lab/app/deploy/install.sh
sudo -u sgxlab ssh-keygen -t ed25519 -N '' -C sgx-lab -f /home/sgxlab/.ssh/id_ed25519
```

`install.sh` installs `age`, `python3-yaml`, `sqlite3` and ping; allows unprivileged ICMP for the service
group (the unit runs with `NoNewPrivileges`, which drops ping's capability); creates `/srv/sgx-lab/*` and
`/etc/sgx-lab`; lets the service user restart its own unit; and enables `sgx-lab.service` and the daily
job-dir cleanup timer. Then put your `lab.yaml` and inventory in `/etc/sgx-lab` and restart.

The lab host needs a leg on the boards' network (on a VM: a bridged NIC) so MAC discovery works, and about
1 GB of RAM. Job dirs and the artifact cache are on the lab host's disk; tmpfs is for the boards.

## Deploy

```bash
SGXLAB_SSH=sgxlab@<lab-host> deploy/push.sh
```

Copies the tracked files, swaps `app.new` into place, restarts the service. A job running at the restart ends
as `error` and its board is held; deploy between jobs (`lab_health` lists active ones).

## Enroll a board

The lab needs its public key in the board's `authorized_keys` (a few hundred bytes, once). From a machine the
board already accepts:

```bash
SGXLAB_SSH=sgxlab@<lab-host> SGXLAB_LOCKS=<lock dir> FORCE=1 sh bridge/enroll.sh <board> <board>.lock
```

With the lock bridge running, enrollment happens by itself during the board's first lab lease.

## Stage artifacts without a token

```bash
SGXLAB_SSH=sgxlab@<lab-host> tools/stage-artifact.sh The1TrueJoe/powervr_sgx <run id> mesa-sgx-x86_64-kit
```

Streams the artifact through the local `gh` login into the lab's cache; jobs then name the run
(`cand_run`/`base_run`, or `params.runs.<role>.<side>`).

## Existing mkdir locks: the bridge

Sites where people already share boards through a directory of mkdir locks (`<name>.lock` with an owner file,
`<name>.queue` with one line per waiter, first line a header) can keep it during the move to the lab. Set
`bridge_legacy_locks: true` and `legacy_lock:` per board, and run the bridge where the lock dir is:

```bash
SGXLAB_LOCKS=<lock dir> SGXLAB_SSH=sgxlab@<lab-host> python3 bridge/lockbridge.py
```

Every 15 s it reports which locks are held, and carries out the lab's answer: queue the lab's line, take a
lock when the lab's line is first in line, release it when the job ends. It never breaks a lock that is not
the lab's. A held lock shows up as an `external` lease, and lab jobs wait in line behind it.
`bridge/sgx-lab-bridge.plist.in` runs it as a macOS launch agent.

## A held board

`needs_attention` means a person has to look: an oops, a flash budget overrun, an unreachable board, or a
restart mid-job. Read `job_logs` (`dmesg-wedge`), check the board, then `clear_attention` with a note.
Never force a reboot after an oops; a plain reboot only when the board is healthy.
