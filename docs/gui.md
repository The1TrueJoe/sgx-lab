# Web GUI

The lab serves a browser GUI on its HTTP port (`http_port`, default 8545): `http://<lab-host>:8545/`. It is
LAN only: the same `http_allow` subnets that gate the RAM-boot payloads gate the GUI, and nothing here is meant
to be reachable from the internet.

Pages:

- **Boards.** One card per board: photo, core, SoC, status (`idle`, `leased`, `running`, `needs_attention`),
  the lease holder and the job on it, who is in line, the last job boot, and a Terminal button.
- **Usage.** Per board, a stacked column per UTC day (job time, lease time, idle) and a table of busy % (today,
  7 days, the window), jobs per day and mean queue wait. Click a day for a 24 h timeline per board with every
  job and lease as a bar.
- **Queue.** Queued, running and recent jobs with phase, PR link and verdict; click a row for its events.
  Cancel uses the code path of `sgx-lab cancel`.
- **Terminal.** An xterm.js terminal over a WebSocket: ssh to a board with the lab's key, or a shell on the
  lab host.
- **SSH keys.** The public keys in the service user's `authorized_keys`, add and remove, and the lab's own
  public key (the one boards authorize). Private keys are never read or shown.

## Login

A cookie session (`sgxlab_session`, HttpOnly, SameSite=Strict, 12 h, held in memory: a restart signs everyone
out). The default is **admin / admin**, on the grounds that the lab is LAN only. To change it:

- the password: `sgx-lab secret set gui-password` (checked first), or `gui_password` in `lab.yaml`;
- the user name: `gui_user` in `lab.yaml`.

Five wrong passwords from one address lock that address out for a minute. The `http-token` secret still works
as `Authorization: Bearer <token>` on the API.

Every POST and DELETE, and the terminal WebSocket, must carry an `Origin` header equal to the request's
`Host`; POST bodies must be `application/json`. Another web page cannot drive the API or the terminal.

## Terminal rules

- A board terminal first takes a normal interactive lease (holder `web terminal <user>@<address> #xxxx`,
  30 minutes, renewed every 5 minutes while the tab is open) and releases it when the terminal closes. If a
  job or session holds the board, or others are first in line, the terminal does not open and keeps no place
  in line.
- A board marked `needs_attention` opens only after an explicit confirm in the page. The board is already held
  (nothing else is granted on it), so no second lease is taken. A needs_attention board whose job is still
  running never opens.
- At most four terminals at a time. Service restarts close them and release their leases.
- The lab host shell runs as the service user inside the unit's sandbox (read-only system, `NoNewPrivileges`).

## Audit trail

The `events` table records `web GUI login` (and failures), `web terminal opened/closed`, a confirmed
needs_attention terminal, `cancel requested from the web GUI` and every authorized-key add or remove, each with
the user and address.

## Usage numbers

Derived from existing tables, nothing is logged for it:

- job time: `jobs.started` to `jobs.finished` on the job's board;
- lease time: interactive leases paired from the `lease L... to ...` and `released/expired` events (a lease
  still held counts to now; one that was never closed counts for its first TTL);
- idle: elapsed time (to now for today) minus both;
- queue wait: `started - created` for jobs that started that day.

Days are UTC. History starts at whatever the events table still holds.

## Photos

A board's inventory file may name a photo (`photo: board-a.jpg`). Files live in the site's photos directory
(`photos_dir` in `lab.yaml`, default `/etc/sgx-lab/photos`), never in this repo. Without one the card shows
the SoC name.

Cards also show the newest eMMC life field and the bytes the last jobs wrote ([flash-wear.md](flash-wear.md)).

## SSH key management and the sandbox

The unit makes the system read-only except `ReadWritePaths`. Adding or removing authorized keys needs the
service user's ssh directory writable, so `deploy/sgx-lab.service` lists `/home/sgxlab/.ssh`. Until the unit
is reinstalled (`sudo install -m 644 deploy/sgx-lab.service /etc/systemd/system/ && sudo systemctl
daemon-reload && sudo systemctl restart sgx-lab`), the page lists keys read-only and says so. The key file path
is `authorized_keys` in `lab.yaml` (default `~/.ssh/authorized_keys`). The last remaining key cannot be
removed, so the page cannot lock everyone out. Only plain `type base64 comment` lines are accepted: no key
options.

The lab's own board key is shown read-only. Enrolling it on a board stays `tools/enroll.sh`
([operations.md](operations.md)).

## Static files

`lab/web/` holds the page (plain HTML, CSS and JavaScript, no build). `lab/web/vendor/` carries
[xterm.js](https://github.com/xtermjs/xterm.js) 5.5.0 and its fit addon 0.10.0 (MIT, licence file alongside).
The WebSocket is a small stdlib implementation (`lab/ws.py`); the server adds no dependency.
