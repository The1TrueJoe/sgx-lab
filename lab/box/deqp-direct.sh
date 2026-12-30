#!/bin/sh
# deqp-direct.sh JOBDIR: dEQP run in one process per restart (no deqp-runner; for the small single-core boards),
# base then candidate in one boot, then the cases that differ rerun twice on each. A process that dies is
# restarted on the cases it had not run (marked CRASHED in the raw log). A watcher stops the job when the GPU
# firmware stops and counts GPU resets. Env: KITS KITDIR ROOT MOD LISTS FILTER SETUP STATUS RERUN_MAX MAX_RESTARTS BASE_CACHE BASE_SCOPE (fails: base only where the candidate did not pass).
D=$1; . "$D/env"; . "$D/common.sh"
B0=$(bad) O=$D/out T=$D/tmp
mkdir -p "$T"
echo "== start $(date -u +%T) $(uname -r) $(rs)"
for k in $KITS; do echo "kit $k: $(cat "$D/$KITDIR$k/HEAD" 2> /dev/null)"; done
st() { for f in $STATUS; do [ -r "$f" ] && { head -1 "$f"; return; }; done; }
resets() { st | sed -n 's/.*resets: \([0-9]*\).*/\1/p'; }
if [ -n "$SETUP" ]; then
	sh -c "$SETUP" > "$O/setup.log" 2>&1 || { echo "STOP: setup failed"; tail -5 "$O/setup.log"; exit 3; }
	echo "== setup ok"
fi
if [ -n "$STATUS" ]; then
	st | grep -q "firmware running: 1" || { echo "STOP: GPU firmware not running"; st; exit 3; }
	(	last=$(resets); n=0
		while [ ! -e "$T/stop" ]; do
			sleep 2; now=$(resets)
			if [ "$now" != "$last" ]; then
				n=$((n + 1)); cp "$T/run.txt" "$O/reset-$n-run.txt" 2> /dev/null; dmesg | tail -20 > "$O/reset-$n-dmesg.txt"
				echo "reset $n: $(grep '^Test case' "$T/run.txt" 2> /dev/null | tail -1)" >> "$O/watch.txt"; last=$now
			fi
			st | grep -q "firmware running: 1" || { sleep 10; st | grep -q "firmware running: 1"; } || {
				echo "FIRMWARE STOPPED" >> "$O/watch.txt"; touch "$T/stop" "$T/fw"
				for p in $(ps | grep -E "deqp-direct|deqp-$MOD" | grep -v grep | awk '{print $1}'); do [ "$p" != "$$" ] && kill "$p"; done
			}
		done ) > /dev/null 2>&1 3>&- 4>&- 5>&- 9>&- &
	W=$!
