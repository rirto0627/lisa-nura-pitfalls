#!/bin/bash
# Re-mark slot A successful after `fastboot flash boot_a` clears it (GPT attribute bit 54 of boot_a).
# Backup GPT is written and verified first, then the primary. Run from Git Bash on the PC.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/backup-boot"
: "${LISA_HOST:?set LISA_HOST to the phone address}"
S="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 -i $HOME/.ssh/id_ed25519 root@$LISA_HOST"
node=/dev/lisa-gptw
last=$($S "for u in /sys/class/block/sd*/uevent; do grep -qx PARTNAME=boot_a \$u || continue; p=\$(dirname \$(readlink -f \${u%/uevent})); [ -b $node ] && rm $node; mknod -m 600 $node b \$(tr : ' ' <\$p/dev); echo \$((\$(cat \$p/size) / 8 - 1)); break; done")
[ "$last" -gt 100 ]
dump() { $S "dd if=$node bs=4096 skip=$1 count=$2 iflag=direct 2>/dev/null"; }
dump 0 6 >gpt-now-primary.bin
dump $((last - 7)) 8 >gpt-now-tail.bin
w=$(pwd -W | sed 's#^C:#/mnt/c#')
wsl.exe -d lisa-build -u root --exec python3 -I -c "
import struct, zlib, os
os.chdir('$w'); last = $last; base = last - 7
a = open('gpt-now-primary.bin','rb').read(); t = open('gpt-now-tail.bin','rb').read()
assert len(a) == 6*4096 and len(t) == 8*4096
def patch(buf, hlba, first):
    b = bytearray(buf); h = (hlba-first)*4096
    assert b[h:h+8] == b'EFI PART'
    hs, hcrc = struct.unpack_from('<II', b, h+12)
    my = struct.unpack_from('<Q', b, h+24)[0]; elba = struct.unpack_from('<Q', b, h+72)[0]
    n, sz, ecrc = struct.unpack_from('<III', b, h+80)
    e = (elba-first)*4096
    z = bytearray(b[h:h+hs]); z[16:20] = bytes(4)
    assert my == hlba and zlib.crc32(z) == hcrc and zlib.crc32(b[e:e+n*sz]) == ecrc, 'GPT is not sane'
    at = next(e+i*sz for i in range(n) if b[e+i*sz+56:e+i*sz+sz].decode('utf-16le').rstrip(chr(0)) == 'boot_a')
    assert (at-e) < 4096
    v = struct.unpack_from('<Q', b, at+48)[0]
    print('lba', hlba, 'before successful=%d retry=%d active=%d' % (v>>54&1, v>>51&7, v>>50&1))
    assert v >> 50 & 1, 'boot_a is not the active slot'
    struct.pack_into('<Q', b, at+48, v | 1<<54)
    struct.pack_into('<I', b, h+88, zlib.crc32(b[e:e+n*sz]))
    b[h+16:h+20] = bytes(4)
    struct.pack_into('<I', b, h+16, zlib.crc32(b[h:h+hs]))
    print(' changed bytes', sum(x != y for x, y in zip(buf, b)))
    open('gpt-new-%d-h.bin' % (hlba != 1), 'wb').write(b[h:h+4096])
    open('gpt-new-%d-e.bin' % (hlba != 1), 'wb').write(b[e:e+4096])
    open('gpt-new-%d.lba' % (hlba != 1), 'w').write('%d %d' % (hlba, elba) + chr(10))
patch(a, 1, 0); patch(t, last, base)
"
put() { # file lba
    $S "dd of=$node bs=4096 seek=$2 count=1 oflag=direct conv=notrunc,fsync 2>/dev/null" <"$1"
    dump "$2" 1 | cmp - "$1"
}
for copy in 1 0; do   # 1 = backup at the end of the LUN, 0 = primary
    read -r hlba elba <gpt-new-$copy.lba
    put gpt-new-$copy-e.bin "$elba"
    put gpt-new-$copy-h.bin "$hlba"
    echo "written_and_verified copy=$copy header_lba=$hlba entries_lba=$elba"
done
$S "sync; rm $node"
