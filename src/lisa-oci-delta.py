from pathlib import Path
import os
import re
import subprocess
import sys
import tarfile

stage, base, out = map(Path, sys.argv[1:])
names = [
    "usr/bin/lisa-dashboard", "usr/bin/runc", "usr/sbin/iw",
    "sbin/wpa_supplicant", "sbin/wpa_cli", "usr/share/lisa-oci/wifi-input.img",
    "usr/share/lisa-oci/busybox", "usr/share/lisa-oci/config.json",
    "usr/share/lisa-oci/config-oci.json", "usr/share/lisa-oci/busybox-rootfs.tar",
    "usr/sbin/dropbear", "usr/bin/dropbearkey",
    "usr/share/lisa-oci/agent.py", "usr/share/lisa-oci/web.html", "usr/bin/openssl", "usr/bin/qrencode", "etc/ssl/openssl.cnf", "usr/share/lisa-oci/authorized_keys",
    "usr/bin/docker", "usr/bin/dockerd", "usr/bin/docker-init", "usr/bin/docker-proxy",
    "usr/bin/containerd", "usr/bin/containerd-shim-runc-v2",
    "bin/kmod", "sbin/modprobe",
    "usr/sbin/iptables-legacy", "usr/sbin/iptables-legacy-save", "usr/sbin/iptables-legacy-restore",
    "usr/sbin/ip6tables-legacy", "usr/sbin/ip6tables-legacy-save", "usr/sbin/ip6tables-legacy-restore",

]
paths = [Path(n) for n in names]
private_config = Path("usr/share/lisa-oci/wifi-private.conf")
if (stage / private_config).is_file():
    paths.append(private_config)
paths.extend(p.relative_to(stage) for p in (stage / "etc/fonts").rglob("*")
             if p.is_file() or p.is_symlink())
paths.extend(p.relative_to(stage) for p in (stage / "usr/share/fontconfig").rglob("*")
             if p.is_file() or p.is_symlink())
paths.extend(p.relative_to(stage) for p in (stage / "usr/share/fonts").rglob("DejaVuSans*.ttf")
             if p.is_file() and p.name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf"))
paths.extend(p.relative_to(stage) for p in (stage / "usr/share/fonts/wqy-zenhei").rglob("*.ttc") if p.is_file())
paths.extend(p.relative_to(stage) for p in (stage / "usr/lib/xtables").rglob("*") if p.is_file() or p.is_symlink())
chosen = set()

def add(rel, required=False):
    if rel in chosen or (not required and (base / rel).exists()):
        return
    path = stage / rel
    if not path.exists() and not path.is_symlink():
        raise FileNotFoundError(rel)
    chosen.add(rel)
    if path.is_symlink():
        link = os.readlink(path)
        target = Path(link.lstrip("/") if link.startswith("/") else os.path.normpath(rel.parent / link))
        add(target, required)
        return
    with path.open("rb") as file:
        if file.read(4) != b"\x7fELF":
            return
    output = subprocess.check_output(["readelf", "-d", path], text=True)
    for lib in re.findall(r"Shared library: \[([^\]]+)\]", output):
        locations = [Path(folder) / lib for folder in ("lib", "usr/lib")]
        if any((base / lookup).exists() for lookup in locations):
            continue
        lookup = next((lookup for lookup in locations if (stage / lookup).exists()), None)
        if lookup is None:
            raise FileNotFoundError(lib)
        add(lookup)

for path in paths:
    add(path, True)
with tarfile.open(out, "w:gz", compresslevel=5) as archive:
    for path in sorted(chosen):
        archive.add(stage / path, arcname=path.as_posix(), recursive=False)
print(f"{len(chosen)} files, {out.stat().st_size} bytes")
