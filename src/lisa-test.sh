#!/bin/sh
# All PC checks; run inside WSL (lisa-build). Shell functions run under the phone's busybox ash and applets.
# LISA_SRC=<dir> tests another copy of the sources.
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=${LISA_SRC:-$here}
if [ -z "${LISA_ASH:-}" ]; then
    R=/opt/lisa-build/pmb-work/chroot_native
    t=$(mktemp -d) || exit 1
    mkdir "${t:?}/bin"
    printf '#!/bin/sh\na=${0##*/}; [ "$a" = bb ] || set -- "$a" "$@"\nexec %s/lib/ld-musl-x86_64.so.1 --library-path %s/lib:%s/usr/lib %s/bin/busybox "$@"\n' "$R" "$R" "$R" "$R" >"$t/bin/bb"
    chmod +x "$t/bin/bb"
    for a in cat cut date grep head ls mkdir mktemp mv rm sha256sum sort stat sync tail tar touch tr wc; do ln -s bb "$t/bin/$a"; done
    LISA_ASH=1 T=$t PATH="$t/bin:$PATH" "$t/bin/bb" ash "$here/lisa-test.sh"
    rc=$?
    LISA_BB=$t/bin bash "$here/lisa-test-pc.sh" || rc=1
    /bin/rm -rf -- "${t:?}"
    [ "$rc" = 0 ] || echo "shell checks FAILED"
    # WP13: the documents name only files that exist, and carry no address
    for d in "$src/lisa-manual.md" "$src/lisa-licenses.md"; do
        [ -s "$d" ] || { echo "FAIL missing $d"; rc=1; }
        for f in $(grep -o 'lisa-[a-z0-9-]*\.\(sh\|py\|md\|config\)' "$d" | sort -u); do
            [ -e "$src/$f" ] || { echo "FAIL $d names $f, which does not exist"; rc=1; }
        done
        ! grep -nE '([0-9]{1,3}\.){3}[0-9]{1,3}' "$d" || { echo "FAIL $d has an address"; rc=1; }
    done
    python3 -B "$here/lisa-test-agent.py" || rc=1
    [ "$rc" = 0 ] && echo "ALL PASS"
    exit "$rc"
fi

: "${T:?}"
failed=0
ok() { if "$@"; then echo "ok   $label"; else echo "FAIL $label"; failed=1; fi; }
eq() { [ "$1" = "$2" ] || { echo "     want [$2] got [$1]"; return 1; }; }
# take one function out of a script and point its fixed paths into the sandbox
load() {
    code=$(sed -n "/^$2()/,/^}/p" "$src/$1" | sed "s#/boot/#$T/boot/#g; s#/sys/class/rtc/rtc0/#$T/#g; s#/proc/uptime#$T/uptime#g; s#/proc/mounts#$T/mounts#g; s#/usr/share/lisa-oci#$T/share#g; s#/usr/sbin/python3#$T/py#g")
    [ -n "$code" ] || { echo "     no function $2() in $1"; return 1; }
    eval "$code"
}
fresh() {
    /bin/rm -rf -- "${T:?}/boot" "${T:?}/edge" "${T:?}/logs" "${T:?}/share"
    mkdir -p "$T/boot/lisa-settings" "$T/edge" "$T/logs/boot-00001" "$T/share"
    edge=$T/edge bb=$T/bin/bb logs=$T/logs boot_log=$T/logs/boot-00001 report=$T/boot/report.log
    echo ' /var/lib/lisa-data ' >"$T/mounts"
}

for f in lisa-oci-launch.sh lisa-docker-probe.sh; do
    label="syntax $f"; ok "$T/bin/bb" ash -n "$src/$f"
done

# WP0-1: a bad rtc_offset must not kill the keeper
t1() {
    load lisa-oci-launch.sh save_clock || return 1
    for bad in '' garbage 12.5 0099; do
        fresh; echo 1000 >"$T/since_epoch"; printf '%s' "$bad" >"$T/boot/lisa-settings/rtc_offset"
        ( save_clock; : >"$T/edge/alive" )
        [ -e "$T/edge/alive" ] || { echo "     shell died on [$bad]"; return 1; }
        eq "$(($(cat "$T/boot/lisa-settings/rtc_offset") + 1000 >= 1767225600))" 1 || return 1
    done
}
label="save_clock survives a bad offset"; ok t1

# WP0-3: rotated files are not rotated again
t3() {
    load lisa-oci-launch.sh rotate || return 1
    fresh
    head -c 5300000 /dev/zero >"$boot_log/kernel.log"; rotate
    head -c 5300000 /dev/zero >"$boot_log/kernel.log"; rotate
    eq "$(cd "$boot_log" && echo *)" kernel.log.1
}
label="log rotation keeps one old copy"; ok t3

# WP0-5: a line split over two copies stays filtered
t5() {
    load lisa-oci-launch.sh persist || return 1
    fresh
    printf 'one\nwlan S' >"$edge/kernel.log"; persist
    printf 'SID=secretnet\ntwo\n' >>"$edge/kernel.log"; persist
    eq "$(cat "$boot_log/kernel.log")" "$(printf 'one\ntwo')"
}
label="persist copies whole lines only"; ok t5

