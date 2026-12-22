#!/bin/bash
set -euo pipefail
work=$(cd "$(dirname "$0")" && pwd)
src=/opt/lisa-build/kernel-lisa-lineage20
build=/opt/lisa-build/kernel-lisa-oci-build
export PATH=/usr/lib/llvm-14/bin:/usr/bin:/bin
mkdir -p "$build"
cd "$src"
test "$(git rev-parse HEAD)" = d42d2eb6c86cb15d7d42ec088c6e159ac51de3b2
args=(O="$build" ARCH=arm64 LLVM=1 LLVM_IAS=1 CC=clang LD=ld.lld AR=llvm-ar NM=llvm-nm OBJCOPY=llvm-objcopy OBJDUMP=llvm-objdump READELF=llvm-readelf STRIP=llvm-strip CLANG_TRIPLE=aarch64-linux-gnu- CROSS_COMPILE=aarch64-linux-gnu- CROSS_COMPILE_ARM32=arm-linux-gnueabi- TARGET_PRODUCT=lisa)
if [ ! -e "$build/.lisa-configured" ]; then
    make "${args[@]}" vendor/lahaina-qgki_defconfig
    ARCH=arm64 scripts/kconfig/merge_config.sh -m -O "$build" "$build/.config" \
        arch/arm64/configs/vendor/debugfs.config arch/arm64/configs/vendor/xiaomi_QGKI.config arch/arm64/configs/vendor/lisa_QGKI.config
    cp "$build/.config" "$build/config.lineage-before-oci"
    config=(scripts/config --file "$build/.config")
    features=(SYSVIPC POSIX_MQUEUE NAMESPACES UTS_NS IPC_NS PID_NS NET_NS USER_NS CGROUPS MEMCG CGROUP_SCHED FAIR_GROUP_SCHED CFS_BANDWIDTH CGROUP_PIDS CGROUP_DEVICE CGROUP_FREEZER CGROUP_CPUACCT CGROUP_BPF BLK_CGROUP SECCOMP SECCOMP_FILTER OVERLAY_FS VETH BRIDGE BRIDGE_NETFILTER NETFILTER NETFILTER_XTABLES NETFILTER_XT_MATCH_ADDRTYPE NETFILTER_XT_MATCH_CONNTRACK NETFILTER_XT_TARGET_MASQUERADE NF_CONNTRACK NF_NAT IP_NF_IPTABLES IP_NF_FILTER IP_NF_NAT IPV6 IP6_NF_IPTABLES)
    for feature in "${features[@]}"; do "${config[@]}" --enable "$feature"; done
    "${config[@]}" --set-str LOCALVERSION "-lisa-oci"
    "${config[@]}" --disable LOCALVERSION_AUTO
    # Vendor audio UAPI headers fail the optional standalone header self-test.
    "${config[@]}" --disable UAPI_HEADER_TEST
    make "${args[@]}" olddefconfig
    for feature in "${features[@]}"; do
        if ! grep -qx "CONFIG_$feature=y" "$build/.config"; then
            echo "Config unavailable: CONFIG_$feature"
        fi
    done
    for feature in SYSVIPC IPC_NS PID_NS NET_NS CGROUPS CGROUP_PIDS CGROUP_DEVICE MEMCG VETH BRIDGE NETFILTER NF_NAT OVERLAY_FS SECCOMP; do
        grep -qx "CONFIG_$feature=y" "$build/.config" || { echo "Required configuration missing: $feature"; exit 1; }
    done
    cp "$build/.config" "$work/lisa-oci-kernel.config"
    touch "$build/.lisa-configured"
fi
if grep -qx 'CONFIG_UAPI_HEADER_TEST=y' "$build/.config"; then
    scripts/config --file "$build/.config" --disable UAPI_HEADER_TEST
    make "${args[@]}" olddefconfig
    cp "$build/.config" "$work/lisa-oci-kernel.config"
fi
make -j20 "${args[@]}" Image modules 2>&1 | tee "$build/build.log"
make "${args[@]}" kernelrelease
sha256sum "$build/arch/arm64/boot/Image"
find "$build" -name '*.ko' -printf '%f %p\n' | sort > "$work/lisa-oci-built-modules.txt"
cp "$build/arch/arm64/boot/Image" "$work/lisa-oci-kernel-Image"
cp "$build/Module.symvers" "$work/lisa-oci-Module.symvers"
