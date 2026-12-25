# firefox.sh [ENV...] (sourced by firefox-*.sh): Firefox ESR in kiosk mode on a full-window WebGL 2 page;
# a fresh profile in the job tmpfs (first-run prompts and telemetry off); any stale instance killed first.
. "$JOB/apps/support/lib.sh"
ffk() { kill -9 $(pidof firefox-esr) $(pidof crashhelper) 2>/dev/null; true; }
ffk; rm -rf "$JOB/ffp"; mkdir -p "$JOB/ffp"; cp "$S/user.js" "$JOB/ffp/user.js"
export MOZ_CRASHREPORTER_DISABLE=1
for e in "$@"; do export "$e"; done
fps_run "${SECS:-60}" 15 firefox-esr --kiosk --profile "$JOB/ffp" "file://$S/webgl2.html"; rc=$?
ffk; exit $rc
