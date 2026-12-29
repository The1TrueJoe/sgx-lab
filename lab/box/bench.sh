#!/bin/sh
# bench.sh JOBDIR: interleaved rounds, ABBA order (base cand cand base ...), one GPU user at a time.
# Lines "R<round> <kit> <metric> <value>" to $D/out/bench.txt.
# Env: KITS ROUNDS SECS PARTS (sgx-bench glmark2 app-fps x-apps) GLMARK GLMARK_ARGS APPS; x-apps: ROOT XKITDIR
# XAPPS XSECS DRM_DRIVER CONNECTOR EDID EXTRA_ENV (apps/<name>.sh run in the chroot under Xorg on each kit).
D=$1; . "$D/env"; . "$D/common.sh"
if [ "${QUIET_CHRT:-0}" -gt 0 ] && [ -z "$QUIET_IN" ]; then # bench_quiet chrt: re-run under SCHED_FIFO
	export QUIET_IN=1
	chrt -f "$QUIET_CHRT" true 2> /dev/null && exec chrt -f "$QUIET_CHRT" sh "$0" "$D"
	echo "quiet: chrt -f $QUIET_CHRT refused; normal priority"
fi
set -- $KITS; A=$1 B=${2:-}
T0=$(dmesg | grep -c 'job timed out'); B0=$(bad)
med() { sort -n | awk '{a[NR]=$1} END {if (NR) print (NR % 2) ? a[(NR + 1) / 2] : (a[NR / 2] + a[NR / 2 + 1]) / 2}'; }
has() { case " ${PARTS:-sgx-bench glmark2 app-fps} " in *" $1 "*) return 0 ;; esac; return 1; }
if has x-apps; then
	. "$D/xrun.sh"
	trap 'xcleanup; exit 143' TERM INT
	xsetup || exit 3
fi
one() { # one ROUND KIT
	kit_use "kit-$2" || return 1
	r=$1 k=$2 L="$D/kit-$k/lib" T="$D/kit-$k/tests" o="$D/out/bench.txt"
	export LD_LIBRARY_PATH=$L EGL_PLATFORM=surfaceless
	if has sgx-bench; then
		[ -x "$T/sgx_perfmicro" ] && to 120 "$T/sgx_perfmicro" -c -s "${SECS:-5}" -w 720 -h 480 |
			awk -v p="R$r $k" -F'[: ]+' '/^(fill|fill-blend|tex|verts|rows):/ {print p, "micro-" $1, $2}' >> "$o"
		[ -x "$T/sgx_es2gears" ] && (unset EGL_PLATFORM; to 120 "$T/sgx_es2gears" -p 720 480 -n 1500) |
			awk -v p="R$r $k" '/FPS/ {for (i = 1; i <= NF; i++) if ($i == "FPS") print p, "es2gears", $(i - 1)}' >> "$o"
		[ -x "$T/sgx_drawcpu" ] && to 60 "$T/sgx_drawcpu" -k 0 -s "${SECS:-5}" -p |
			awk -v p="R$r $k" '/^sgx_drawcpu/ {for (i = 1; i <= NF; i++) if ($i == "CPU") print p, "drawcpu-us", $(i + 1)}' >> "$o"
		[ -x "$T/sgx_bigscene" ] && to 180 "$T/sgx_bigscene" 120000 8 | awk '/^frame / {n++; if (n > 1) print $3}' |
			med | sed "s/^/R$r $k bigscene-ms /" >> "$o"
	fi
	if has glmark2 && [ -n "$GLMARK" ] && command -v "$GLMARK" >/dev/null 2>&1; then
		to 600 "$GLMARK" ${GLMARK_ARGS:---off-screen -s 720x480} 2>&1 | awk -v p="R$r $k" '/glmark2 Score/ {print p, "glmark2", $NF}' >> "$o"
	fi
	has app-fps && for app in $APPS; do [ -f "$D/apps/$app.sh" ] && to 300 sh "$D/apps/$app.sh" "$L" | awk -v p="R$r $k" '/^fps / {print p, "app-'"$app"'", $2}' >> "$o"; done
	unset LD_LIBRARY_PATH EGL_PLATFORM
	if has x-apps; then
		xstart "$XKITDIR" "$k" "R$r-$k" || { xcleanup; exit 3; }
		for app in $XAPPS; do
			[ -f "$D/apps/$app.sh" ] || { echo "no app script $app"; continue; }
			# shellcheck disable=SC2086
			to $((${XSECS:-60} * 4 + 120)) chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib" DISPLAY=:0 KIT="$K" JOB="$D" \
				SECS="${XSECS:-60}" APP="$app" PATH=/usr/local/bin:/usr/bin:/bin $EXTRA_ENV sh "$D/apps/$app.sh" 2>&1 < /dev/null |
				tee -a "$D/out/x-$app-$k.log" | awk -v p="R$r $k" -v a="$app" '/^fps / {print p, "x-" a, $2}' >> "$o"
		done
		xstop
	fi
}
echo "== bench start $(date -u +%T) $(uname -r) $(rs)"
: > "$D/out/bench.txt"
[ -n "$QUIET_IN" ] && echo "fifo $QUIET_CHRT" > "$D/out/quiet.txt"
r=1
while [ $r -le "${ROUNDS:-5}" ]; do
	if [ -z "$B" ]; then one $r $A
	elif [ $((r % 2)) = 1 ]; then one $r $A; one $r $B; else one $r $B; one $r $A; fi
	echo "== round $r done $(date -u +%T) $(rs)"
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
	r=$((r + 1))
done
has x-apps && xcleanup
echo "timeouts $(($(dmesg | grep -c 'job timed out') - T0))"
echo "== bench end $(date -u +%T) $(rs)"
