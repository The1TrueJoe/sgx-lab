#!/bin/sh
# rig.sh on JOBDIR DIR... | off JOBDIR: bind each rig DIR over itself noatime for the job, so the first
# read of the day leaves no atime writes on flash. Skips dirs already on tmpfs or noatime, and dirs with
# mounts below them (a plain bind would hide those). "off" undoes only what "on" recorded.
cmd=$1 D=$2
shift 2
case $D in /tmp/sgxlab/*) ;; *) echo "refusing $D"; exit 2 ;; esac
fsof() { awk -v d="$1" 'index(d"/", $2"/") == 1 && length($2) >= l { l = length($2); t = $3 " " $4 } END { print t }' /proc/mounts; }
case $cmd in
on)
	for r in "$@"; do
		[ -d "$r" ] || { echo "$r: missing"; continue; }
		fs=$(fsof "$r"); t=${fs%% *}; o=${fs#* }
		case "$t ,$o," in tmpfs*|ramfs*|*,noatime,*) echo "$r: already $t without atime writes"; continue ;; esac
		if awk -v d="$r/" 'index($2, d) == 1 { f = 1 } END { exit !f }' /proc/mounts; then
			echo "$r: has mounts below, left alone"; continue
		fi
		if ! mount -o bind "$r" "$r"; then echo "$r: bind failed"; continue; fi
		if mount -o remount,bind,noatime "$r"; then
			echo "$r" >> "$D/rigbinds"; echo "$r: noatime"
		else
			umount "$r"; echo "$r: remount failed, unbound"
		fi
	done ;;
off)
	[ -f "$D/rigbinds" ] || exit 0
	while read -r r; do
		umount "$r" 2>/dev/null || umount -l "$r"
		echo "$r: unbound"
	done < "$D/rigbinds"
	rm -f "$D/rigbinds" ;;
*) echo "usage: rig.sh on|off JOBDIR [DIR...]"; exit 2 ;;
esac
