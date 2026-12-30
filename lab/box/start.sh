#!/bin/sh
# start.sh JOBDIR SCRIPT: run SCRIPT detached under /tmp/gpu.lock; status/log/pid in JOBDIR (tmpfs). A held lock
# ends the job at once (status "done 75") with who holds it in the log.
D=$1 S=$2
cd "$D" || exit 2
echo starting > "$D/status"
cat > "$D/launch.sh" << 'EOT'
D=$1 S=$2
echo $$ > "$D/pid"
flock -n /tmp/gpu.lock sh -c 'echo ok > "$1/locked"; exec sh "$2" "$1"' sh "$D" "$S"
r=$?
if [ ! -e "$D/locked" ]; then
	for p in /proc/[0-9]*; do
		ls -l "$p/fd" 2> /dev/null | grep -q -- '-> /tmp/gpu.lock$' &&
			echo "GPU lock held by pid ${p#/proc/} ($(tr '\0' ' ' < "$p/cmdline" 2> /dev/null | cut -c1-70))"
	done
	r=75
fi
echo "done $r" > "$D/status"
EOT
setsid sh "$D/launch.sh" "$D" "$S" > "$D/log" 2>&1 < /dev/null &
sleep 1; cat "$D/status"
