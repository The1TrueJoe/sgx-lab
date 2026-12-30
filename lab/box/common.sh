# sgx-lab box-side helpers (sourced). Everything a job writes goes under $D, a tmpfs. Never write flash.
# busybox has no timeout: PID-tracked watchdog that does not orphan its sleep.
to() { s=$1; shift; "$@" & p=$!; sleep $s > /dev/null 2>&1 3>&- 4>&- 5>&- 9>&- & q=$!; (while kill -0 $p 2>/dev/null; do kill -0 $q 2>/dev/null || { kill -9 $p; break; }; sleep 1; done) > /dev/null 2>&1 3>&- 4>&- 5>&- 9>&- & w=$!; wait $p; tr_=$?; kill $q 2>/dev/null; wait $w 2>/dev/null; return $tr_; }
# kit_use DIRNAME: with KIT_SERIAL (small-RAM boards) one extracted kit of a family (kit-base|kit-cand,
# kit-<role>-base|cand) is kept at a time. The tarball comes from the lab (KIT_URL, streamed into tar, nothing
# stored) or, without it, from $D/<name>.tgz in tmpfs.
kit_use() {
	[ -n "$KIT_SERIAL" ] || return 0; [ -d "$D/$1" ] && return 0
	f=${1%-base}; f=${f%-cand}; rm -rf "$D/$f-base" "$D/$f-cand"
	if [ -n "$KIT_URL" ]; then
		( set -o pipefail; wget -qO- "$KIT_URL/$1.tgz" | gzip -dc | tar xf - -C "$D" )
	else
		gzip -dc "$D/$1.tgz" | tar xf - -C "$D"
	fi || { rm -rf "$D/$1"; echo "== kit $1: unpack failed"; return 1; }
}
bad() { dmesg | grep -cE 'Oops|BUG:|Unable to handle|Kernel panic|WARNING:.*powervr_sgx'; }
rs() { echo "$(dmesg | grep -c 'job timed out') timeouts, $(dmesg | grep -ci 'page fault') faults, $(dmesg | grep -c 'started again') restarts, $(bad) oopses"; }
