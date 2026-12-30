#!/bin/sh
# prep.sh JOBDIR: make JOBDIR a fresh tmpfs (refuses if it would land on flash). Prints the fs type.
D=$1
case $D in /tmp/sgxlab/*) ;; *) echo "refusing $D"; exit 2 ;; esac
mkdir -p /tmp/sgxlab
fst=$(awk -v d=/tmp/sgxlab 'index(d"/", $2"/") == 1 && length($2) >= l { l = length($2); t = $3 } END { print t }' /proc/mounts)
if [ "$fst" != tmpfs ] && [ "$fst" != ramfs ]; then
	mount -t tmpfs -o size=50%,mode=0755 tmpfs /tmp/sgxlab || { echo "no tmpfs"; exit 3; }
fi
# Dirs of earlier jobs that are not running (a held or killed job's) still hold tmpfs: drop them.
for o in /tmp/sgxlab/*; do
	[ -d "$o" ] && [ "$o" != "$D" ] && ! { [ -r "$o/pid" ] && kill -0 "$(cat "$o/pid")" 2> /dev/null; } && rm -rf "$o"
done
rm -rf "$D"; mkdir -p "$D/out"
fst=$(awk -v d="$D" 'index(d"/", $2"/") == 1 && length($2) >= l { l = length($2); t = $3 } END { print t }' /proc/mounts)
echo "fs=$fst"
[ "$fst" = tmpfs ] || [ "$fst" = ramfs ] || { echo "not RAM: $fst"; exit 3; }
