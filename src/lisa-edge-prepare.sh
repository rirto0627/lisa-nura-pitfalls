#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
stage=$(cat "$work/lisa-edge-stage.path")
native=/opt/lisa-build/pmb-work/chroot_native
root=/opt/lisa-build/pmb-work/chroot_rootfs_xiaomi-lisa
sysroot=$(mktemp -d "$native/tmp/lisa-edge-sysroot.XXXXXXXX")
vendor=$(mktemp -d)
wifi=$(mktemp -d)
trap 'mountpoint -q "$sysroot" && umount "$sysroot"; mountpoint -q "$vendor" && umount "$vendor"; rmdir "$sysroot" "$vendor"' EXIT
mount --bind "$stage" "$sysroot"
cp "$work/lisa-edge-dashboard.c" "$stage/dashboard.c"
rel=${sysroot#"$native"}
flags=$(chroot "$native" /usr/bin/env PKG_CONFIG_SYSROOT_DIR="$rel" PKG_CONFIG_LIBDIR="$rel/usr/lib/pkgconfig:$rel/usr/share/pkgconfig" /usr/bin/pkg-config --cflags --libs gtk+-3.0)
chroot "$native" /usr/bin/clang --target=aarch64-alpine-linux-musl --sysroot="$rel" -fuse-ld=lld -O2 -Wall -Wextra -nostdlib -pie \
    -Wl,--dynamic-linker=/lib/ld-musl-aarch64.so.1 \
    "$rel/usr/lib/Scrt1.o" "$rel/usr/lib/crti.o" "$rel/dashboard.c" \
    -o "$rel/usr/bin/lisa-dashboard" $flags -lc "$rel/usr/lib/crtn.o"
mkdir -p "$stage/usr/share/lisa-oci"
cp "$stage/bin/busybox.static" "$stage/usr/share/lisa-oci/busybox"
cd "$stage/usr/share/lisa-oci"
if [ ! -f config.json ]; then
    qemu-aarch64-static -L "$stage" "$stage/usr/bin/runc" spec
fi
python3 - config.json <<'PY'
import json,sys
path=sys.argv[1]
with open(path) as f: s=json.load(f)
s["process"].update(terminal=False,args=["/bin/busybox","uname","-m"],noNewPrivileges=True)
s["process"]["user"]={"uid":65534,"gid":65534}
s["process"]["capabilities"]={key:[] for key in s["process"].get("capabilities",{})}
s["linux"]["resources"]["memory"]={"limit":67108864}
s["linux"]["resources"]["cpu"]={"quota":25000,"period":100000}
with open(path,"w") as f: json.dump(s,f)
PY
bash "$work/lisa-wifi-input-build.sh"
python3 "$work/lisa-edge-delta.py" "$stage" "$root" "${LISA_EDGE_RUNTIME_ARCHIVE:-$work/lisa-edge-runtime.tar.gz}"
mount -t erofs -o ro,loop,nodev,nosuid,noexec "$work/lisa-display-stock-vendor/vendor.img" "$vendor"
mkdir -p "$wifi/modules" "$wifi/firmware/wlan/qca_cld/qca6750"
for mod in device_management_service_v01 wlan_firmware_service_v01 hwid icnss2 mi_cnss_statistic qca_cld3_qca6750; do
    cp "$vendor/lib/modules/$mod.ko" "$wifi/modules/"
done
cp "$vendor/etc/wifi/qca6750/WCNSS_qcom_cfg.ini" "$wifi/firmware/wlan/qca_cld/qca6750/"
cp -a "$work/lisa-wifi-fw/." "$wifi/firmware/"
# The reference MIUI on this phone selects bd_k9dgl.elf. Linux asks for the
# generic name before the modem DMS service is present; retain the verified
# board calibration under that requested name for this particular phone.
cp "$wifi/firmware/qca6750/bd_k9dgl.elf" "$wifi/firmware/qca6750/bdwlan.elf"
tar -czf "$work/lisa-edge-wifi.tar.gz" -C "$wifi" .
printf '%s\n' "$wifi"
ls -lh "$work"/lisa-edge-*.tar.gz