# WP0-6: a failed write is retried, a fully filtered chunk is not
t6() {
    load lisa-oci-launch.sh persist || return 1
    fresh
    echo keep-me >"$edge/agent.log"; ln -s /dev/full "$boot_log/agent.log"; persist 2>/dev/null
    /bin/rm -- "${boot_log:?}/agent.log"; persist
    eq "$(cat "$boot_log/agent.log")" keep-me || return 1
    echo 'ssid x' >>"$edge/agent.log"; persist
    eq "$(cat "$edge/off.agent.log")" "$(stat -c %s "$edge/agent.log")"
}
label="persist retries after a failed write"; ok t6

# WP0-8
t8() {
    load lisa-oci-launch.sh persist || return 1
    fresh; echo x >"$edge/agent.log"; : >"$edge/stopping"; persist
    [ ! -e "$boot_log/agent.log" ]
}
label="persist stops during power off"; ok t8

# WP0-9: an implausible restored time is not applied
t9() {
    load lisa-docker-probe.sh restore_clock || return 1
    fresh
    date() { case "$1" in +%s) echo 100 ;; -s) echo "$2" >>"$T/edge/set" ;; *) echo now ;; esac; }
    for case in 5:1000 5:1.5 5: 5:junk; do
        echo "${case%:*}" >"$T/since_epoch"; printf '%s' "${case#*:}" >"$T/boot/lisa-settings/rtc_offset"
        restore_clock >/dev/null
    done
    [ ! -e "$T/edge/set" ] || { echo "     set a bad time: $(cat "$T/edge/set")"; unset -f date; return 1; }
    echo 5 >"$T/since_epoch"; echo 1800000000 >"$T/boot/lisa-settings/rtc_offset"; restore_clock >/dev/null
    unset -f date
    eq "$(cat "$T/edge/set")" @1800000005
}
label="restore_clock rejects implausible time"; ok t9

# WP1: which agent runs, and when the pushed one is rejected
# $1 = what a pushed agent does (ok, die, hang), $2 = "match" or "stale" base, $3 = runs to watch
agents() {
    fresh
    [ "${4:-}" != reload ] || touch_reload=1
    echo builtin >"$T/share/agent.py"
    mkdir "$T/boot/lisa-app"; echo pushed >"$T/boot/lisa-app/agent.py"
    if [ "$2" = match ]; then sha256sum "$T/share/agent.py" | cut -d' ' -f1; else echo 0000; fi >"$T/boot/lisa-app/base"
    echo '1000.00 0' >"$T/uptime"
    cat >"$T/py" <<X
#!/bin/sh
case "\$1" in *lisa-app*) app=pushed; mode=$1 ;; *) app=builtin; mode=ok ;; esac
echo \$app >>$T/edge/runs
[ -z "${touch_reload:-}" ] || : >$T/edge/agent.reload
case \$mode in
    ok) echo '9000.00 0' >$T/uptime ;;
    die) exit 1 ;;
    hang) echo '9000.00 0' >$T/uptime; exec /bin/sleep 20 ;;
esac
X
    chmod +x "$T/py"
    load lisa-oci-launch.sh run_agent || return 1
    load lisa-oci-launch.sh check_agent || return 1
    alive() { p=$(cat "$edge/$1.pid" 2>/dev/null); [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }
    ( n=0; runs=$3
      sleep() { n=$((n + 1)); echo '1000.00 0' >"$T/uptime"; [ "$n" -lt "$runs" ] || exit 0; }
      run_agent ) 2>/dev/null &   # ash reports the watchdog kill
    loop=$!
    if [ "$1" = hang ]; then
        for i in 1 2 3; do
            w=0; until [ "$(cat "$T/edge/runs" 2>/dev/null | wc -l)" -ge "$i" ] || [ $w -ge 100 ]; do /bin/sleep 0.1; w=$((w + 1)); done
            /bin/sleep 0.2
            check_agent   # first period: consumes the launch beat
            check_agent   # second period without a beat: kill
        done
    fi
    wait $loop
    touch_reload=
    told=$(sort -u "$T/edge/restarts" 2>/dev/null)
    ran=$(tr '\n' ' ' <"$T/edge/runs")
    if [ -d "$T/boot/lisa-app.bad" ]; then ran="${ran}bad"; else ran="${ran}kept"; fi
}
w1() { agents ok match 4 && eq "$ran" "pushed pushed pushed pushed kept"; }
w2() { agents die match 4 && eq "$ran" "pushed pushed pushed builtin bad"; }
w3() { agents die stale 2 && eq "$ran" "builtin builtin kept"; }
w4() { agents hang match 4 && eq "$ran" "pushed pushed pushed builtin bad"; }
# WP2: a killed or hung agent is reported, a deliberate reload is not
r1() { agents die match 4 && eq "$told" agent && agents hang match 4 && eq "$told" agent; }
r2() { agents ok match 3 reload && eq "$told" ""; }
r3() {
    load lisa-oci-launch.sh check_weston || return 1
    fresh
    printf '#!/bin/sh\n[ -e %s/weston ]\n' "$T" >"$T/edge/pidof"; chmod +x "$T/edge/pidof"
    weston=; bb=$T/edge/pidof
    : >"$T/weston"; check_weston; /bin/rm -- "${T:?}/weston"; check_weston; check_weston
    eq "$(cat "$edge/restarts")" weston && eq "$weston" gone
}
label="agent death is reported"; ok r1
label="agent reload is not reported"; ok r2
label="weston exit is reported once"; ok r3
label="healthy pushed agent is used"; ok w1
label="pushed agent that exits is rejected"; ok w2
label="stale base uses the built-in agent"; ok w3
label="hung pushed agent is killed and rejected"; ok w4
exit $failed
