#!/bin/sh
# piglit-gl.sh JOBDIR: desktop-GL piglit under Xorg/GLX in a chroot (ROOT) that holds piglit, Xorg and glvnd.
# Each kit stays in the job tmpfs, which is bound into the chroot; Xorg runs modesetting + glamor on it.
# Base then candidate, then the tests that differ rerun twice on each. A pass stops at 3 new GPU job
# timeouts, Xorg dying, or PASS_MIN. Env: KITS KITDIR ROOT RUNNER PIGLIT_FOLDER PIGLIT_LIBS PROFILE INCLUDE
# FILTER JOBS TIMEOUT RERUN_MAX PASS_MIN DRM_DRIVER CONNECTOR EDID EXTRA_ENV FAULTS (fail|all) FAULTS_MAX.
D=$1; . "$D/env"; . "$D/common.sh"
R=$ROOT B0=$(bad) MNT="" XP="" FORCED="" DBG=""
ismnt() { awk -v d="$1" '$2 == d { f = 1 } END { exit !f }' /proc/mounts; }
bindin() { ismnt "$2" || { mount -o bind "$1" "$2" && MNT="$2 $MNT"; }; }
nto() { dmesg | grep -c 'job timed out'; }
xstop() {
	[ -n "$XP" ] || return 0
	kill "$XP" 2>/dev/null; i=0
	while kill -0 "$XP" 2>/dev/null && [ $i -lt 20 ]; do sleep 1; i=$((i+1)); done
	kill -9 "$XP" 2>/dev/null; XP=""
}
cleanup() {
	xstop
	for m in $MNT; do umount "$m" 2>/dev/null || umount -l "$m"; done; MNT=""
	if [ -n "$FORCED" ]; then printf reset > "$E/edid_override"; printf unspecified > "$E/force"; printf detect > "$S"; FORCED=""; fi
	[ -n "$DBG" ] && umount /sys/kernel/debug; DBG=""
}
trap 'cleanup; exit 143' TERM INT
echo "== start $(date -u +%T) $(uname -r) $(rs)"
pidof Xorg > /dev/null && { echo "STOP: an Xorg is already running"; exit 3; }
C=""; for c in /sys/class/drm/card?; do readlink "$c/device/driver" | grep -q "$DRM_DRIVER" && C=${c##*/}; done
[ -n "$C" ] || { echo "STOP: no DRM card with driver $DRM_DRIVER"; exit 3; }
for d in dev proc sys tmp; do bindin /$d "$R/$d"; done
bindin /tmp/sgxlab "$R/tmp/sgxlab"
# Xorg compiles keymaps into the chroot's /var/lib/xkb: keep that off flash
[ -d "$R/var/lib/xkb" ] && ! ismnt "$R/var/lib/xkb" && mount -t tmpfs -o size=8m xkb "$R/var/lib/xkb" && MNT="$R/var/lib/xkb $MNT"
if [ -n "$EDID" ]; then
	ismnt /sys/kernel/debug || { mount -t debugfs none /sys/kernel/debug && DBG=1; }
	E=/sys/kernel/debug/dri/${C#card}/$CONNECTOR S=/sys/class/drm/$C-$CONNECTOR/status
	cat "$EDID" > "$E/edid_override" && printf on > "$E/force" && printf on > "$S" && FORCED=1
fi
mkdir -p "$D/cache"
printf 'Section "Device"\n\tIdentifier "kms"\n\tDriver "modesetting"\n\tOption "kmsdev" "/dev/dri/%s"\n\tOption "AccelMethod" "glamor"\nEndSection\n' "$C" > "$D/xorg.conf"
# xstart KIT TAG: Xorg on the kit; sets GENV (the kit's GL env) and XP
xstart() {
	kit_use "$KITDIR$1" || return 1
	K=$D/$KITDIR$1 V=mesa
	[ -e "$K/lib/libEGL_sgx.so.0" ] && V=sgx
	printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s/lib/libEGL_%s.so.0"}}\n' "$K" "$V" > "$D/egl-$1.json"
	GENV="LIBGL_DRIVERS_PATH=$K/lib/dri GBM_BACKENDS_PATH=$K/lib/gbm __EGL_VENDOR_LIBRARY_FILENAMES=$D/egl-$1.json __GLX_VENDOR_LIBRARY_NAME=$V HOME=$D XDG_CACHE_HOME=$D/cache MESA_SHADER_CACHE_DIR=$D/cache"
	rm -f /tmp/.X11-unix/X0
	# shellcheck disable=SC2086
	chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib" /usr/lib/xorg/Xorg :0 -nolisten tcp -noreset -s 0 -dpms \
		-config "$D/xorg.conf" -logfile "$D/out/Xorg-$2.log" > /dev/null 2>&1 &
	XP=$! i=0
	while ! grep -q "glamor initialized" "$D/out/Xorg-$2.log" 2>/dev/null && [ $i -lt 40 ]; do sleep 1; i=$((i+1)); done
	sleep 2
	kill -0 "$XP" 2>/dev/null && grep -q "glamor initialized" "$D/out/Xorg-$2.log" && return 0
	echo "STOP: no Xorg on $1"; tail -5 "$D/out/Xorg-$2.log"; xstop; return 1
}
# run KIT TAG [regex-file]: one pass; no file = INCLUDE (or FILTER), none of them = the whole profile
run() {
	k=$1 tag=$2 f=$3
	xstart "$k" "$tag" || return 1
	if [ -z "$f" ]; then
		f=$D/piglit-gl.inc
		if [ -n "$FILTER" ] && [ "$FILTER" != . ]; then printf '%s\n' "$FILTER" > "$f"; else printf '%s\n' "$INCLUDE" > "$f"; fi
	fi
	set --
	while IFS= read -r t; do [ -n "$t" ] && set -- "$@" --include-tests "$t"; done < "$f"
	K=$D/$KITDIR$k t0=$(nto) end=$(($(date +%s) + ${PASS_MIN:-120} * 60)) st=0
	# shellcheck disable=SC2086
	chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib${PIGLIT_LIBS:+:$PIGLIT_LIBS}:$PIGLIT_FOLDER/lib" \
		PATH="$PIGLIT_FOLDER/bin:/usr/bin:/bin" DISPLAY=:0 PIGLIT_PLATFORM=glx $EXTRA_ENV \
		"$RUNNER" run --piglit-folder "$PIGLIT_FOLDER" --profile "${PROFILE:-gpu}" --process-isolation \
		--output "$D/out/piglit-gl-$tag" --jobs "${JOBS:-3}" --timeout "${TIMEOUT:-120}" "$@" \
		< /dev/null > "$D/out/runner-piglit-gl-$tag.log" 2>&1 &
	p=$!
	while kill -0 $p 2>/dev/null; do
		sleep 5
		[ "$(nto)" -ge $((t0 + 3)) ] && { echo "STOP: 3 GPU job timeouts"; st=1; break; }
		[ "$(date +%s)" -ge $end ] && { echo "STOP: ${PASS_MIN:-120} min"; st=1; break; }
		kill -0 "$XP" 2>/dev/null || { echo "STOP: Xorg died"; st=1; break; }
		[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops"; st=1; break; }
	done
	kill -0 $p 2>/dev/null && { kill $p; sleep 5; kill -9 $p 2>/dev/null; }
	wait $p; echo "== piglit-gl $tag rc=$? $(date -u +%T) $(rs)"
	xstop
	return $st
}
nflt() { dmesg | grep -c 'powervr_sgx.*\(job page fault\|resetting\|job timed out\)'; }
# attr KIT: the GPU faults each test causes. The tests alone, one runner (-j1) per test on one Xorg, the fault
# lines in dmesg counted around it. FAULTS=fail: the tests that did not pass; all: every test (slow).
# Writes out/piglit-gl-faults-KIT.csv (test,faults,status).
attr() {
	k=$1 o=$D/out/piglit-gl-faults-$1.csv src=$D/out/piglit-gl-$1/results.csv
	if [ "$FAULTS" = all ]; then cut -d, -f1,2 "$src"; else awk -F, '$2 !~ /^(Pass|Skip|NotSupported|Warn|QualityWarning)$/' "$src" | cut -d, -f1,2; fi \
		| sort -u | head -n "${FAULTS_MAX:-300}" > "$D/attr-$k.txt"
	: > "$o"
	xstart "$k" "$k-faults" || return 1
	K=$D/$KITDIR$k t0=$(nto) n=0
	while IFS=, read -r t st; do
		printf '%s\n' "$t" | sed 's/[][\.*^$()+?{}|]/\\&/g; s/.*/^&$/' > "$D/attr-one.re"
		f0=$(nflt)
		# shellcheck disable=SC2086
		chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib${PIGLIT_LIBS:+:$PIGLIT_LIBS}:$PIGLIT_FOLDER/lib" \
			PATH="$PIGLIT_FOLDER/bin:/usr/bin:/bin" DISPLAY=:0 PIGLIT_PLATFORM=glx $EXTRA_ENV \
			"$RUNNER" run --piglit-folder "$PIGLIT_FOLDER" --profile "${PROFILE:-gpu}" --process-isolation \
			--output "$D/out/attr-one" --jobs 1 --timeout "${TIMEOUT:-120}" --include-tests "$(cat "$D/attr-one.re")" \
			< /dev/null > /dev/null 2>&1
		sleep 1
		f1=$(nflt); echo "$t,$((f1 - f0)),$st" >> "$o"
		n=$((n + 1)); rm -rf "$D/out/attr-one"
		[ "$(nto)" -ge $((t0 + 3)) ] && { echo "STOP: 3 GPU job timeouts in the fault pass"; break; }
		kill -0 "$XP" 2>/dev/null || { echo "STOP: Xorg died in the fault pass"; break; }
		[ "$(bad)" -gt "$B0" ] && { echo "STOP: oops in the fault pass"; xstop; return 1; }
	done < "$D/attr-$k.txt"
	echo "== faults $k: $n tests, $(awk -F, '$2 > 0' "$o" | wc -l) with faults $(date -u +%T)"
	xstop
}
fin() { cleanup; echo "== end $(date -u +%T) $(rs)"; exit "$1"; }
for k in $KITS; do
	run $k $k || { [ "$(bad)" -gt "$B0" ] && { dmesg > "$D/out/dmesg-oops.txt"; fin 70; }; fin 3; }
	[ -f "$D/out/piglit-gl-$k/results.csv" ] || { echo "== piglit-gl $k: no results.csv"; fin 3; }
done
if [ -n "$FAULTS" ]; then for k in $KITS; do attr "$k" || { [ "$(bad)" -gt "$B0" ] && { dmesg > "$D/out/dmesg-oops.txt"; fin 70; }; }; done; fi
set -- $KITS
[ $# -lt 2 ] && fin 0
awk -F, 'NR == FNR { b[$1] = $2; next } { c[$1] = $2 }
	END { for (t in b) if (b[t] != c[t]) print t; for (t in c) if (!(t in b)) print t }' \
	"$D/out/piglit-gl-$1/results.csv" "$D/out/piglit-gl-$2/results.csv" | sort > "$D/out/piglit-gl-diff.txt"
n=$(wc -l < "$D/out/piglit-gl-diff.txt"); echo "== piglit-gl: $n tests differ"
if [ "$n" -gt 0 ] && [ "$n" -le "${RERUN_MAX:-200}" ]; then
	sed 's/[][\.*^$()+?{}|]/\\&/g; s/.*/^&$/' "$D/out/piglit-gl-diff.txt" > "$D/out/piglit-gl-diff.re"
	for r in 1 2; do for k in $KITS; do run $k "$k-r$r" "$D/out/piglit-gl-diff.re" || fin 3; done; done
fi
fin 0
