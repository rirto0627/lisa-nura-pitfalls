#!/bin/sh
set -u
export LC_ALL=C
run=/run/lisa
bb=$run/bin/busybox
report=/boot/lisa-native-boot-v1.log
exec >>"$report" 2>&1
echo desktop_stage=prepare_legacy_kms
"$bb" tar -xzf "$run/weston.tar.gz" -C / || exit 1
mkdir -p "$run/firmware" /dev/dri /dev/input /run/udev/rules.d "$run/wayland"
chmod 0700 "$run/wayland"
if [ -w /sys/module/firmware_class/parameters/path ]; then
    printf '%s\n' "$run/firmware" >/sys/module/firmware_class/parameters/path
fi

/sbin/modprobe msm_drm dsi_display0=qcom,mdss_dsi_k9d_36_02_0a_dsc_cmd: || exit 1
/sbin/modprobe xiaomi_touch || exit 1
/sbin/modprobe goodix_core || exit 1

touch=""
for attempt in $(seq 1 32); do
    for request in /sys/class/firmware/goodix*cfg*/loading; do
        [ -w "$request" ] || continue
        parent=${request%/loading}
        name=${parent##*/}
        [ -r "$run/firmware/$name" ] || continue
        if printf '1\n' >"$request" && cat "$run/firmware/$name" >"$parent/data"; then
            if printf '0\n' >"$request"; then printf 'touch_config_supplied=%s\n' "$name"; fi
        else
            printf '%s\n' -1 >"$request" || true
        fi
    done
    for request in /sys/class/firmware/goodix*fw*/loading; do
        [ ! -w "$request" ] || printf '%s\n' -1 >"$request"
    done
    for event in /sys/class/input/event*; do
        [ -r "$event/device/name" ] || continue
        [ "$(cat "$event/device/name")" = goodix_ts ] || continue
        eventdev=$(cat "$event/dev")
        touch="/dev/input/${event##*/}"
        [ -c "$touch" ] || "$bb" mknod -m 600 "$touch" c "${eventdev%:*}" "${eventdev#*:}"
        break
    done
    [ -z "$touch" ] || break
    sleep 0.5
done
if [ -n "$touch" ]; then
    printf 'touch_device=goodix_ts %s\n' "$touch"
    printf '%s\n' 'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="goodix_ts", ENV{ID_INPUT}="1", ENV{ID_INPUT_TOUCHSCREEN}="1", TAG+="seat"' >/run/udev/rules.d/90-lisa-touch.rules
    /usr/bin/evtest "$touch" </dev/null >"$run/evtest.log" 2>&1 &
else
    echo touch_stage=no_goodix_input_node
    dmesg | grep -Ei 'GTP-|goodix_core|gt9897' | tail -13
fi

panel=/sys/class/drm/card0-DSI-1
for attempt in $(seq 1 12); do
    [ ! -r "$panel/status" ] || [ "$(cat "$panel/status")" != connected ] || break
    sleep 0.5
done
if [ ! -r "$panel/modes" ] || ! head -1 "$panel/modes" | grep -Eq '^1080x2400x60x'; then
    echo desktop_stage=no_native_60hz_panel
    exit 1
fi
printf 'display_modes='
tr '\n' ' ' <"$panel/modes"
printf '\n'
for dev in /sys/class/drm/card0 /sys/class/drm/renderD128; do
    [ -r "$dev/dev" ] || continue
    id=$(cat "$dev/dev")
    node="/dev/dri/${dev##*/}"
    [ -c "$node" ] || "$bb" mknod -m 600 "$node" c "${id%:*}" "${id#*:}"
done

udevd --daemon 2>"$run/udevd.log" || cat "$run/udevd.log"
udevadm trigger --action=add --subsystem-match=drm || true
udevadm trigger --action=add --subsystem-match=input || true
udevadm settle --timeout=4 || true
if [ -n "$touch" ]; then
    udevadm info --query=property --name="$touch" | grep -E '^(ID_INPUT|ID_SEAT|DEVNAME)' | head -12
fi

export XDG_RUNTIME_DIR="$run/wayland"
export WAYLAND_DISPLAY=lisa-0
export SEATD_VTBOUND=0
export SEATD_SOCK=/run/seatd.sock
export LIBSEAT_BACKEND=seatd
export WESTON_DISABLE_ATOMIC=1
export WESTON_DISABLE_GBM_MODIFIERS=1
/usr/bin/seatd -g root >"$run/seatd.log" 2>&1 &
for attempt in $(seq 1 15); do
    [ ! -S "$SEATD_SOCK" ] || break
    sleep 0.2
done

cat >"$run/weston.ini" <<'INI'
[core]
shell=desktop-shell.so
xwayland=false
idle-time=0

[shell]
background-color=0xff173043
panel-color=0xff203c4e
panel-position=top
clock-format=minutes

[output]
name=DSI-1
mode=1080x2400@60
scale=2
transform=rotate-90

[output]
name=Virtual-1
mode=off
INI

LD_PRELOAD="$run/unique-plane-formats.so" /usr/bin/weston -B drm --renderer=pixman --drm-device=card0 --continue-without-input -i 0 -S "$WAYLAND_DISPLAY" -c "$run/weston.ini" --log="$run/weston.log"     >"$run/weston-stderr.log" 2>&1 &
weston_pid=$!
for attempt in $(seq 1 28); do
    if [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ] && [ "$(cat "$panel/enabled")" = enabled ]; then
        break
    fi
    kill -0 "$weston_pid" 2>/dev/null || break
    sleep 0.25
done
if [ ! -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ] || [ "$(cat "$panel/enabled")" != enabled ]; then
    printf 'desktop_stage=weston_failed\n'
    tail -23 "$run/weston.log" "$run/weston-stderr.log" "$run/seatd.log" 2>/dev/null
    kill "$weston_pid" 2>/dev/null || true
    exit 1
fi
echo desktop_stage=weston_drm_active
grep -Ei 'using seat|using pixman|pixman renderer|output .*mode|1080x2400|touch|libinput' "$run/weston.log" | tail -13
/run/lisa/edge-launch
sync
exit 0
