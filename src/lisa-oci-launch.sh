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
echo "settings_ssh_keys=$(wc -l </root/.ssh/authorized_keys)" >>"$report"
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
# idle cores should clock down: the phone runs plugged in around the clock
for g in /sys/devices/system/cpu/cpufreq/policy*/scaling_governor; do echo schedutil >"$g" 2>/dev/null; done
echo "settings_governor=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor 2>/dev/null)" >>"$report"
start_dashboard() {
    HOME="$edge/ui" XDG_RUNTIME_DIR="$edge/ui" WAYLAND_DISPLAY="$socket" GDK_BACKEND=wayland NO_AT_BRIDGE=1 \
        GTK_IM_MODULE=gtk-im-context-simple \
        /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
        /usr/bin/lisa-dashboard </dev/null >>"$edge/dashboard.out" 2>>"$edge/wayland.log" &
    echo $! >"$edge/dashboard.pid"
}
alive() { p=$(cat "$edge/$1.pid" 2>/dev/null); [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }
# Keep the long-running services alive. Each restart is reported to the agent, which turns it into an event.
# ponytail: 5 s pid polling; weston and the agent's own loop are not covered here.
keep() {
    ssh_seen=0; n=0
    while :; do
        if [ "$(cat /boot/lisa-settings/ssh_off 2>/dev/null)" = 1 ]; then
            ssh_seen=0
        elif ! alive dropbear; then
            [ "$ssh_seen" = 0 ] || echo SSH >>"$edge/restarts"
            /usr/sbin/dropbear -r /etc/dropbear/dropbear_ed25519_host_key -s -g -E -p 22 -P "$edge/dropbear.pid" 2>>"$edge/dropbear.log"
            ssh_seen=1; sleep 1
        fi
        alive dashboard || { echo panel >>"$edge/restarts"; start_dashboard; }
        # ntpd stays resident, so a router that comes back late still sets the clock
        if [ "$(cat "$edge/dhcp.status" 2>/dev/null)" = bound ] && ! alive ntpd; then
            /usr/bin/ntpd -n -p pool.ntp.org -p time.cloudflare.com </dev/null >/dev/null 2>&1 &
            echo $! >"$edge/ntpd.pid"
        fi
        # udhcpc.pid appears once the boot-time Wi-Fi bring-up is finished; only then take over
        iface=$(cat "$edge/wifi.iface" 2>/dev/null)
        conf=/boot/lisa-settings/wifi-private.conf
        if [ -n "$iface" ] && [ -s "$edge/udhcpc.pid" ]; then
            if ! "$bb" pidof wpa_supplicant >/dev/null && [ -s "$conf" ]; then
                echo Wi-Fi >>"$edge/restarts"
                /sbin/wpa_supplicant -B -Dnl80211 -i "$iface" -c "$conf" >>"$edge/wpa.private" 2>&1
            fi
            if ! alive udhcpc; then
                echo DHCP >>"$edge/restarts"
                "$bb" udhcpc -i "$iface" -s "$edge/udhcpc.sh" -f -R -t 6 -T 3 -A 5 </dev/null >>"$edge/dhcp.private" 2>&1 &
                echo $! >"$edge/udhcpc.pid"
            fi
        fi
        # /run is RAM: no log may grow without bound
        n=$((n + 1))
        if [ "$n" -ge 12 ]; then
            n=0
            for f in "$edge"/*.log "$edge"/*.out "$edge"/*.private; do
                case "$f" in */scan.private) continue ;; esac
                [ -f "$f" ] && [ "$("$bb" stat -c %s "$f")" -gt 1048576 ] && : >"$f"
            done
        fi
        sleep 5
    done
}
: >"$edge/dashboard.out"
start_dashboard
pid=$(cat "$edge/dashboard.pid")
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
keep </dev/null >/dev/null 2>&1 &
