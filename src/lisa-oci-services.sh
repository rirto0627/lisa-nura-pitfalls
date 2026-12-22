#!/bin/sh
set -eu
run=/run/lisa
edge=$run/edge
bb=$run/bin/busybox
report=/boot/lisa-native-boot-v1.log
mkdir -p "$edge" "$edge/ui" "$run/firmware"
"$bb" tar -xzf "$run/oci-modules.tar.gz" -C /
"$bb" tar -xzf "$run/edge-runtime.tar.gz" -C /
"$bb" tar -xzf "$run/edge-wifi.tar.gz" -C "$edge"
chmod 0755 "$edge"
mkdir -p /vendor/etc/wifi/qca6750
cp "$edge/firmware/wlan/qca_cld/qca6750/WCNSS_qcom_cfg.ini" /vendor/etc/wifi/qca6750/
cp -a "$edge/firmware/." "$run/firmware/"
# The LineageOS single wlan.ko requests the generic filename, while the
# MIUI qca6750-specific module requests a chipset-prefixed path.
cp "$run/firmware/wlan/qca_cld/qca6750/WCNSS_qcom_cfg.ini" "$run/firmware/wlan/qca_cld/WCNSS_qcom_cfg.ini"
mkdir -p /vendor/firmware/wlan/qca_cld
cp "$run/firmware/wlan/qca_cld/WCNSS_qcom_cfg.ini" /vendor/firmware/wlan/qca_cld/WCNSS_qcom_cfg.ini
# The modem is intentionally offline in this Linux test. Supply an ephemeral
# locally administered MAC if the driver's optional MAC-file request is used.
random_mac=$("$bb" od -An -tx1 -N5 /dev/urandom | tr -d ' \n')
printf 'Intf0MacAddress=02%s\nEND\n' "$random_mac" >"$run/firmware/wlan/qca_cld/wlan_mac.bin"
if [ -w /sys/module/firmware_class/parameters/path ]; then
    printf '%s\n' "$run/firmware" >/sys/module/firmware_class/parameters/path
fi
printf 'kernel_module_release=%s\n' "$(uname -r)" >>"$report"
"$bb" ip link set lo up || echo loopback_setup_failed >>"$report"
"$bb" ip addr add 127.0.0.1/8 dev lo 2>/dev/null || true
printf 'loopback_addresses=' >>"$report"
"$bb" ip -4 addr show dev lo | grep 'inet ' >>"$report" || true
df -h /run / >>"$report"
"$run/edge-probes" wifi </dev/null >/dev/null 2>&1 &
"$run/edge-probes" hardware </dev/null >/dev/null 2>&1 &
(
    set +e
    "$run/edge-probes" oci
    "$run/docker-probe" >"$edge/docker-proof.log" 2>&1
    rc=$?
    cat "$edge/docker-proof.log" >>"$report"
    printf 'docker_probe_complete=1 rc=%s\n' "$rc" >>"$report"
) </dev/null >/dev/null 2>&1 &
