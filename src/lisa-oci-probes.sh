#!/bin/sh
set -u
export LC_ALL=C
run=/run/lisa
edge=$run/edge
bb=$run/bin/busybox
report=/boot/lisa-native-boot-v1.log

status() {
    local target=$1
    shift
    printf '%s\n' "$@" >"$edge/$target.new"
    mv "$edge/$target.new" "$edge/$target"
}

oci() {
    bundle=$edge/oci
    runc=/usr/bin/runc
    mkdir -p "$bundle/rootfs/bin" "$bundle/rootfs/proc" "$bundle/rootfs/dev" "$bundle/rootfs/sys"
    cp /usr/share/lisa-oci/busybox "$bundle/rootfs/bin/busybox"
    cp /usr/share/lisa-oci/config-oci.json "$bundle/config.json"
    "$runc" --version | head -1
    if [ -r /proc/config.gz ]; then
        "$bb" zcat /proc/config.gz | grep -E 'CONFIG_(PID_NS|SYSVIPC|USER_NS|CGROUP_PIDS|MEMCG|SECCOMP)(=| is not set)'
    fi
    "$bb" unshare -p -f "$bb" true
    printf 'oci_pid_namespace_rc=%s\n' "$?"
    mkdir -p /sys/fs/cgroup
    if ! grep -Eq ' - cgroup2? ' /proc/self/mountinfo; then
        "$bb" mount -t cgroup2 none /sys/fs/cgroup
        printf 'oci_cgroup2_mount_rc=%s\n' "$?"
    fi
    "$bb" timeout 15 "$runc" --root "$edge/runc" run --bundle "$bundle" lisa-smoke >"$edge/runc.log" 2>&1
    rc=$?
    printf 'oci_run_rc=%s\n' "$rc"
    sed -n '1,6p' "$edge/runc.log"
    if [ "$rc" -eq 0 ] && grep -qx aarch64 "$edge/runc.log"; then
        echo oci_result=arm64_container_pass
        status oci.status "runc / ARM64" "Smoke test passed (aarch64)" "Container exited normally"
    else
        echo oci_result=standard_oci_failed
        status oci.status "runc / ARM64" "Standard OCI smoke test failed" "Exit code $rc"
    fi
}

