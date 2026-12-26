#!/bin/sh
# webgl2 slot: Firefox ESR kiosk on the WebGL 2 page, 1280x720
. "$JOB/apps/support/lib.sh"
ffk() { kill -9 $(pidof firefox-esr) $(pidof crashhelper) 2>/dev/null; true; }
ffk; rm -rf "$JOB/ffp"; mkdir -p "$JOB/ffp"; cp "$S/user.js" "$JOB/ffp/user.js"
export MOZ_CRASHREPORTER_DISABLE=1 CAP_SKIP=10
. "$JOB/apps/support/cap.sh"
cap_run 1280 720 45 6 firefox-esr --kiosk --profile "$JOB/ffp" "file://$S/webgl2.html"; rc=$?
ffk; exit $rc
