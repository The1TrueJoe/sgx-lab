#!/bin/sh
# piglit.sh JOBDIR: piglit profile on base and candidate kits (same boot) via piglit-runner, then the
# tests that differ rerun twice on each kit. Env: KITS PROFILE FILTER JOBS PIGLIT TIMEOUT RERUN_MAX.
D=$1; . "$D/env"; . "$D/common.sh"
B0=$(bad)
echo "== start $(date -u +%T) $(uname -r) $(rs)"
run() { # run KIT TAG [include-regex-file]
	inc="-t ${FILTER:-.}"
	[ -n "$3" ] && inc=$(sed 's/.*/-t &/' "$3" | tr '\n' ' ')
	cd "$PIGLIT" && env LD_LIBRARY_PATH="$D/kit-$1/lib" EGL_PLATFORM=surfaceless PIGLIT_PLATFORM=surfaceless_egl \
	  ./piglit-runner run --piglit-folder "$PIGLIT" --profile "$PROFILE" --output "$D/out/piglit-$2" \
	  --jobs "${JOBS:-3}" --timeout "${TIMEOUT:-60}" $inc > "$D/out/runner-piglit-$2.log" 2>&1
}
for k in $KITS; do
	run $k $k; echo "== piglit $k rc=$? $(date -u +%T) $(rs)"
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
done
set -- $KITS
[ $# -lt 2 ] && exit 0
awk -F, 'NR == FNR { b[$1] = $2; next } { c[$1] = $2 }
	END { for (t in b) if (b[t] != c[t]) print t; for (t in c) if (!(t in b)) print t }' \
	"$D/out/piglit-$1/results.csv" "$D/out/piglit-$2/results.csv" | sort > "$D/out/piglit-diff.txt"
n=$(wc -l < "$D/out/piglit-diff.txt"); echo "== piglit: $n tests differ"
if [ "$n" -gt 0 ] && [ "$n" -le "${RERUN_MAX:-200}" ]; then
	sed 's/[][\.*^$()+?{}|]/\\&/g; s/.*/^&$/' "$D/out/piglit-diff.txt" > "$D/out/piglit-diff.re"
	for r in 1 2; do for k in $KITS; do run $k "$k-r$r" "$D/out/piglit-diff.re"; done; done
fi
echo "== end $(date -u +%T) $(rs)"
