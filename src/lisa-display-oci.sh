#!/bin/sh
set -u
export LC_ALL=C
bb=/run/lisa/bin/busybox
modetest=/run/lisa/modetest
log=/boot/lisa-native-boot-v1.log
exec >>"$log" 2>&1
echo 'display_stage=load_stock_drm'
if ! grep -q '^msm_drm ' /proc/modules; then
    /sbin/modprobe msm_drm dsi_display0=qcom,mdss_dsi_k9d_36_02_0a_dsc_cmd:
    mod_rc=$?
    printf 'display_module_rc=%s\n' "$mod_rc"
    if [ "$mod_rc" -ne 0 ]; then
        dmesg | grep -Ei 'msm_drm|mdss|sde|dsi|panel|unknown symbol|probe deferr' | tail -14
        exit "$mod_rc"
    fi
fi

abort=0
for poll in $(seq 1 24); do
    for attr in /sys/class/firmware/dsi_prop/loading /sys/devices/platform/soc/*dsi-display-primary*/dsi_prop/loading; do
        if [ -w "$attr" ] && printf '%s\n' -1 >"$attr"; then
            printf 'optional_dsi_prop_aborted=%s\n' "$attr"
            abort=1
            break
        fi
    done
    [ "$abort" -eq 0 ] || break
    [ ! -r /sys/class/drm/card0-DSI-1/status ] || break
    sleep 0.25
done
[ "$abort" -ne 0 ] || ls -l /sys/class/firmware
dsi=/sys/class/drm/card0-DSI-1
for try in $(seq 1 16); do
    if [ -r "$dsi/status" ] && [ "$(cat "$dsi/status")" = connected ]; then
        break
    fi
    sleep 1
done
if [ ! -r "$dsi/status" ] || [ "$(cat "$dsi/status")" != connected ]; then
    echo 'display_stage=no_connected_dsi'
    ls -l /sys/class/drm
    dmesg | grep -Ei 'msm_drm|mdss|sde|dsi|panel|probe deferr' | tail -14
    exit 1
fi
if ! grep -Eq '^1080x2400x60x' "$dsi/modes"; then
    echo 'display_stage=unexpected_panel_modes'
    cat "$dsi/modes"
    exit 1
fi
printf 'display_modes='
tr '\n' ' ' <"$dsi/modes"
printf '\n'
major_minor=$(cat /sys/class/drm/card0/dev)
mkdir -p /dev/dri
if [ ! -c /dev/dri/card0 ]; then
    "$bb" mknod -m 600 /dev/dri/card0 c "${major_minor%:*}" "${major_minor#*:}" || exit 1
fi

"$modetest" -M msm_drm -c >/run/lisa/connectors.log 2>&1
link=$(awk '$3 == "connected" && $4 == "DSI-1" && $1 ~ /^[0-9]+$/ {print $1; exit}' /run/lisa/connectors.log)
if [ -z "$link" ]; then
    echo 'display_stage=drm_query_failed'
    head -25 /run/lisa/connectors.log
    exit 1
fi
printf 'display_connector=DSI-1(%s)\n' "$link"
fifo=/run/lisa/pattern.stdin
"$bb" mkfifo -m 600 "$fifo" || exit 1

if ! head -1 "$dsi/modes" | grep -Eq '^1080x2400x60x'; then
    echo 'display_stage=mode_zero_not_native_60hz'
    exit 1
fi
pattern_log=/run/lisa/modetest.log
run_pattern() {
    "$modetest" -M msm_drm "$@" -F smpte,smpte -s "${link}:#0@XR24" \
        3<>"$fifo" <&3 >"$pattern_log" 2>&1 &
    pattern_pid=$!
    for poll in $(seq 1 15); do
        if kill -0 "$pattern_pid" 2>/dev/null && [ "$(cat "$dsi/enabled")" = enabled ]; then
            return 0
        fi
        kill -0 "$pattern_pid" 2>/dev/null || break
        sleep 0.2
    done
    kill "$pattern_pid" 2>/dev/null || true
    wait "$pattern_pid" 2>/dev/null || true
    head -15 "$pattern_log"
    return 1
}

displayed=0
echo 'display_stage=atomic_native_mode_zero'
if run_pattern -a; then
    displayed=1
else
    echo 'display_stage=legacy_native_mode_zero'
    if run_pattern; then displayed=1; fi
fi
if [ "$displayed" -eq 1 ]; then
    path=/sys/class/backlight/panel0-backlight
    if [ -r "$path/max_brightness" ] && [ -w "$path/brightness" ] &&
       [ "$(cat "$path/brightness")" = 0 ]; then
        max=$(cat "$path/max_brightness")
        [ "$max" -lt 10 ] || printf '%s\n' "$((max / 5))" >"$path/brightness"
    fi
    printf 'display_stage=connector_enabled_mode_0\n'
    printf 'connector_enabled='
    cat "$dsi/enabled"
    for j in "$path/brightness" "$path/actual_brightness"; do
        [ ! -r "$j" ] || { printf '%s=' "${j##*/}"; cat "$j"; }
    done
    if [ ! -r /sys/kernel/debug/dri/0/state ]; then
        mount -t debugfs -o ro,nosuid,nodev,noexec debugfs /sys/kernel/debug 2>/dev/null || true
    fi
    if [ -r /sys/kernel/debug/dri/0/state ]; then
        grep -E 'active=|mode:.*(1080x2400|60)' /sys/kernel/debug/dri/0/state | head -14
    fi
    head -10 "$pattern_log"
else
    echo 'display_stage=connector_not_enabled'
fi
dmesg | grep -Ei 'drm.*(error|failed|init)|dsi.*(error|failed)|sde.*(error|failed)' | tail -10
[ "$displayed" -eq 1 ]
