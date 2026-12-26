#!/bin/sh
set -u
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
run=/run/lisa
edge=$run/edge
bb=$run/bin/busybox
export DOCKER_HOST=unix://$edge/docker.sock
export DOCKER_CONFIG=$edge/docker-client
mkdir -p "$DOCKER_CONFIG" "$edge/docker-bin"
# /dev/kmsg was never created, so dmesg and every kernel log reader came up empty
[ -c /dev/kmsg ] || { rm -f /dev/kmsg; "$bb" mknod -m 600 /dev/kmsg c 1 11; }
# The RTC runs off the battery but holds no date: add the offset saved after the last network time sync,
# so containers and logs get the right time even before (or without) the network.
restore_clock() {
    rtc=$(cat /sys/class/rtc/rtc0/since_epoch 2>/dev/null)
    off=$(cat /boot/lisa-settings/rtc_offset 2>/dev/null)
    case "$rtc" in ''|*[!0-9]*) return 0 ;; esac
    case "$off" in ''|0*|*[!0-9]*) return 0 ;; esac
    [ "$(date +%s)" -lt 1767225600 ] && [ $((rtc + off)) -ge 1767225600 ] || return 0   # a reset RTC gives an old date
    date -s "@$((rtc + off))" >/dev/null && echo "clock_restored=$(date -u +%FT%TZ)"
}
restore_clock
status() { printf '%s\n' "$@" >"$edge/oci.status.new"; mv "$edge/oci.status.new" "$edge/oci.status"; }
if [ -x /usr/sbin/iptables-legacy ]; then
    for command in iptables iptables-save iptables-restore ip6tables ip6tables-save ip6tables-restore; do
        case "$command" in
            *-save) target=${command%-save}-legacy-save;;
            *-restore) target=${command%-restore}-legacy-restore;;
            *) target=$command-legacy;;
        esac
        [ ! -x "/usr/sbin/$target" ] || ln -sf "/usr/sbin/$target" "$edge/docker-bin/$command"
    done
    export PATH="$edge/docker-bin:$PATH"
fi
printf 'docker_client_version='
docker --version
printf 'docker_cgroup_controllers='
cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null || true
if [ ! -d /sys/fs/cgroup ]; then mkdir -p /sys/fs/cgroup; fi
if ! grep -Eq ' - cgroup2? ' /proc/self/mountinfo; then
    "$bb" mount -t cgroup2 none /sys/fs/cgroup
    printf 'docker_cgroup_mount_rc=%s\n' "$?"
fi
if grep -qw cpu /sys/fs/cgroup/cgroup.controllers 2>/dev/null; then echo docker_cpu_controller=1; else echo docker_cpu_controller=0; fi
status "Docker Engine" "Starting local daemon"
# Persistent data: the phone's userdata partition, formatted once by hand with label LISADATA.
# Never format at boot: if Android ever reclaims the partition, leave it alone and fall back to RAM.
data=/var/lib/lisa-data
mkdir -p "$data"
if ! grep -q " $data " /proc/mounts; then
    for u in /sys/class/block/sd*/uevent; do
        grep -qx 'PARTNAME=userdata' "$u" 2>/dev/null || continue
        d=$(dirname "$u")
        node=/dev/lisa-userdata   # /run is mounted nodev
        [ -b "$node" ] || "$bb" mknod -m 600 "$node" b "$(cut -d: -f1 "$d/dev")" "$(cut -d: -f2 "$d/dev")"
        [ "$(blkid -o value -s LABEL "$node" 2>/dev/null)" = LISADATA ] || break
        e2fsck -p "$node" >/dev/null 2>&1
        rc=$?
        echo "e2fsck_rc=$rc"
        echo "$rc" >"$edge/e2fsck.rc"   # the agent turns 4 and up into an event
        mount -t ext4 -o noatime "$node" "$data"
        break
    done
fi
if grep -q " $data " /proc/mounts; then
    root=$data/docker driver=overlay2
    echo docker_data=internal
else
    root=/var/lib/lisa-docker driver=vfs
    echo docker_data=ram
fi
mkdir -p "$root"
# zram swap so --memory-swap limits have something behind them
if [ ! -b /dev/zram0 ] && [ -r /sys/block/zram0/dev ]; then
    zdev=$(cat /sys/block/zram0/dev)
    "$bb" mknod -m 600 /dev/zram0 b "${zdev%:*}" "${zdev#*:}"
fi
if [ -b /dev/zram0 ] && ! grep -q zram0 /proc/swaps; then
    echo 268435456 >/sys/block/zram0/disksize
    "$bb" mkswap /dev/zram0 >/dev/null 2>&1 && "$bb" swapon /dev/zram0 2>/dev/null
fi
# Run dockerd in a child cgroup so memory.swap.max exists for its swap-limit detection.
mkdir -p /sys/fs/cgroup/lisa-docker
for c in cpu cpuset io memory pids; do echo "+$c" >/sys/fs/cgroup/cgroup.subtree_control 2>/dev/null; done
rm -f "$edge/docker.pid"
/bin/sh -c 'echo $$ >/sys/fs/cgroup/lisa-docker/cgroup.procs; exec dockerd --host "$0" --data-root "$2" --exec-root "$1/docker-exec" --pidfile "$1/docker.pid" --storage-driver "$3" --ip 0.0.0.0 --log-level warn --log-opt max-size=5m --log-opt max-file=2' \
    "$DOCKER_HOST" "$edge" "$root" "$driver" </dev/null >>"$edge/dockerd.private" 2>&1 &
for attempt in $(seq 1 60); do
    docker info >/dev/null 2>&1 && { echo docker_daemon=pass; exit 0; }
    sleep 1
done
echo docker_daemon=failed
tail -12 "$edge/dockerd.private" | cut -c 1-200
exit 1
