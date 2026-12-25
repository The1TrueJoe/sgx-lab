# xrun.sh (sourced; needs common.sh): Xorg with modesetting+glamor on a kit, in a chroot that holds Xorg and
# glvnd. The kits stay in the job tmpfs, bound into the chroot. Env: ROOT (chroot) DRM_DRIVER CONNECTOR EDID.
# xsetup  once: bind mounts, the DRM card, the forced EDID, xorg.conf.   xcleanup  undo all of it.
# xstart KITDIR KIT TAG  Xorg on $D/KITDIR+KIT (sets GENV, XP, K); xstop  stop it.
R=$ROOT MNT="" XP="" FORCED="" DBG=""
ismnt() { awk -v d="$1" '$2 == d { f = 1 } END { exit !f }' /proc/mounts; }
bindin() { ismnt "$2" || { mount -o bind "$1" "$2" && MNT="$2 $MNT"; }; }
xstop() {
	[ -n "$XP" ] || return 0
	kill "$XP" 2>/dev/null; i=0
	while kill -0 "$XP" 2>/dev/null && [ $i -lt 20 ]; do sleep 1; i=$((i+1)); done
	kill -9 "$XP" 2>/dev/null; XP=""
}
xcleanup() {
	xstop
	for m in $MNT; do umount "$m" 2>/dev/null || umount -l "$m"; done; MNT=""
	if [ -n "$FORCED" ]; then printf reset > "$E/edid_override"; printf unspecified > "$E/force"; printf detect > "$S"; FORCED=""; fi
	[ -n "$DBG" ] && umount /sys/kernel/debug; DBG=""
}
xsetup() {
	pidof Xorg > /dev/null && { echo "STOP: an Xorg is already running"; return 3; }
	C=""; for c in /sys/class/drm/card?; do readlink "$c/device/driver" | grep -q "$DRM_DRIVER" && C=${c##*/}; done
	[ -n "$C" ] || { echo "STOP: no DRM card with driver $DRM_DRIVER"; return 3; }
	for d in dev proc sys tmp; do bindin /$d "$R/$d"; done
	bindin /tmp/sgxlab "$R/tmp/sgxlab"
	# Xorg compiles keymaps into the chroot's /var/lib/xkb: keep that off flash
	[ -d "$R/var/lib/xkb" ] && ! ismnt "$R/var/lib/xkb" && mount -t tmpfs -o size=8m xkb "$R/var/lib/xkb" && MNT="$R/var/lib/xkb $MNT"
	if [ -n "$EDID" ]; then
		ismnt /sys/kernel/debug || { mount -t debugfs none /sys/kernel/debug && DBG=1; }
		E=/sys/kernel/debug/dri/${C#card}/${CONNECTOR:-HDMI-A-1} S=/sys/class/drm/$C-${CONNECTOR:-HDMI-A-1}/status
		cat "$EDID" > "$E/edid_override" && printf on > "$E/force" && printf on > "$S" && FORCED=1
	fi
	mkdir -p "$D/cache"
	printf 'Section "Device"\n\tIdentifier "kms"\n\tDriver "modesetting"\n\tOption "kmsdev" "/dev/dri/%s"\n\tOption "AccelMethod" "glamor"\nEndSection\n' "$C" > "$D/xorg.conf"
}
xstart() {
	K=$D/$1$2 V=mesa
	[ -e "$K/lib/libEGL_sgx.so.0" ] && V=sgx
	printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s/lib/libEGL_%s.so.0"}}\n' "$K" "$V" > "$D/egl-$2.json"
	GENV="LIBGL_DRIVERS_PATH=$K/lib/dri GBM_BACKENDS_PATH=$K/lib/gbm __EGL_VENDOR_LIBRARY_FILENAMES=$D/egl-$2.json __GLX_VENDOR_LIBRARY_NAME=$V HOME=$D XDG_CACHE_HOME=$D/cache MESA_SHADER_CACHE_DIR=$D/cache"
	rm -f /tmp/.X11-unix/X0
	# shellcheck disable=SC2086
	chroot "$R" /usr/bin/env $GENV LD_LIBRARY_PATH="$K/lib" /usr/lib/xorg/Xorg :0 -nolisten tcp -noreset -s 0 -dpms \
		-config "$D/xorg.conf" -logfile "$D/out/Xorg-$3.log" > /dev/null 2>&1 &
	XP=$! i=0
	while ! grep -q "glamor initialized" "$D/out/Xorg-$3.log" 2>/dev/null && [ $i -lt 40 ]; do sleep 1; i=$((i+1)); done
	sleep 2
	kill -0 "$XP" 2>/dev/null && grep -q "glamor initialized" "$D/out/Xorg-$3.log" && return 0
	echo "STOP: no Xorg on $2"; tail -5 "$D/out/Xorg-$3.log"; xstop; return 1
}