wifi() {
    # Android's ueventd terminates the optional generic cfg80211 request
    # because this stock vendor image has no regulatory.db.
    [ ! -w /sys/class/firmware/regulatory.db/loading ] ||
        printf '%s\n' -1 >/sys/class/firmware/regulatory.db/loading
    for mod in icnss2 wlan; do
        /sbin/modprobe "$mod" >"$edge/module.log" 2>&1
        printf 'wifi_module=%s rc=%s\n' "$mod" "$?"
        head -2 "$edge/module.log"
    done
    # Follow the same early-boot WPSS action as MIUI's vendor init.
    if [ -w /sys/kernel/icnss/wpss_boot ]; then
        printf '1\n' >/sys/kernel/icnss/wpss_boot &
        wpss_pid=$!
        echo wifi_wpss_boot_requested=1
    else
        echo wifi_wpss_boot_requested=unavailable
    fi
    # LineageOS uses the non-resident WLAN driver. Match the Wi-Fi HAL
    # control operation so registration can proceed once WPSS is ready.
    if [ -r /sys/class/wlan/wlan/dev ]; then
        wlan_dev=$(cat /sys/class/wlan/wlan/dev)
        if [ ! -c /dev/wlan ]; then
            "$bb" mknod -m 600 /dev/wlan c ${wlan_dev%:*} ${wlan_dev#*:}
        fi
        if [ -c /dev/wlan ]; then
            (printf 'ON\n' >/dev/wlan; printf 'wifi_wlan_on_rc=%s\n' "$?") &
            echo wifi_wlan_on_requested=1
        fi
    else
        echo wifi_wlan_control=not_present
    fi
    iface=''
    echo wifi_board_data=bd_k9dgl.elf
    for i in $(seq 1 110); do
        for request in /sys/class/firmware/*/loading; do
            [ -w "$request" ] || continue
            parent=${request%/loading}
            name=$(printf '%s' "${parent##*/}" | tr '!' '/')
            case "$name" in
                wpss.mdt|wpss.b0[0-7]|yupik_ipa_fws.mdt|yupik_ipa_fws.b0[0-4]|qca6750/*|wlan/qca_cld/qca6750/WCNSS_qcom_cfg.ini|wlan/qca_cld/WCNSS_qcom_cfg.ini|wlan/qca_cld/wlan_mac.bin)
                    [ -f "$run/firmware/$name" ] || continue
                    if printf '1\n' >"$request" &&
                       cat "$run/firmware/$name" >"$parent/data" &&
                       printf '0\n' >"$request"; then
                        printf 'wifi_firmware_supplied=%s\n' "$name"
                    else
                        printf '%s\n' -1 >"$request" 2>/dev/null || true
                    fi
                    ;;
            esac
        done
        # P2P and NAN interfaces may register first. A station interface
        # must be available for the ordinary infrastructure scan.
        iface=$(/usr/sbin/iw dev 2>/dev/null | awk '/Interface / {name=$2} /type managed/ {print name; exit}')
        if [ -z "$iface" ] && [ -d /sys/class/net/wlan0 ]; then
            iface=wlan0
        fi
        [ -z "$iface" ] || break
        sleep 1
    done
    if [ -n "${wpss_pid:-}" ] && ! kill -0 "$wpss_pid" 2>/dev/null; then
        wait "$wpss_pid"
        printf 'wifi_wpss_boot_rc=%s\n' "$?"
    fi
    for device in /sys/bus/msm_subsys/devices/subsys*; do
        [ -r "$device/name" ] || continue
        name=$(cat "$device/name")
        case "$name" in wpss|modem)
            printf 'wifi_subsystem=%s state=%s\n' "$name" "$(cat "$device/state")"
            ;;
        esac
    done
    /usr/sbin/iw dev 2>/dev/null | awk '/phy#|Interface |type /'
    printf 'wifi_interfaces='
    ls /sys/class/net | tr '\n' ' '
    printf '\n'
    if [ -z "$iface" ]; then
        echo wifi_result=no_wireless_interface
        status wifi.status "No Wi-Fi interface" "Driver/firmware initialization incomplete"
    else
        printf 'wifi_interface=%s\n' "$iface"
        printf '%s\n' "$iface" >"$edge/wifi.iface"
        "$bb" ip link set dev "$iface" up
        link_rc=$?
        printf 'wifi_link_up_rc=%s\n' "$link_rc"
        # MIUI scans with a country code; without one only world-safe channels are used.
        /usr/sbin/iw reg get 2>&1 | grep -E 'country|global' | head -2 | sed 's/^/wifi_reg_before: /'
        /usr/sbin/iw reg set TW 2>&1 | head -2 | sed 's/^/wifi_reg_set: /'
        sleep 2
        /usr/sbin/iw reg get 2>&1 | grep -E 'country|global|phy#' | head -3 | sed 's/^/wifi_reg_after: /'
        /usr/sbin/iw phy 2>/dev/null | grep -cE '^\s+\* (5[0-9]{3}|2[0-9]{3}(\.[0-9])?) MHz.*(disabled|no IR|radar)' | sed 's/^/wifi_channels_restricted=/'
        rc=1
        for retry in 1 2 3; do
            "$bb" timeout 18 /usr/sbin/iw dev "$iface" scan >"$edge/scan.private" 2>&1
            rc=$?
            [ "$rc" -ne 0 ] || break
            sleep 2
        done
        count=$(grep -c '^BSS ' "$edge/scan.private")
        printf 'wifi_scan_rc=%s wifi_scan_bss_count=%s\n' "$rc" "$count"
        printf 'wifi_scan_band_2g=%s band_5g=%s band_6g=%s\n' \
            "$(grep -c '^[[:space:]]*freq: 2[0-9][0-9][0-9]' "$edge/scan.private")" \
            "$(grep -c '^[[:space:]]*freq: 5[0-9][0-9][0-9]' "$edge/scan.private")" \
            "$(grep -c '^[[:space:]]*freq: [67][0-9][0-9][0-9]' "$edge/scan.private")"
        printf 'wifi_scan_freqs_2g='
        grep '^[[:space:]]*freq: 2[0-9][0-9][0-9]' "$edge/scan.private" | awk '{print $2}' | sort | uniq -c | awk '{printf "%s x%s ",$2,$1}'
        printf '\n'
        if [ "$rc" -eq 0 ] && [ "$count" -gt 0 ]; then
            echo wifi_result=scan_pass_unassociated
            status wifi.status "Wi-Fi scan passed" "$count access points detected" "No active connection"
        else
            grep -E '^command failed:' "$edge/scan.private" | head -1
            echo wifi_result=scan_unverified
            status wifi.status "Wi-Fi interface present" "Scan did not verify RF connectivity"
        fi
    fi
    for device in /sys/class/remoteproc/remoteproc*; do
        [ -r "$device/name" ] || continue
        printf 'wifi_remoteproc=%s state=%s\n' "$(cat "$device/name")" "$(cat "$device/state")"
    done
    for pending in /sys/class/firmware/*/loading; do
        [ -e "$pending" ] || continue
        name=${pending%/loading}
        printf 'wifi_firmware_pending=%s\n' "${name##*/}"
    done
    "$bb" dmesg | grep -Ei 'wpss:|wpss.*firmware|icnss.*(QMI|ready|Initialization|fail|error)|wlfw' | grep -v 'DMS QMI connection not established' | sed -E 's/(MAC:).*/\1 [redacted]/' | tail -18 | sed 's/^/wifi_kernel: /'
    "$bb" dmesg | grep -Ei 'wlan:.*(error|failed|initializ|hdd|probe)|Unknown symbol|ipa.*(fail|ready|firmware)' | tail -28 | sed 's/^/wifi_kernel: /'
}
wifi_connect() {
    [ -r "$edge/wifi.iface" ] || { echo wifi_association=blocked_no_station; return; }
    iface=$(cat "$edge/wifi.iface")
    private=/usr/share/lisa-oci/wifi-private.conf
    [ -s "$private" ] || private=/boot/lisa-settings/wifi-private.conf   # standalone boot: credentials live on the microSD, never in the image
    if [ -s "$private" ]; then
        umask 077
        mkdir -p "$edge/wpa"
        cp "$private" "$edge/wpa.conf" || return
        want=$(sed -n 's/^[[:space:]]*ssid=//p' "$edge/wpa.conf" | head -1)
        seen=0; freqs=''
        awk '/^BSS /{if(f!="")print f"\t"n; f="";n=""} /freq:/{f=$2} /SSID:/{n=substr($0,index($0,"SSID: ")+6)} END{if(f!="")print f"\t"n}' "$edge/scan.private" >"$edge/scan.list"
        while IFS="$(printf '\t')" read -r f n; do
            h=$(printf '%s' "$n" | "$bb" od -An -tx1 | tr -d ' \n')
            [ "$h" = "$want" ] && { seen=$((seen+1)); freqs="$freqs $f"; }
        done <"$edge/scan.list"
        printf 'wifi_target_ssid_seen=%s freq=%s\n' "$seen" "${freqs:-none}"
        rm -f "$edge/scan.list"
        txt=$(printf "$(printf '%s' "$want" | sed 's/../\\x&/g')")
        printf 'wifi_target_name_len=%s\n' "${#txt}"
        printf 'wifi_scan_similar_names:\n'
        awk '/^BSS /{f="";sg=""} /freq:/{f=$2} /signal:/{sg=$2} /SSID:/{n=tolower($0); if (n ~ /rx|bear/) print "  freq="f" signal="sg}' "$edge/scan.private"
        printf 'wifi_scan_hidden_ssid_count=%s\n' "$(grep -c '^[[:space:]]*SSID:[[:space:]]*$' "$edge/scan.private")"
        "$bb" timeout 25 /usr/sbin/iw dev "$iface" scan ssid "$txt" >"$edge/scan.directed" 2>&1
        printf 'wifi_directed_scan_rc=%s found=%s\n' "$?" "$(grep -c "SSID: $txt\$" "$edge/scan.directed")"
        awk '/freq:/{f=$2} /signal:/{sg=$2} /SSID:/{if (index($0,"'"$txt"'")) print "  directed freq="f" signal="sg}' "$edge/scan.directed"
        [ "$private" = /boot/lisa-settings/wifi-private.conf ] || : >"$private"   # wipe only the copy baked into the image
    else
    input=/usr/share/lisa-oci/wifi-input.img
    [ -r "$input" ] || { echo wifi_association=blocked_no_config_disk; return; }
    umask 077
    for i in $(seq 1 300); do
        "$bb" dd if="$input" bs=512 skip=60 count=1 status=none >"$edge/wifi.input"
        ssid=$(sed -n 's/^SSID=//p' "$edge/wifi.input")
        psk=$(sed -n 's/^PSK=//p' "$edge/wifi.input" | tr -d ' ')
        if [ -n "$ssid" ] && [ -n "$psk" ]; then
            case "$ssid" in *[!0-9a-f]*) ssid='' ;; esac
            case "$psk" in *[!0-9a-f]*) psk='' ;; esac
            if [ "${#ssid}" -ge 2 ] && [ "${#ssid}" -le 64 ] &&
               [ $((${#ssid}%2)) -eq 0 ] && [ "${#psk}" -eq 64 ]; then
                break
            fi
        fi
        ssid=; psk=
        sleep 1
    done
    if [ -z "$ssid" ] || [ -z "$psk" ]; then
        echo wifi_association=no_config_provided
        return
    fi
    mkdir -p "$edge/wpa"
    printf 'ctrl_interface=%s/wpa\nnetwork={\n    ssid=%s\n    psk=%s\n    key_mgmt=WPA-PSK\n}\n' "$edge" "$ssid" "$psk" >"$edge/wpa.conf"
    # Clear our RAM input copy immediately after parsing. The configuration
    # never becomes part of the evidence or the SD boot partition.
    printf 'CONSUMED\n' | "$bb" dd of="$input" bs=512 seek=60 conv=sync,notrunc status=none
    : >"$edge/wifi.input"
    fi
    /sbin/wpa_supplicant -Dnl80211 -i "$iface" -c "$edge/wpa.conf" >"$edge/wpa.private" 2>&1 &
    supplicant_pid=$!
    for i in $(seq 1 20); do
        [ ! -S "$edge/wpa/$iface" ] || break
        kill -0 "$supplicant_pid" 2>/dev/null || break
        sleep 1
    done
    : >"$edge/wpa.conf"
    if [ ! -S "$edge/wpa/$iface" ]; then
        echo wifi_supplicant_start_rc=failed_no_control_socket
        grep -Eo 'Failed to (initialize|read|open|create)[[:alpha:] ]+|invalid option|Unknown network field|Permission denied' "$edge/wpa.private" | tail -8
        echo wifi_association=failed_start
        return
    fi
    echo wifi_supplicant_start_rc=0
    for i in $(seq 1 45); do
        state=$(/sbin/wpa_cli -p "$edge/wpa" -i "$iface" status 2>/dev/null | sed -n 's/^wpa_state=//p')
        [ "$state" != COMPLETED ] || break
        sleep 1
    done
    printf 'wifi_supplicant_state=%s\n' "${state:-unknown}"
    # Never give up: wpa_supplicant keeps scanning and udhcpc keeps asking, so a late AP or a
    # dropped link recovers on its own. udhcpc stays running to renew the lease.
    cat >"$edge/udhcpc.sh" <<'DHCP'
#!/bin/sh
case "$1" in
bound|renew)
    /run/lisa/bin/busybox ifconfig "$interface" "$ip" netmask "${subnet:-255.255.255.0}" up || exit 1
    gateway=${router%% *}
    if [ -n "$gateway" ]; then
        /run/lisa/bin/busybox route add default gw "$gateway" dev "$interface" 2>/dev/null || true
        printf '%s\n' "$gateway" >/run/lisa/edge/gateway
    fi
    if [ -n "$dns" ]; then
        printf '%s\n' "$dns" >/run/lisa/edge/dns
        printf 'nameserver %s\n' $dns >/etc/resolv.conf
    fi
    echo bound >/run/lisa/edge/dhcp.status
    ;;
deconfig|leasefail|nak)
    echo waiting >/run/lisa/edge/dhcp.status
    /run/lisa/bin/busybox ifconfig "$interface" 0.0.0.0 up
    ;;
esac
DHCP
    chmod 0700 "$edge/udhcpc.sh"
    "$bb" udhcpc -i "$iface" -s "$edge/udhcpc.sh" -f -R -t 6 -T 3 -A 5 </dev/null >"$edge/dhcp.private" 2>&1 &
    echo $! >"$edge/udhcpc.pid"
    for i in $(seq 1 90); do
        [ "$(cat "$edge/dhcp.status" 2>/dev/null)" = bound ] && break
        sleep 1
    done
    if [ "$state" = COMPLETED ]; then echo wifi_association=pass; else echo wifi_association=retrying; fi
    if [ "$(cat "$edge/dhcp.status" 2>/dev/null)" != bound ]; then
        echo wifi_dhcp=retrying
        status wifi.status "Wi-Fi" "Waiting for address"
        return
    fi
    echo wifi_dhcp=bound
    if [ -r "$edge/gateway" ]; then
        "$bb" ping -I "$iface" -c 2 -W 3 "$(cat "$edge/gateway")" >/dev/null 2>&1
        printf 'wifi_gateway_ping_rc=%s\n' "$?"
    fi
    if [ -r "$edge/dns" ]; then
        dns=$(cat "$edge/dns")
        "$bb" timeout 8 "$bb" nslookup example.com "${dns%% *}" >/dev/null 2>&1
        printf 'wifi_dns_lookup_rc=%s\n' "$?"
    fi
    status wifi.status "Wi-Fi associated" "DHCP lease acquired"
}
hardware() {
    core=$(grep -c '^processor' /proc/cpuinfo)
    bat=Unavailable
    charge=Unavailable
    for p in /sys/class/power_supply/*; do
        [ "$(cat "$p/type" 2>/dev/null)" = Battery ] || continue
        bat=$(cat "$p/capacity" 2>/dev/null || echo Unavailable)
        case "$bat" in *[!0-9]*|'') bat=Unavailable ;; *) bat="$bat%" ;; esac
        charge=$(cat "$p/status" 2>/dev/null || echo Unavailable)
        break
    done
    zones=0
    for p in /sys/class/thermal/thermal_zone*/temp; do [ ! -r "$p" ] || zones=$((zones+1)); done
    brightness=Unavailable
    for p in /sys/class/backlight/*/actual_brightness; do
        [ -r "$p" ] || continue
        brightness=$(cat "$p" 2>/dev/null || echo Unavailable)
        break
    done
    temps=''
    for p in /sys/class/thermal/thermal_zone*/temp; do
        [ -r "$p" ] || continue
        type=$(cat "${p%/temp}/type" 2>/dev/null)
        case "$type" in *cpu*|*CPU*|*soc*|*battery*)
            val=$(cat "$p")
            temps="$temps$(awk -v n="$type" -v t="$val" 'BEGIN { if(t >= 1000 && t <= 180000) printf "\n%s   %.1f °C",n,t/1000 }')"
            [ "$(printf '%s' "$temps" | wc -l)" -lt 5 ] || break
            ;;
        esac
    done
    clock=Unavailable
    if [ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq ]; then
        clock=$(awk '$1 > 0 {printf "%.0f MHz", $1 / 1000}' /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq)
    fi
    status cpu.status "CPU cores   $core" "CPU 0 frequency   ${clock:-Unavailable}"
    status power.status "Battery   $bat" "Charging   $charge" "Backlight level   $brightness"
    status thermal.status "Readable thermal sensors   $zones$temps"
}

case "$1" in
    oci) oci >"$edge/oci.proof" 2>&1; cat "$edge/oci.proof" >>"$report"; echo oci_probe_complete=1 >>"$report" ;;
    wifi)
        wifi >"$edge/wifi.proof" 2>&1
        cat "$edge/wifi.proof" >>"$report"
        echo wifi_probe_complete=1 >>"$report"
        wifi_connect >"$edge/wifi-connect.proof" 2>&1
        cat "$edge/wifi-connect.proof" >>"$report"
        echo wifi_association_complete=1 >>"$report"
        ;;
    hardware) while :; do hardware; sleep 8; done ;;
esac
