#!/bin/sh
# start.sh JOBDIR SCRIPT: run SCRIPT detached under /tmp/gpu.lock; status/log/pid in JOBDIR (tmpfs).
D=$1 S=$2
cd "$D" || exit 2
echo starting > "$D/status"
setsid sh -c "echo \$\$ > '$D/pid'; flock -n /tmp/gpu.lock sh '$S' '$D'; echo \"done \$?\" > '$D/status'" > "$D/log" 2>&1 < /dev/null &
sleep 1; cat "$D/status"
