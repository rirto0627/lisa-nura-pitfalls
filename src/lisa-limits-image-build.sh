#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
base=${LISA_BASE:?set LISA_BASE to the folder holding the stock boot.img and magiskboot}
chroot_dir=/opt/lisa-build/pmb-work/chroot_native
stock="$base/work/stock-lisa-14.0.5-parts/boot.img"
magiskboot=(qemu-aarch64-static "$base/work/magisk-patch/magiskboot")
scratch=$(mktemp -d "$chroot_dir/tmp/lisa-nura-native.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
rel=${scratch#"$chroot_dir"}
cp "$work/lisa-init-oci.c" "$scratch/init.c"
cp "$work/lisa-init-timer.c" "$scratch/return.c"
cd "$scratch"
for source in init return; do
    chroot "$chroot_dir" /usr/bin/clang --target=aarch64-alpine-linux-musl \
        -fuse-ld=lld -Os -fno-builtin -nostdlib -static -fno-stack-protector -fno-pic \
        -Wl,--entry=_start -o "$rel/$source" "$rel/$source.c"
done
"${magiskboot[@]}" unpack "$stock"
cp "$work/lisa-limits-kernel-Image" "$scratch/kernel"
"${magiskboot[@]}" cpio ramdisk.cpio 'rm init' "add 0755 init $scratch/init" \
    'mkdir 0755 lisa' "add 0755 lisa/busybox $base/work/magisk-patch/busybox" \
    "add 0755 lisa/openrc $work/lisa-oci-openrc.sh" \
    "add 0755 lisa/publish $work/lisa-edge-publish.sh" \
    "add 0755 lisa/modetest $work/lisa-libdrm-tests/usr/bin/modetest" "add 0755 lisa/display $work/lisa-display-oci.sh" "add 0755 lisa/desktop $work/lisa-desktop-oci.sh" "add 0755 lisa/touch-refresh $work/lisa-oci-refresh.sh" "add 0644 lisa/unique-plane-formats.so $work/lisa-unique-plane-formats.so" "add 0644 lisa/weston.tar.gz $work/lisa-weston14-delta.tar.gz" "add 0644 lisa/goodix_gt9897t_cfg_k9d.bin $work/lisa-touch-stock/goodix_gt9897t_cfg_k9d.bin" "add 0644 lisa/goodix_gt9897t_cfg_k9d_csot.bin $work/lisa-touch-stock/goodix_gt9897t_cfg_k9d_csot.bin" "add 0755 lisa/edge-launch $work/lisa-oci-launch.sh" "add 0755 lisa/edge-probes $work/lisa-oci-probes.sh" "add 0644 lisa/edge-runtime.tar.gz ${LISA_EDGE_RUNTIME_ARCHIVE:-$work/lisa-limits-runtime.tar.gz}" "add 0644 lisa/edge-wifi.tar.gz $work/lisa-oci-wifi-fw.tar.gz" "add 0644 lisa/oci-modules.tar.gz $work/lisa-limits-modules.tar.gz" "add 0755 lisa/oci-services $work/lisa-oci-services.sh" "add 0755 lisa/docker-probe $work/lisa-docker-probe.sh" "add 0644 lisa/proof.img $work/lisa-edge-proof.img" "add 0755 lisa/return $scratch/return"
env -u PATCHVBMETAFLAG "${magiskboot[@]}" repack "$stock" "${LISA_EDGE_IMAGE:-$work/lisa-nura-limits-ram.img}"
sha256sum "${LISA_EDGE_IMAGE:-$work/lisa-nura-limits-ram.img}"
