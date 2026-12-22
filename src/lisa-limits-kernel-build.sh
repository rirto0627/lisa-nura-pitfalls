#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
src=/opt/lisa-build/kernel-lisa-lineage20
build=/opt/lisa-build/kernel-lisa-limits-build
export PATH=/usr/lib/llvm-14/bin:/usr/bin:/bin
mkdir -p "$build"
cd "$src"
test "$(git rev-parse HEAD)" = d42d2eb6c86cb15d7d42ec088c6e159ac51de3b2
args=(O="$build" ARCH=arm64 LLVM=1 LLVM_IAS=1 CC=clang LD=ld.lld AR=llvm-ar NM=llvm-nm OBJCOPY=llvm-objcopy OBJDUMP=llvm-objdump READELF=llvm-readelf STRIP=llvm-strip CLANG_TRIPLE=aarch64-linux-gnu- CROSS_COMPILE=aarch64-linux-gnu- CROSS_COMPILE_ARM32=arm-linux-gnueabi- TARGET_PRODUCT=lisa)
if [ ! -e "$build/.lisa-configured" ]; then
    cp /opt/lisa-build/kernel-lisa-oci-build/.config "$build/.config"
    config=(scripts/config --file "$build/.config")
    "${config[@]}" --disable SCHED_WALT --enable CFS_BANDWIDTH --enable SWAP --enable MEMCG_SWAP --enable MEMCG_SWAP_ENABLED --enable ZRAM --enable ZSMALLOC
    "${config[@]}" --set-str LOCALVERSION "-lisa-limits" --disable LOCALVERSION_AUTO
    "${config[@]}" --set-str CMDLINE "cgroup_disable=pressure swapaccount=1" --enable CMDLINE_EXTEND
    make "${args[@]}" olddefconfig
    for f in CFS_BANDWIDTH SWAP MEMCG_SWAP MEMCG_SWAP_ENABLED ZRAM PID_NS IPC_NS CGROUP_PIDS; do
        grep -qx "CONFIG_$f=y" "$build/.config" || { echo "Required config unavailable: $f"; exit 1; }
    done
    grep -qx '# CONFIG_SCHED_WALT is not set' "$build/.config"
    cp "$build/.config" "$work/lisa-limits-kernel.config"
    touch "$build/.lisa-configured"
fi
make -j20 "${args[@]}" Image modules 2>&1 | tee "$build/build.log"
make "${args[@]}" kernelrelease
sha256sum "$build/arch/arm64/boot/Image"
cp "$build/arch/arm64/boot/Image" "$work/lisa-limits-kernel-Image"
cp "$build/Module.symvers" "$work/lisa-limits-Module.symvers"
