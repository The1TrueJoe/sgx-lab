#!/bin/sh
# reap.sh JOBDIR: stop all a job started: its process group, every process rooted in its chroot (env ROOT) or
# working in JOBDIR, and whoever still holds /tmp/gpu.lock; then check the lock is free. Reads no state but
# JOBDIR/pid and JOBDIR/env, so it works on a dir the lab no longer has. Prints "reap: ..." lines; exit 4 if
# the lock is still held.
D=$1
R=$(sed -n "s/^ROOT='\{0,1\}\([^']*\)'\{0,1\}\$/\1/p" "$D/env" 2> /dev/null | head -1)
holders() { for p in /proc/[0-9]*; do ls -l "$p/fd" 2> /dev/null | grep -q -- '-> /tmp/gpu.lock$' && echo "${p#/proc/}"; done; }
under() {
	for p in /proc/[0-9]*; do
		n=${p#/proc/}; [ "$n" = $$ ] && continue
		c=$(readlink "$p/cwd" 2> /dev/null); r=$(readlink "$p/root" 2> /dev/null)
		case $c in "$D"|"$D"/*) echo "$n"; continue ;; esac
		[ -n "$R" ] && [ "$R" != / ] && [ "$r" = "$R" ] && echo "$n"
	done
}
desc() { echo "pid $1 ($(tr '\0' ' ' < /proc/$1/cmdline 2> /dev/null | cut -c1-70))"; }
sig() {
	[ -r "$D/pid" ] && kill "-$1" "-$(cat "$D/pid")" 2> /dev/null
	for n in $(under) $(holders); do [ "$n" = $$ ] || kill "-$1" "$n" 2> /dev/null; done
}
for n in $(under) $(holders); do echo "reap: stopping $(desc "$n")"; done
sig TERM; sleep 3; sig KILL
i=0; while [ $i -lt 5 ] && [ -n "$(holders)" ]; do sleep 1; i=$((i + 1)); done
h=$(holders)
if [ -n "$h" ]; then
	for n in $h; do echo "reap: GPU lock still held by $(desc "$n")"; done; exit 4
fi
echo "reap: GPU lock free"
