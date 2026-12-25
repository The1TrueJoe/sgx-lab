# lib.sh (sourced by app scripts, which run in the chroot under Xorg on a kit): swapcap frame counting.
# Env from bench.sh: KIT JOB SECS APP DISPLAY. Output contract: a line "fps <n>" on stdout.
S=$JOB/apps/support
export HOME=${HOME:-$JOB}
swapcap() {
	[ -f "$JOB/swapcap.so" ] && return 0
	cc -O2 -shared -fPIC -o "$JOB/swapcap.so" "$S/swapcap.c" -ldl -lGL -lEGL || { echo "no swapcap.so (needs cc and GL/EGL headers in the chroot)"; return 1; }
}
# fps_run SECS SKIP CMD...: CMD under swapcap for SECS; the median of its per-second fps after SKIP warm-up lines
fps_run() {
	secs=$1 skip=$2; shift 2
	swapcap || exit 1
	d=$JOB/cap-$APP; rm -rf "$d"; mkdir -p "$d"; chmod 777 "$d"
	SWAPCAP_DIR=$d SWAPCAP_GLADFIX=1 LD_PRELOAD=$JOB/swapcap.so timeout "$secs" "$@" > "$JOB/out/$APP.out" 2>&1
	cp "$d/fps.log" "$JOB/out/$APP.fps" 2>/dev/null
	n=$(awk -v s="$skip" 'NR > s' "$d/fps.log" 2>/dev/null | wc -l)
	[ "$n" -ge 5 ] || { echo "$APP: only $n samples after $skip warm-up lines"; return 1; }
	m=$(awk -v s="$skip" 'NR > s {print $2}' "$d/fps.log" | sort -n | awk '{a[NR]=$1} END {print a[int((NR + 1) / 2)]}')
	echo "samples $n"; echo "fps $m"
}
