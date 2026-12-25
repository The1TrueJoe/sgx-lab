# sgx-lab box-side helpers (sourced). Everything a job writes goes under $D, a tmpfs. Never write flash.
# busybox has no timeout: PID-tracked watchdog that does not orphan its sleep.
to() { s=$1; shift; "$@" & p=$!; sleep $s > /dev/null 2>&1 3>&- 4>&- 5>&- 9>&- & q=$!; (while kill -0 $p 2>/dev/null; do kill -0 $q 2>/dev/null || { kill -9 $p; break; }; sleep 1; done) > /dev/null 2>&1 3>&- 4>&- 5>&- 9>&- & w=$!; wait $p; tr_=$?; kill $q 2>/dev/null; wait $w 2>/dev/null; return $tr_; }
bad() { dmesg | grep -ciE 'Oops|BUG:|general protection|Call Trace'; }
rs() { echo "$(dmesg | grep -c 'job timed out') timeouts, $(dmesg | grep -ci 'page fault') faults, $(dmesg | grep -c 'started again') restarts, $(bad) oopses"; }
