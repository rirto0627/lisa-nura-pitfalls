#!/bin/sh
set -u
run=/run/lisa
edge=$run/edge
bb=$run/bin/busybox
log=/boot/lisa-native-boot-v1.log
proof=$1
gadget=$2
last=0
for attempt in $(seq 1 600); do
    state=0
    grep -q '^oci_probe_complete=1' "$log" && state=$((state+1))
    grep -q '^wifi_probe_complete=1' "$log" && state=$((state+2))
    grep -q '^wifi_association_complete=1' "$log" && state=$((state+16))
    grep -q '^docker_probe_complete=1' "$log" && state=$((state+32))
    if grep -qE '^dashboard_touch=(enter|page|exit)' "$edge/dashboard.out" 2>/dev/null &&
       grep -qE 'wl_touch[@#][0-9]+\.down\(' "$edge/wayland.log" 2>/dev/null; then state=$((state+4)); fi
    if grep -q '^dashboard_touch=swipe' "$edge/dashboard.out" 2>/dev/null &&
       grep -qE 'wl_touch[@#][0-9]+\.motion\(' "$edge/wayland.log" 2>/dev/null; then state=$((state+8)); fi
    if [ "$state" -ne "$last" ]; then
        {
            "$bb" head -c 6000 "$log"
            grep -E '^(docker_|container_|oci_|wifi_|wifi_kernel:|dashboard_stage=|touch_device=|settings_)' "$log" | tail -85
            printf '\n'
            grep -E '^dashboard_(touch=|scroll_range=|setting=)' "$edge/dashboard.out" | tail -16
            grep -E 'wl_touch[@#][0-9]+\.(down|motion|up)\(' "$edge/wayland.log" | head -12
            grep -E 'wl_touch[@#][0-9]+\.motion\(' "$edge/wayland.log" | tail -4
        } >"$edge/snapshot"
        sleep 2
        echo '' >"$gadget/UDC" || exit 1
        sleep 2
        echo '' >"$gadget/functions/mass_storage.proof/lun.0/file" || exit 1
        [ -s "$edge/snapshot" ] || exit 1
        "$bb" dd if="$edge/snapshot" of="$edge/snapshot.padded" bs=16384 count=1 conv=sync status=none || exit 1
        "$bb" dd if="$edge/snapshot.padded" of="$proof" bs=512 seek=60 count=32 conv=notrunc status=none || exit 1
        "$bb" sync
        echo "$proof" >"$gadget/functions/mass_storage.proof/lun.0/file" || exit 1
        echo a600000.dwc3 >"$gadget/UDC" || exit 1
        "$bb" ifconfig usb0 169.254.42.1 netmask 255.255.0.0 up 2>/dev/null
        last=$state
    fi
    sleep 1
done
