#!/bin/sh
# piglit.sh JOBDIR: piglit profile on base and candidate kits (same boot) via piglit-runner, then the
# tests that differ rerun twice on each kit. Env: KITS PROFILE FILTER JOBS PIGLIT PIGLIT_FOLDER PIGLIT_LIBS
# TIMEOUT RERUN_MAX.
D=$1; . "$D/env"; . "$D/common.sh"
B0=$(bad)
echo "== start $(date -u +%T) $(uname -r) $(rs)"
run() { # run KIT TAG [include-regex-file]
	kit_use kit-$1 || return 1
	inc="-t ${FILTER:-.}"
	[ -n "$3" ] && inc=$(sed 's/.*/-t &/' "$3" | tr '\n' ' ')
	PF=${PIGLIT_FOLDER:-$PIGLIT}
	cd "$PIGLIT" && env LD_LIBRARY_PATH="$D/kit-$1/lib:$PF/lib${PIGLIT_LIBS:+:$PIGLIT_LIBS}" EGL_PLATFORM=surfaceless \
	  PIGLIT_PLATFORM=surfaceless_egl ./piglit-runner run --piglit-folder "$PF" --profile "$PROFILE" --output "$D/out/piglit-$2" \
	  --jobs "${JOBS:-3}" --timeout "${TIMEOUT:-60}" $inc > "$D/out/runner-piglit-$2.log" 2>&1
}
for k in $KITS; do
	run $k $k; echo "== piglit $k rc=$? $(date -u +%T) $(rs)"
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
done
set -- $KITS
for k in $KITS; do [ -f "$D/out/piglit-$k/results.csv" ] || { echo "== piglit $k: no results.csv"; exit 3; }; done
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
