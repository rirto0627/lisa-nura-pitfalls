#!/bin/sh
PATH=/sbin:/bin:/usr/sbin:/usr/bin
export PATH LC_ALL=C
result=/boot/lisa-native-boot-v1.log
exec >>"$result" 2>&1
echo 'stage=NURA_PID1'
printf 'pid1='
tr '\000' ' ' </proc/1/cmdline
printf '\n'
uname -a
grep -E '^(NAME|VERSION|ID)=' /etc/os-release
awk '$5 == "/" || $5 == "/mnt/lisa-sd-root" {print}' /proc/self/mountinfo
rc_failed=0
for level in sysinit boot default; do
    /sbin/openrc "$level"
    result_code=$?
    printf 'openrc_%s_rc=%s\n' "$level" "$result_code"
    [ "$result_code" -eq 0 ] || rc_failed=1
done
printf 'runlevel='
/bin/rc-status --runlevel
if [ "$rc_failed" -eq 0 ]; then
    echo 'stage=OPENRC_DEFAULT'
else
    echo 'stage=OPENRC_ERRORS'
fi
sync
if [ "$rc_failed" -eq 0 ]; then
    /run/lisa/oci-services || echo oci_services=failed
    /run/lisa/desktop || { echo "desktop_stage=fallback_color_bars"; /run/lisa/display; }
fi
sync
