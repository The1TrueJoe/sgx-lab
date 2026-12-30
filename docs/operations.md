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

Copies the tracked files, swaps `app.new` into place, restarts the service. push.sh refuses while a job runs (`FORCE=1` overrides; `sgx-lab drain on` first stops new jobs starting). A job running at the restart ends
as `error` and its board is held; when it was running its suite (not booting a kernel) the service also stops the job's script on the board, removes its work dir and releases the board if dmesg has no oops, else it stays held. Deploy between jobs (`lab_health` lists active ones). `NO_RESTART=1` copies the files without the restart, for a change only the CLI or the MCP uses (each call
runs the new code); the service keeps what it loaded.

unattended-upgrades/needrestart may restart sgx-lab on any morning with upgrades; the lab recovers orphaned jobs on startup (see above).

## Enroll a board

The lab needs its public key in the board's `authorized_keys` (a few hundred bytes, once). Take a lease on
the board, then from a machine the board already accepts:

```bash
SGXLAB_SSH=sgxlab@<lab-host> sh tools/enroll.sh <board> <lease id>
```

`FORCE=1` skips the lease check when the board's owner says so. A job on a board without the key waits up
to 15 minutes for it, then fails.

## Stage artifacts without a token

```bash
SGXLAB_SSH=sgxlab@<lab-host> tools/stage-artifact.sh The1TrueJoe/powervr_sgx <run id> mesa-sgx-x86_64-kit
```

Streams the artifact through the local `gh` login into the lab's cache; jobs then name the run
(`cand_run`/`base_run`, or `params.runs.<role>.<side>`).

## Board leases

The lab owns every board's lock. Lab jobs and sessions wait in one first-come line per board; a session takes
a board with `acquire_board` (MCP) or `sgx-lab lease acquire` over ssh ([boards.md](boards.md)). A session's
lease expires on its TTL unless renewed, except on a board in `needs_attention`, which stays held until a
person clears it.

## A held board

`needs_attention` means a person has to look: an oops, a flash budget overrun, an unreachable board, or a
restart mid-job. Read `job_logs` (`dmesg-wedge`), check the board, then `clear_attention` with a note.
Never force a reboot after an oops; a plain reboot only when the board is healthy.
