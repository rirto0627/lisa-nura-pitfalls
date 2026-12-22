#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
pmb=/opt/lisa-build/pmb-work
stage=$(mktemp -d /opt/lisa-build/lisa-edge-runtime.XXXXXXXX)
printf '%s\n' "$stage" > "$work/lisa-edge-stage.path"
mkdir -p "$stage/etc/apk/keys"
cp "$pmb"/config_apk_keys/*.pub "$stage/etc/apk/keys/"
printf "%s\n" https://cdn.alpinelinux.org/alpine/v3.22/main https://cdn.alpinelinux.org/alpine/v3.22/community > "$stage/etc/apk/repositories"
"$pmb/apk.static" --root "$stage" --arch aarch64 --initdb --no-scripts --no-progress --cache-dir "$pmb/cache_apk_aarch64" add gtk+3.0-dev font-dejavu runc iw wpa_supplicant iproute2-minimal busybox-static
du -sh "$stage"
find "$stage/usr" "$stage/bin" "$stage/sbin" -maxdepth 3 \( -name 'runc' -o -name 'iw' -o -name 'wpa_supplicant' -o -name 'busybox.static' \)
