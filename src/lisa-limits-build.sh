#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
stage=$(cat "$work/lisa-edge-stage.path")
native=/opt/lisa-build/pmb-work/chroot_native
build=/opt/lisa-build/kernel-lisa-limits-build
# 1. dashboard
sysroot=$(mktemp -d "$native/tmp/lisa-edge-sysroot.XXXXXXXX")
trap 'mountpoint -q "$sysroot" && umount "$sysroot"; rmdir "$sysroot"' EXIT
mount --bind "$stage" "$sysroot"
cp "$work/lisa-panel.c" "$stage/dashboard.c"
cp "$work/lisa-agent.py" "$stage/usr/share/lisa-oci/agent.py"
cp "$work/lisa-web.html" "$stage/usr/share/lisa-oci/web.html"
rel=${sysroot#"$native"}
flags=$(chroot "$native" /usr/bin/env PKG_CONFIG_SYSROOT_DIR="$rel" PKG_CONFIG_LIBDIR="$rel/usr/lib/pkgconfig:$rel/usr/share/pkgconfig" /usr/bin/pkg-config --cflags --libs gtk+-3.0)
chroot "$native" /usr/bin/clang --target=aarch64-alpine-linux-musl --sysroot="$rel" -fuse-ld=lld -O2 -Wall -Wextra -nostdlib -pie \
    -Wl,--dynamic-linker=/lib/ld-musl-aarch64.so.1 \
    "$rel/usr/lib/Scrt1.o" "$rel/usr/lib/crti.o" "$rel/dashboard.c" \
    -o "$rel/usr/bin/lisa-dashboard" $flags -lm -lc "$rel/usr/lib/crtn.o"
echo dashboard_built
# 2. modules
out=$(mktemp -d)
python3 "$work/lisa-oci-modules.py" "$build" "$out"
tar -czf "$work/lisa-limits-modules.tar.gz" -C "$out" lib
rm -rf "$out"
# 3. runtime + image
LISA_OCI_RUNTIME_ARCHIVE="$work/lisa-limits-runtime.tar.gz" bash "$work/lisa-oci-docker-stage.sh"
LISA_EDGE_RUNTIME_ARCHIVE="$work/lisa-limits-runtime.tar.gz" LISA_EDGE_IMAGE="$work/lisa-nura-limits-ram.img" bash "$work/lisa-limits-image-build.sh"
