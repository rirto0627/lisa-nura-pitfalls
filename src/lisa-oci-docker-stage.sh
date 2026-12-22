#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
stage=$(cat "$work/lisa-edge-stage.path")
root=/opt/lisa-build/pmb-work/chroot_rootfs_xiaomi-lisa
scratch=$(mktemp -d /opt/lisa-build/lisa-docker-root.XXXXXXXX)
mkdir -p "$scratch/bin" "$scratch/www" "$scratch/proc" "$scratch/sys" "$scratch/dev" "$scratch/tmp"
cp "$stage/bin/busybox.static" "$scratch/bin/busybox"
ln -s busybox "$scratch/bin/sh"
ln -s busybox "$scratch/bin/cat"
cat >"$scratch/bin/respond" <<'HTTP'
#!/bin/sh
printf 'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 22\r\nConnection: close\r\n\r\nlisa container online\n'
HTTP
chmod 0755 "$scratch/bin/respond"
printf 'lisa container online\n' >"$scratch/www/index.html"
tar --numeric-owner --owner=0 --group=0 -cf "$stage/usr/share/lisa-oci/busybox-rootfs.tar" -C "$scratch" .
python3 - "$stage/usr/share/lisa-oci/config.json" <<'PY'
import json,sys
from pathlib import Path
src=Path(sys.argv[1]); spec=json.loads(src.read_text())
# The limits kernel (WALT disabled) provides CFS bandwidth, so keep the CPU quota.
spec["linux"]["resources"]["pids"]={"limit":32}
src.with_name("config-oci.json").write_text(json.dumps(spec))
PY
python3 "$work/lisa-oci-delta.py" "$stage" "$root" "${LISA_OCI_RUNTIME_ARCHIVE:-$work/lisa-oci-runtime.tar.gz}"
ls -lh "${LISA_OCI_RUNTIME_ARCHIVE:-$work/lisa-oci-runtime.tar.gz}"
