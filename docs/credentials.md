# Credentials

## The store

One [age](https://age-encryption.org) file per secret in `secrets_dir` (`/srv/sgx-lab/secrets`, mode 0700,
service user only), encrypted to the lab's identity (`~/.config/sgx-lab/age-identity.txt`, mode 0600).
No secret is in git, in `lab.yaml`, in job logs, or in MCP output; `sgx-lab secret check NAME` says only
whether a value is there and how long it is.

This keeps secrets off disk in plaintext and out of repo and image backups that lack the identity file.
Anyone with a shell as the service user can still use them: the same trust as the service itself.

The lab's owner types every value; nobody else (and no automation) handles one:

```bash
ssh -t <service-user>@<lab-host> /srv/sgx-lab/app/bin/sgx-lab secret set NAME
```

The value is read without echo and goes straight into `age`.

## What to add

### `github-token` (for the `github-status` reporter and the poller)

A fine-grained personal access token, owned by an account with write access to the repos:

- Repository access: only the repositories the lab reads or reports to (powervr_sgx, plus any repo a board's
  source plugin reads, such as a kernel repo).
- Permissions: Actions: Read (runs, artifacts); Commit statuses: Read and write; Pull requests: Read and write
  (the comment); Issues: Read and write (who applied a label, removing a consumed approval label);
  Contents: Read; Metadata: Read.
- Expiration: 90 days. GitHub sends the expiry with every API reply, and the lab keeps it:
  `token_warn_days` (default 14) before it, `lab_health` and the GUI show a warning and the event log
  gets one warn line a day. `github_token_expires: YYYY-MM-DD` in lab.yaml covers the time before the first
  API call. To rotate, make a new token with the same settings and run `sgx-lab secret set github-token`.

Until it exists, run with `reporter: dry-run`: the lab writes what it would post into each job dir, and
fetches artifacts that a maintainer staged (`tools/stage-artifact.sh`) or that public releases provide.

### `gui-password` (optional, for the web GUI)

The GUI login is admin/admin until this is set (`sgx-lab secret set gui-password`; the user name is `gui_user`
in lab.yaml). See [gui.md](gui.md).

### `http-token` (optional)

Any long random string, accepted as `Authorization: Bearer <token>` on the GUI's API.

### Board access: keys, no passwords

The lab logs in to boards with its own key (`~/.ssh/id_ed25519` of the service user). It is added once per
board ([operations.md](operations.md)); the code has no password path. If a board ever has to be reached by
password, store it as `box/<name>/root`.
