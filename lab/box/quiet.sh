#!/bin/sh
# quiet.sh on JOBDIR CHRT SVC...: stop the board's own services for a bench (init.d names without the Snn
#   prefix); CHRT > 0 also caps RT tasks at 95% of the CPU so a SCHED_FIFO bench cannot starve the board.
# quiet.sh off JOBDIR: start what "on" stopped, in reverse, and put the RT cap back. RAM-only state in JOBDIR.
# Lines: "stopped S", "missing S", "failed S", "rt OLD NEW", "started S".
op=$1 D=$2
case "$D" in /tmp/sgxlab/?*) ;; *) echo "quiet: $D is not a lab job dir"; exit 2 ;; esac
RT=/proc/sys/kernel/sched_rt_runtime_us
if [ "$op" = on ]; then
	c=$3; shift 3
	for s in "$@"; do
		f=$(ls /etc/init.d/S[0-9][0-9]"$s" 2>/dev/null | head -1)
		[ -x "$f" ] || { echo "missing $s"; continue; }
		if "$f" stop > /dev/null 2>&1; then echo "$f" >> "$D/quiet.stopped"; echo "stopped $s"; else echo "failed $s"; fi
	done
	if [ "${c:-0}" -gt 0 ] && [ -w $RT ]; then
		o=$(cat $RT) p=$(cat /proc/sys/kernel/sched_rt_period_us)
		if [ "$o" -lt 0 ] || [ "$o" -ge "$p" ]; then
			echo "$o" > "$D/quiet.rt"; echo $((p * 95 / 100)) > $RT; echo "rt $o $(cat $RT)"
		fi
	fi
	exit 0
fi
[ "$op" = off ] || { echo "usage: quiet.sh on|off JOBDIR ..."; exit 2; }
[ -f "$D/quiet.rt" ] && cat "$D/quiet.rt" > $RT && rm -f "$D/quiet.rt"
[ -f "$D/quiet.stopped" ] || exit 0
for f in $(sed -n '1!G;h;$p' "$D/quiet.stopped"); do
	"$f" start > /dev/null 2>&1 && echo "started ${f##*/S[0-9][0-9]}" || echo "failed start ${f##*/}"
done
rm -f "$D/quiet.stopped"
