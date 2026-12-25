#!/bin/sh
# smoke.sh JOBDIR: N load/unload cycles of the module set in $D/mod (or the loaded one), dmesg checked each time.
# Env: CYCLES MODDIR FWDIR FWNAME.
D=$1; . "$D/env"; . "$D/common.sh"
B0=$(bad)
echo "== smoke start $(date -u +%T) $(uname -r) $(rs)"
grep -q '^powervr_sgx ' /proc/modules || [ -n "$MODDIR" ] || { echo "powervr_sgx is built in or absent: cycles skipped"; CYCLES=0; }
[ -n "$FWDIR" ] && echo "$FWDIR" > /sys/module/firmware_class/parameters/path
i=1
while [ $i -le "${CYCLES:-5}" ]; do
	rmmod powervr_sgx 2>/dev/null
	if [ -n "$MODDIR" ]; then
		for m in drm_exec drm_gpuvm gpu-sched drm_shmem_helper; do
			[ -f "$MODDIR/$m.ko" ] && ! grep -q "^$(echo $m | tr - _) " /proc/modules && insmod "$MODDIR/$m.ko"
		done
		insmod "$MODDIR/powervr_sgx.ko" ${FWNAME:+firmware=$FWNAME} || { echo "cycle $i: insmod failed"; exit 1; }
	else
		modprobe powervr_sgx || { echo "cycle $i: modprobe failed"; exit 1; }
	fi
	sleep 2
	ls /dev/dri/ | tr '\n' ' '; echo
	echo "cycle $i: $(rs)"
	[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; dmesg > "$D/out/dmesg-oops.txt"; exit 70; }
	i=$((i + 1))
done
dmesg | grep -i powervr_sgx | tail -20 > "$D/out/dmesg-sgx.txt"
echo "== smoke end $(date -u +%T) $(rs)"
