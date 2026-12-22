#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
stage=$(cat "$work/lisa-weston14-stage.path")
native=/opt/lisa-build/pmb-work/chroot_native
scratch=$(mktemp -d "$native/tmp/lisa-drm-compat.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
rel=${scratch#"$native"}
cp -a "$stage/usr/include" "$scratch/include"
cp "$work/lisa-unique-plane-formats.c" "$scratch/formats.c"
chroot "$native" /usr/bin/clang --target=aarch64-alpine-linux-musl -fuse-ld=lld \
    -Wall -Wextra -Werror -O2 -fPIC -shared -nostdlib \
    -isystem "$rel/include" -isystem "$rel/include/libdrm" \
    -o "$rel/unique-plane-formats.so" "$rel/formats.c"
install -m 644 "$scratch/unique-plane-formats.so" "$work/lisa-unique-plane-formats.so"
file "$work/lisa-unique-plane-formats.so"
readelf -Ws "$work/lisa-unique-plane-formats.so" | grep drmModeGetPlane
