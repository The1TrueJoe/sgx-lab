#!/bin/sh
# bench.sh JOBDIR: interleaved rounds, ABBA order (base cand cand base ...), one GPU user at a time.
# Lines "R<round> <kit> <metric> <value>" to $D/out/bench.txt.
# Env: KITS ROUNDS SECS PARTS (sgx-bench glmark2 app-fps) GLMARK GLMARK_ARGS APPS.
D=$1; . "$D/env"; . "$D/common.sh"
if [ "${QUIET_CHRT:-0}" -gt 0 ] && [ -z "$QUIET_IN" ]; then # bench_quiet chrt: re-run under SCHED_FIFO
	export QUIET_IN=1
	chrt -f "$QUIET_CHRT" true 2> /dev/null && exec chrt -f "$QUIET_CHRT" sh "$0" "$D"
	echo "quiet: chrt -f $QUIET_CHRT refused; normal priority"
fi
set -- $KITS; A=$1 B=$2
T0=$(dmesg | grep -c 'job timed out')
med() { sort -n | awk '{a[NR]=$1} END {if (NR) print (NR % 2) ? a[(NR + 1) / 2] : (a[NR / 2] + a[NR / 2 + 1]) / 2}'; }
has() { case " ${PARTS:-sgx-bench glmark2 app-fps} " in *" $1 "*) return 0 ;; esac; return 1; }
one() { # one ROUND KIT
	r=$1 k=$2 L="$D/kit-$k/lib" T="$D/kit-$k/tests" o="$D/out/bench.txt"
	export LD_LIBRARY_PATH=$L EGL_PLATFORM=surfaceless
	if has sgx-bench; then
		[ -x "$T/sgx_perfmicro" ] && to 120 "$T/sgx_perfmicro" -c -s "${SECS:-5}" -w 720 -h 480 |
			awk -v p="R$r $k" -F'[: ]+' '/^(fill|fill-blend|tex|verts|rows):/ {print p, "micro-" $1, $2}' >> "$o"
		[ -x "$T/sgx_es2gears" ] && (unset EGL_PLATFORM; to 120 "$T/sgx_es2gears" -p 720 480 -n 1500) |
			awk -v p="R$r $k" '/FPS/ {for (i = 1; i <= NF; i++) if ($i == "FPS") print p, "es2gears", $(i - 1)}' >> "$o"
		[ -x "$T/sgx_bigscene" ] && to 180 "$T/sgx_bigscene" 120000 8 | awk '/^frame / {n++; if (n > 1) print $3}' |
			med | sed "s/^/R$r $k bigscene-ms /" >> "$o"
	fi
	if has glmark2 && [ -n "$GLMARK" ] && command -v "$GLMARK" >/dev/null 2>&1; then
		to 600 "$GLMARK" ${GLMARK_ARGS:---off-screen -s 720x480} 2>&1 | awk -v p="R$r $k" '/glmark2 Score/ {print p, "glmark2", $NF}' >> "$o"
	fi
	has app-fps && for app in $APPS; do [ -x "$D/apps/$app" ] && to 300 sh "$D/apps/$app" "$L" | awk -v p="R$r $k" '/^fps / {print p, "app-'"$app"'", $2}' >> "$o"; done
	unset LD_LIBRARY_PATH EGL_PLATFORM
}
echo "== bench start $(date -u +%T) $(uname -r) $(rs)"
: > "$D/out/bench.txt"
[ -n "$QUIET_IN" ] && echo "fifo $QUIET_CHRT" > "$D/out/quiet.txt"
r=1
while [ $r -le "${ROUNDS:-5}" ]; do
	if [ $((r % 2)) = 1 ]; then one $r $A; one $r $B; else one $r $B; one $r $A; fi
	echo "== round $r done $(date -u +%T) $(rs)"
	[ "$(bad)" -gt 0 ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
	r=$((r + 1))
done
echo "timeouts $(($(dmesg | grep -c 'job timed out') - T0))"
echo "== bench end $(date -u +%T) $(rs)"