fi
fin() { touch "$T/stop"; [ -n "${W:-}" ] && wait $W 2> /dev/null; echo "== end $(date -u +%T) $(rs)"; exit "$1"; }
# dq KIT CASEFILE TAG: results in out/<TAG>/results.csv
dq() {
	k=$1 cases=$2 tag=$3; raw=$O/raw-$tag.txt
	kit_use "$KITDIR$k" || return 1
	cp "$cases" "$T/left.txt"; : > "$raw"; n=0
	while [ -s "$T/left.txt" ] && [ $n -lt "${MAX_RESTARTS:-600}" ] && [ ! -e "$T/stop" ]; do
		n=$((n + 1))
		( cd "$ROOT" && env SGX_HT_WARN_EACH=1 LD_LIBRARY_PATH="$D/$KITDIR$k/lib" "./deqp-$MOD" --deqp-caselist-file="$T/left.txt" \
			--deqp-log-filename=/dev/null --deqp-surface-type=pbuffer --deqp-surface-width=256 --deqp-surface-height=256 \
			--deqp-gl-config-name=rgba8888d24s8ms0 --deqp-visibility=hidden --deqp-log-images=disable \
			--deqp-log-shader-sources=disable --deqp-watchdog=enable > "$T/run.txt" 2>&1 ) 3>&- 4>&- 5>&- 9>&-
		rc=$?
		cat "$T/run.txt" >> "$raw"
		grep -q '^DONE!' "$T/run.txt" && ! grep -q 'ABORTED' "$T/run.txt" && break
		last=$(grep "^Test case '" "$T/run.txt" | tail -1 | sed "s/^Test case '\(.*\)'\.\.$/\1/")
		[ -n "$last" ] || break
		echo "CRASHED $last rc $rc" >> "$raw"
		grep "^Test case '" "$T/run.txt" | sed "s/^Test case '\(.*\)'\.\.$/\1/" > "$T/done.txt"
		grep -vxFf "$T/done.txt" "$T/left.txt" > "$T/next.txt"; mv "$T/next.txt" "$T/left.txt"
		[ "$(bad)" -gt "$B0" ] && break
	done
	mkdir -p "$O/$tag"
	awk -v q="'" '/^Test case / { s = $0; sub("^Test case " q, "", s); sub(q "\\.\\.$", "", s); name = s; next }
	     /^  (Pass|Fail|NotSupported|QualityWarning|CompatibilityWarning|InternalError|ResourceError|Timeout|Crash)/ {
		r = $1; if (r == "QualityWarning" || r == "CompatibilityWarning") r = "Pass"
		if (name != "") print name "," r; name = ""; next }
	     /^CRASHED / { print $2 ",Crash" }' "$raw" > "$O/$tag/results.csv"
	echo "== $tag: $(wc -l < "$O/$tag/results.csv") results, $n process(es), crashes $(grep -c '^CRASHED' "$raw"), $(rs)"
}
# cached LIST: the base run of a list from BASE_CACHE/<list>-base.csv, if it covers exactly this case list
cached() {
	f=$BASE_CACHE/$1-base.csv; [ -n "$BASE_CACHE" ] && [ -r "$f" ] || return 1
	cut -d, -f1 "$f" | sort > "$T/c.txt"; sort "$O/$1-cases.txt" > "$T/l.txt"; cmp -s "$T/c.txt" "$T/l.txt" || return 1
	mkdir -p "$O/$1-base"; cp "$f" "$O/$1-base/results.csv"; echo "== $1-base: $(wc -l < "$f") results (cached)"
}
check() {
	[ -e "$T/fw" ] && { echo "STOP: GPU firmware stopped"; fin 3; }
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$O/dmesg-oops.txt"; fin 70; }
}
for lst in $LISTS; do
	[ -r "$ROOT/$lst.txt" ] || { echo "STOP: no case list $ROOT/$lst.txt"; fin 3; }
	grep -hE "${FILTER:-.}" "$ROOT/$lst.txt" > "$O/$lst-cases.txt"
	echo "== $lst: $(wc -l < "$O/$lst-cases.txt") cases"
	full=1 hit=0
	[ "$KITS" = "base cand" ] && cached "$lst" && hit=1
	if [ "$KITS" = "base cand" ] && [ "$BASE_SCOPE" = fails ] && [ $hit = 0 ]; then
		# candidate in full, the base only where the candidate did not pass: nothing else can regress
		dq cand "$O/$lst-cases.txt" "$lst-cand"; check
		awk -F, '$2 == "Pass" { print $1 }' "$O/$lst-cand/results.csv" | sort > "$T/pass.txt"
		grep -vxFf "$T/pass.txt" "$O/$lst-cases.txt" > "$O/$lst-notpass.txt"
		echo "== $lst: base on the $(wc -l < "$O/$lst-notpass.txt") cases the candidate did not pass"
		echo fails > "$O/$lst-scope.txt"; full=0
		if [ -s "$O/$lst-notpass.txt" ]; then dq base "$O/$lst-notpass.txt" "$lst-base"; check
		else mkdir -p "$O/$lst-base"; : > "$O/$lst-base/results.csv"; fi
	else
		for k in $KITS; do [ "$k" = base ] && [ $hit = 1 ] && continue; dq "$k" "$O/$lst-cases.txt" "$lst-$k"; check; done
	fi
	set -- $KITS
	[ $# -lt 2 ] && continue
	awk -F, -v full=$full 'NR == FNR { b[$1] = $2; next } { c[$1] = $2 }
		END { for (t in b) if (b[t] != c[t]) print t; if (full) for (t in c) if (!(t in b)) print t }' \
		"$O/$lst-$1/results.csv" "$O/$lst-$2/results.csv" | sort > "$O/$lst-diff.txt"
	n=$(wc -l < "$O/$lst-diff.txt"); echo "== $lst: $n cases differ"
	if [ "$n" -gt 0 ] && [ "$n" -le "${RERUN_MAX:-500}" ]; then
		for r in 1 2; do for k in $KITS; do dq "$k" "$O/$lst-diff.txt" "$lst-$k-r$r"; check; done; done
	fi
done
fin 0
