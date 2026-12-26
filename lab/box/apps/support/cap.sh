# cap.sh (sourced by apps/cap-*.sh, in the chroot under Xorg on the kit): frame capture with swapcap.
# Env from capture.sh: JOB KIT SLOT CAPDIR (output dir) DISPLAY. Leaves in CAPDIR: still.rgba (one frame, rows
# bottom-up), clip.rgba + clip.ms (the capture window's frames and the ms between them), meta (key=value:
# w h frames fps_median fps_samples). The fps is measured before the capture starts: swapcap's readback
# slows the app, so it never counts.
. "$JOB/apps/support/lib.sh"
# cap_run W H TOTAL CAPSECS CMD...: CMD for TOTAL s; the last CAPSECS s are captured at WxH
cap_run() {
	w=$1 h=$2 total=$3 capsecs=$4; shift 4
	swapcap || exit 1
	d=$JOB/cap-$SLOT; rm -rf "$d"; mkdir -p "$d" "$CAPDIR"; chmod 777 "$d"
	SWAPCAP_DIR=$d SWAPCAP_W=$w SWAPCAP_H=$h SWAPCAP_GLADFIX=1 LD_PRELOAD=$JOB/swapcap.so "$@" > "$CAPDIR/app.out" 2>&1 &
	app=$!
	sleep $((total - capsecs))
	t_on=$(awk '{print $1}' /proc/uptime); touch "$d/on"
	sleep "$capsecs"; rm -f "$d/on"; sleep 1
	kill "$app" 2> /dev/null; pkill -P "$app" 2> /dev/null; sleep 2; kill -9 "$app" 2> /dev/null; pkill -9 -P "$app" 2> /dev/null
	fs=$((w * h * 4)); sz=$(wc -c < "$d/frames.raw" 2> /dev/null || echo 0); n=$((sz / fs))
	fps=$(awk -v t="$t_on" -v s="${CAP_SKIP:-10}" '$1 < t {k++; if (k > s) print $2}' "$d/fps.log" 2> /dev/null | sort -n |
		awk '{a[NR]=$1} END {print (NR ? a[int((NR + 1) / 2)] : 0), NR}')
	printf 'w=%s\nh=%s\nframes=%s\nfps=%s\nfps_samples=%s\n' "$w" "$h" "$n" "${fps% *}" "${fps#* }" > "$CAPDIR/meta"
	[ "$n" -ge 1 ] || { echo "$SLOT: no frames captured"; return 1; }
	dd if="$d/frames.raw" of="$CAPDIR/still.rgba" bs="$fs" skip=$((n * 2 / 3)) count=1 2> /dev/null
	keep=$n; [ "$keep" -gt "${CAP_CLIP_MAX:-40}" ] && keep=${CAP_CLIP_MAX:-40}
	dd if="$d/frames.raw" of="$CAPDIR/clip.rgba" bs="$fs" skip=$((n - keep)) count="$keep" 2> /dev/null
	echo $((capsecs * 1000 / n)) > "$CAPDIR/clip.ms"
	rm -f "$d/frames.raw"
}
