#!/bin/sh
# glmark2 --fullscreen under X; its score is the metric (printed as "fps").
. "$JOB/apps/support/lib.sh"
s=$(timeout "${SECS:-300}" glmark2 --fullscreen 2>&1 | tee "$JOB/out/$APP.out" | grep -a 'glmark2 Score' | grep -o '[0-9][0-9]*' | tail -1)
[ -n "$s" ] && echo "fps $s"
