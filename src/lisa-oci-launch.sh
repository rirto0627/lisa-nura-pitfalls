#!/bin/sh
set -u
run=/run/lisa
edge=$run/edge
bb=$run/bin/busybox
report=/boot/lisa-native-boot-v1.log
socket=$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY
chmod 0711 "$run/wayland"
chgrp 65534 "$socket"
chmod 0770 "$socket"
chmod 0700 "$edge/ui"
chown 65534:65534 "$edge/ui"
ls -ld /run "$run" "$run/wayland" "$socket" "$edge" "$edge/ui" >>"$report"
# SSH (key-only) for remote Docker management
grep -q '^root:' /etc/passwd 2>/dev/null || echo 'root:x:0:0:root:/root:/bin/sh' >>/etc/passwd
printf '/bin/sh\n/bin/ash\n' >/etc/shells
mkdir -p /root/.ssh /etc/dropbear
chmod 0700 /root /root/.ssh
cp /usr/share/lisa-oci/authorized_keys /root/.ssh/authorized_keys && chmod 0600 /root/.ssh/authorized_keys
printf 'export DOCKER_HOST=unix://%s/docker.sock\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\n' "$edge" >/root/.profile
cat >/usr/sbin/lisa-fastboot <<'X'
#!/bin/sh
# reboot into the bootloader (fastboot); runs detached so the SSH session can close first
sync
echo settings_fastboot_requested=1 >>/boot/lisa-native-boot-v1.log 2>/dev/null
/run/lisa/return >/dev/null 2>&1 &
echo "rebooting to bootloader in 2s"
X
chmod 0755 /usr/sbin/lisa-fastboot
# fixed host key: generated once on the phone, kept on the microSD boot partition (never in the image)
mkdir -p /boot/lisa-settings
hk=/boot/lisa-settings/dropbear_ed25519_host_key
if [ -s "$hk" ]; then
    cp "$hk" /etc/dropbear/dropbear_ed25519_host_key; hkstate=loaded
elif /usr/bin/dropbearkey -t ed25519 -f /etc/dropbear/dropbear_ed25519_host_key >/dev/null 2>&1; then
    cp /etc/dropbear/dropbear_ed25519_host_key "$hk" && sync; hkstate=generated
else
    hkstate=failed
fi
chmod 0600 /etc/dropbear/dropbear_ed25519_host_key "$hk" 2>/dev/null
echo "settings_ssh_hostkey=$hkstate" >>"$report"
/usr/sbin/dropbear -r /etc/dropbear/dropbear_ed25519_host_key -s -g -E -p 22 2>"$edge/dropbear.log" &
sleep 1
echo "settings_ssh=dropbear pid=$(pidof dropbear 2>/dev/null | tr ' ' ,) key=$(wc -l </root/.ssh/authorized_keys)" >>"$report"
# the phone has no battery-backed clock (boots at 1970): sync time once Wi-Fi has a lease, TLS needs it
(
    for i in $(seq 1 60); do
        [ "$(cat "$edge/dhcp.status" 2>/dev/null)" = bound ] && break
        sleep 3
    done
    ok=0
    for try in 1 2 3 4 5; do
        if timeout 25 /usr/bin/ntpd -n -q -p pool.ntp.org -p time.cloudflare.com >/dev/null 2>&1; then ok=1; break; fi
        sleep 5
    done
    echo "settings_ntp=$ok date=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"$report"
) &
mkdir -p /boot/lisa-settings
for n in brightness lang; do [ -f "/boot/lisa-settings/$n" ] && cp "/boot/lisa-settings/$n" "$edge/ui/$n"; done
chown -R 65534:65534 "$edge/ui"
echo "settings_loaded=$(cat /boot/lisa-settings/brightness 2>/dev/null || echo none)/$(cat /boot/lisa-settings/lang 2>/dev/null || echo none)" >>"$report"
bl=$(ls -d /sys/class/backlight/* 2>/dev/null | head -1)
echo "settings_backlight=${bl:-none} max=$(cat "$bl/max_brightness" 2>/dev/null)" >>"$report"
(
    last=; stable=0; lastsig=x
    while :; do
        sig="$(cat "$edge/ui/brightness" 2>/dev/null)|$(cat "$edge/ui/lang" 2>/dev/null)"
        [ "$sig" = "$lastsig" ] || { lastsig=$sig; stable=0; }
        if [ "$stable" = 2 ]; then
            for n in brightness lang; do
                sv=$(cat "$edge/ui/$n" 2>/dev/null)
                if [ -n "$sv" ] && [ "$sv" != "$(cat /boot/lisa-settings/$n 2>/dev/null)" ]; then
                    echo "$sv" >"/boot/lisa-settings/$n" && sync && echo "settings_saved_$n=$sv" >>"$report"
                fi
            done
        fi
        stable=$((stable + 1)); [ "$stable" -le 3 ] || stable=3
        v=$(cat "$edge/ui/brightness" 2>/dev/null)
        case "$v" in
            ''|*[!0-9]*) ;;
            *) if [ "$v" != "$last" ] && [ -n "$bl" ]; then
                   max=$(cat "$bl/max_brightness"); [ "$v" -ge 10 ] || v=10; [ "$v" -le 100 ] || v=100
                   echo $((max * v / 100)) >"$bl/brightness" && echo "settings_brightness_applied=$v actual=$(cat "$bl/actual_brightness" 2>/dev/null)" >>"$report"
                   last=$v; stable=0
               fi ;;
        esac
        sleep 1
    done
) &
( while :; do /usr/sbin/python3 /usr/share/lisa-oci/agent.py >>"$edge/agent.log" 2>&1; echo agent_restarted >>"$edge/agent.log"; sleep 5; done ) </dev/null >/dev/null 2>&1 &
HOME="$edge/ui" XDG_RUNTIME_DIR="$edge/ui" WAYLAND_DISPLAY="$socket" GDK_BACKEND=wayland NO_AT_BRIDGE=1 \
    GTK_IM_MODULE=gtk-im-context-simple WAYLAND_DEBUG=client \
    /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
    /usr/bin/lisa-dashboard >"$edge/dashboard.out" 2>"$edge/wayland.log" &
pid=$!
for i in $(seq 1 32); do
    grep -q 'dashboard_stage=gtk_wayland_mapped' "$edge/dashboard.out" && break
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.25
done
if grep -q 'dashboard_stage=gtk_wayland_mapped' "$edge/dashboard.out"; then
    head -1 "$edge/dashboard.out" >>"$report"
else
    echo dashboard_stage=launch_unverified >>"$report"
    head -2 "$edge/dashboard.out" >>"$report"
    tail -12 "$edge/wayland.log" >>"$report"
fi
