#!/bin/sh
# push.sh: copy this checkout (tracked files) to the lab VM and restart the service if it runs.
# NO_RESTART=1: files only, for changes the CLI and MCP pick up per call (the service keeps its loaded code).
set -eu
cd "$(dirname "$0")/.."
LAB=${SGXLAB_SSH:?set SGXLAB_SSH to user@lab-host}
# A restart ends every running job and holds its board: refuse while one runs (FORCE=1 overrides; NO_RESTART=1 is safe).
if [ "${NO_RESTART:-}" != 1 ] && [ "${FORCE:-}" != 1 ]; then
  st=$(ssh "$LAB" '/srv/sgx-lab/app/bin/sgx-lab drain status 2>&1' || true)
  case $st in
    *" 0 job(s) running"*) ;;
    *) echo "not deploying: $st"; echo "run 'sgx-lab drain on', wait until no job runs, deploy, 'sgx-lab drain off' (FORCE=1 to override)"; exit 1 ;;
  esac
fi
git ls-files -z | COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata --null -T - -czf - | ssh "$LAB" 'mkdir -p /srv/sgx-lab/app.new && tar xzf - -C /srv/sgx-lab/app.new &&
  rm -rf /srv/sgx-lab/app.old && { [ -d /srv/sgx-lab/app ] && mv /srv/sgx-lab/app /srv/sgx-lab/app.old || true; } &&
  mv /srv/sgx-lab/app.new /srv/sgx-lab/app && echo deployed $(date -u +%FT%TZ)'
[ "${NO_RESTART:-}" = 1 ] && { echo "service not restarted"; exit 0; }
ssh "$LAB" 'systemctl is-active --quiet sgx-lab && sudo -n systemctl restart sgx-lab 2>/dev/null; systemctl is-active sgx-lab || true'
