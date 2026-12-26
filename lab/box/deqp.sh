#!/bin/sh
# deqp.sh JOBDIR: dEQP mustpass on base and candidate kits (same boot), then the cases that differ
# rerun twice on each kit. Env from JOBDIR/env: KITS MODS FILTER JOBS DEQP TIMEOUT RERUN_MAX.
D=$1; . "$D/env"; . "$D/common.sh"
B0=$(bad)
echo "== start $(date -u +%T) $(uname -r) $(rs)"
for k in $KITS; do echo "kit $k: $(cat $D/kit-$k/HEAD 2>/dev/null)"; done
run() { # run KIT MOD CASEFILE TAG
	kit_use kit-$1 || return 1
	cd "$DEQP" && env SGX_DEBUG=hangabort LD_LIBRARY_PATH="$D/kit-$1/lib" EGL_PLATFORM=surfaceless \
	  ./deqp-runner run --deqp "./deqp-$2" --caselist "$3" --output "$D/out/$2-$4" --jobs "${JOBS:-3}" \
	  --tests-per-group 50 --timeout "${TIMEOUT:-60}" -- --deqp-surface-type=pbuffer --deqp-surface-width=256 \
	  --deqp-surface-height=256 --deqp-gl-config-name=rgba8888d24s8ms0 --deqp-visibility=hidden \
	  --deqp-archive-dir="$DEQP" > "$D/out/runner-$2-$4.log" 2>&1
	rc=$?
	rm -f "$D/out/$2-$4"/*.qpa "$D/out/$2-$4"/*/*.qpa 2>/dev/null
	return $rc
}
for m in $MODS; do
	grep -hE "${FILTER:-.}" "$DEQP/mustpass/$m-main.txt" > "$D/out/$m-cases.txt"
	echo "== $m: $(wc -l < $D/out/$m-cases.txt) cases"
	for k in $KITS; do
		run $k $m "$D/out/$m-cases.txt" $k; echo "== $m $k rc=$? $(date -u +%T) $(rs)"
		[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
	done
	set -- $KITS
	[ $# -lt 2 ] && continue
	awk -F, 'NR == FNR { b[$1] = $2; next } { c[$1] = $2 }
		END { for (t in b) if (b[t] != c[t]) print t "," b[t] "," (t in c ? c[t] : "none")
		      for (t in c) if (!(t in b)) print t ",none," c[t] }' \
		"$D/out/$m-$1/results.csv" "$D/out/$m-$2/results.csv" | sort > "$D/out/$m-diff.csv"
	n=$(wc -l < "$D/out/$m-diff.csv"); echo "== $m: $n cases differ"
	if [ "$n" -gt 0 ] && [ "$n" -le "${RERUN_MAX:-500}" ]; then
		cut -d, -f1 "$D/out/$m-diff.csv" > "$D/out/$m-diff.txt"
		for r in 1 2; do for k in $KITS; do run $k $m "$D/out/$m-diff.txt" "$k-r$r"; done; done
	fi
done
echo "== end $(date -u +%T) $(rs)"
