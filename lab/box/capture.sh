#!/bin/sh
# capture.sh JOBDIR: stills and a clip of real apps on the candidate kit, one Xorg per slot, read back from the
# GPU by swapcap (apps/cap-<slot>.sh). Env: KITS(cand) XKITDIR SLOTS ROOT DRM_DRIVER CONNECTOR EDID EXTRA_ENV.
# Per slot: out/cap/<slot>/{still.rgba,clip.rgba,clip.ms,meta,health}. health = GPU faults during the slot
# (the lab publishes nothing from a slot that has any).
D=$1; . "$D/env"; . "$D/common.sh"; . "$D/xrun.sh"
B0=$(bad); trap 'xcleanup; exit 143' TERM INT
echo "== start $(date -u +%T) $(uname -r) $(rs)"
xsetup || exit 3
for slot in $SLOTS; do
	[ -f "$D/apps/cap-$slot.sh" ] || { echo "no capture script for $slot"; continue; }
	o=$D/out/cap/$slot; mkdir -p "$o"
	t0=$(dmesg | grep -c 'job timed out'); f0=$(dmesg | grep -ci 'page fault'); r0=$(dmesg | grep -ci 'resetting')
	xstart "$XKITDIR" cand "$slot" || { xcleanup; exit 3; }
	# shellcheck disable=SC2086
	to 400 chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib" DISPLAY=:0 KIT="$K" JOB="$D" SLOT="$slot" CAPDIR="$o" \
		PATH=/usr/local/bin:/usr/bin:/bin $EXTRA_ENV sh "$D/apps/cap-$slot.sh" < /dev/null 2>&1 | tail -20
	xstop
	printf 'timeouts=%s\nfaults=%s\nresets=%s\n' "$(($(dmesg | grep -c 'job timed out') - t0))" \
		"$(($(dmesg | grep -ci 'page fault') - f0))" "$(($(dmesg | grep -ci 'resetting') - r0))" > "$o/health"
	echo "== $slot: $(tr '\n' ' ' < "$o/meta" 2> /dev/null) | $(tr '\n' ' ' < "$o/health")"
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; xcleanup; exit 70; }
done
xcleanup
echo "== end $(date -u +%T) $(rs)"
