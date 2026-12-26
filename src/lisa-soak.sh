#!/bin/bash
# Long tests, run on the PC (Git Bash or Linux). reboot, crash and hold ask before they start.
#   lisa-soak.sh <host> reboot N              clean restarts; SSH, HTTPS and Docker must return in time
#   lisa-soak.sh <host> crash N               forced restarts (sysrq b) while a test container writes
#   lisa-soak.sh <host> hold N                same check, but you hold the power button (real power cut)
#   lisa-soak.sh <host> watch [seconds] [n]   log /run, temperature, memory and restart events (600 s, forever)
# The boot slot must be marked successful, or repeated restarts drop the phone into Android.
set -uo pipefail
usage() { sed -n '3,6s/^# *//p' "$0" >&2; exit 2; }
die() { echo "FAIL: $*" >&2; exit 1; }
[ $# -ge 2 ] || usage
host=$1 mode=$2 count=${3:-}
limit=${LISA_TIMEOUT:-180}   # seconds for the phone to come back
settle=${LISA_SETTLE:-10}    # seconds of writing before each forced restart

pre='export DOCKER_HOST=unix:///run/lisa/edge/docker.sock; '
run() { MSYS_NO_PATHCONV=1 ssh -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 "root@$host" "$pre$1" </dev/null; }
boot_id() { run 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null; }
confirm() {
    echo "$1"
    read -r -p "Type the host ($host) to start: " answer || answer=
    [ "$answer" = "$host" ] || die "cancelled"
}
# wait for a new boot with SSH, HTTPS and Docker; $1 = previous boot id, $2 = seconds allowed
back() {
    local start=$SECONDS id
    while [ $((SECONDS - start)) -le "$2" ]; do
        if id=$(boot_id) && [ -n "$id" ] && [ "$id" != "$1" ] &&
           curl -ks --max-time 5 -o /dev/null "https://$host/" && run 'docker info >/dev/null 2>&1'; then
            echo "back after $((SECONDS - start)) s"
            return 0
        fi
        sleep 1
    done
    return 1
}
fsck_errors() { run 'cat /run/lisa/edge/e2fsck.rc 2>/dev/null | grep -cv "^[0-3]$"; grep -o "unrepaired errors" /boot/lisa-settings/events.json | wc -l' | tr '\n' ' '; }

case $mode in
reboot)
    [[ $count =~ ^[1-9][0-9]*$ ]] || usage
    confirm "This restarts $host $count times; every service is interrupted."
    for i in $(seq 1 "$count"); do
        old=$(boot_id) && [ -n "$old" ] || die "no SSH before restart $i"
        # like the agent's own restart: let dockerd stop the containers first
        run "setsid sh -c 'p=\$(cat /run/lisa/edge/docker.pid); kill \$p; n=0; while [ -e /proc/\$p ] && [ \$n -lt 30 ]; do sleep 1; n=\$((n+1)); done; sync; /sbin/reboot -f' >/dev/null 2>&1 </dev/null &" || true
        echo -n "restart $i/$count: "
        back "$old" "$limit" || die "restart $i: not back within $limit s"
    done
    echo "PASS: $count restarts" ;;
crash | hold)
    [[ $count =~ ^[1-9][0-9]*$ ]] || usage
    run 't=$(cat /boot/lisa-settings/backup_ok 2>/dev/null); [ -n "$t" ] && [ $(($(date +%s) - t)) -lt 129600 ]' ||
        die "no successful backup in the last 36 hours; run lisa-backup.sh first"
    confirm "This cuts power to $host $count times while it writes. Unsaved data in other containers can be lost."
    name=lisa-soak-$(date +%Y%m%d%H%M%S)
    writer='echo >>/data/seq; i=$(grep "^[0-9][0-9]*$" /data/seq | tail -n 1); i=${i:-0}; while :; do i=$((i+1)); echo $i >>/data/seq && fsync /data/seq && echo $i; sleep 0.2; done'
    run "docker run -d --name $name --restart unless-stopped -v $name:/data alpine sh -c '$writer' >/dev/null" || die "cannot start the test container"
    acked=0
    for i in $(seq 1 "$count"); do
        sleep "$settle"
        now=$(run "docker logs --tail 1 $name") && [[ $now =~ ^[0-9]+$ ]] && [ "$now" -gt "$acked" ] || die "round $i: the test container is not writing"
        acked=$now
        old=$(boot_id) && [ -n "$old" ] || die "no SSH before round $i"
        errors=$(fsck_errors)
        if [ "$mode" = crash ]; then
            run '(sleep 1; echo b >/proc/sysrq-trigger) >/dev/null 2>&1 </dev/null &' || true
            wait_for=$limit
        else
            echo "NOW hold the power button until the phone restarts"
            wait_for=$((limit + 120))
        fi
        echo -n "round $i/$count ($acked confirmed): "
        back "$old" "$wait_for" || die "round $i: not back within $wait_for s"
        data=
        for try in 1 2 3 4 5 6; do
            data=$(run "docker exec $name cat /data/seq") && break
            sleep 2
        done
        missing=$(printf '%s\n' "$data" | awk -v n="$acked" '/^[0-9]+$/ && $1 >= 1 && $1 <= n && !seen[$1]++ { c++ } END { print n - c }')
        [ "$missing" = 0 ] || die "round $i: $missing confirmed writes are missing (container $name is kept)"
        [ "$(fsck_errors)" = "$errors" ] || die "round $i: e2fsck reported unrepaired errors"
    done
    run "docker rm -f $name >/dev/null && docker volume rm $name >/dev/null" || echo "remove $name by hand"
    echo "PASS: $count forced restarts, no confirmed write lost" ;;
watch)
    every=${3:-600} rounds=${4:-0} n=0 seen=
    log=lisa-soak-watch-$(date +%Y%m%d-%H%M%S).log
    echo "logging to $log"
    while :; do
        line=$(run 'echo "boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) up=$(cut -d. -f1 /proc/uptime) run_kb=$(df -Pk /run | tail -1 | awk "{print \$3}") temp=$(for z in /sys/class/thermal/thermal_zone*; do case $(cat $z/type) in *cpu*|*CPU*|*charger_therm*) cat $z/temp ;; esac; done 2>/dev/null | sort -n | tail -1) avail_kb=$(grep MemAvailable /proc/meminfo | tr -dc 0-9)"
                    grep -o "\"e\": \"[^\"]*restart[^\"]*\", \"t\": \"[^\"]*\"" /boot/lisa-settings/events.json || true') || line=unreachable
        { read -r first
          echo "$(date '+%F %T') $first"
          while read -r e; do [[ $seen == *"|$e|"* ]] || echo "$(date '+%F %T') event $e"; done
        } <<<"$line" | tee -a "$log"
        while read -r e; do seen+="|$e|"; done <<<"$line"
        n=$((n + 1))
        [ "$n" != "$rounds" ] || break
        sleep "$every"
    done ;;
*) usage ;;
esac
