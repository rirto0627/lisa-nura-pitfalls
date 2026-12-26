#!/bin/bash
# Checks for the PC tools (lisa-backup.sh, lisa-soak.sh); run by lisa-test.sh. No network: ssh, docker and curl are fakes.
# The commands meant for the phone run under the phone's busybox (LISA_BB = its applet folder), on a sandbox.
set -u
src=${LISA_SRC:-$(cd "$(dirname "$0")" && pwd)}
: "${LISA_BB:?run through lisa-test.sh}"
S=$(mktemp -d) || exit 1
trap 'rm -rf -- "${S:?}"' EXIT
export S LISA_BB
failed=0
ok() { if "$@"; then echo "ok   $label"; else echo "FAIL $label"; failed=1; fi; }
mkdir -p "$S/pc" "$S/phone" "$S/soak"

# ---------- backup ----------
cat >"$S/pc/ssh" <<'X'
#!/bin/sh
for cmd; do :; done
cmd=$(printf '%s' "$cmd" | sed "s#-C /boot #-C $S/boot #g; s#/boot/#$S/boot/#g; s#/var/lib/lisa-data#$S/data#g; s#/proc/mounts#$S/mounts#g; s#PATH=/usr/sbin:[^ ]* ##")
PATH="$S/phone:$LISA_BB:$PATH" exec "$LISA_BB/bb" ash -c "$cmd"
X
cat >"$S/phone/docker" <<'X'
#!/bin/sh
case "$*" in
    info) ;;
    "ps -q --no-trunc" | "ps -aq") echo aaaa; echo bbbb ;;
    "ps -aq --no-trunc") echo aaaa; echo bbbb; echo cccc ;;
    inspect\ -f\ *Id*aaaa) echo "aaaa /web nginx mount=volume" ;;
    inspect\ -f\ *Id*bbbb) echo "bbbb /ts tailscale/tailscale mount=volume" ;;
    inspect\ -f\ *aaaa) echo "/web nginx volume:webdata:/x" ;;
    inspect\ -f\ *bbbb) echo "/ts tailscale/tailscale volume:state:/x bind::/var/lib/lisa-data/apps/ts" ;;
    inspect\ *) echo '[{"Env":["TOKEN=topsecret"]}]' ;;
    "volume ls -q")
        n=$(($(cat "$S/ls.count" 2>/dev/null || echo 0) + 1)); echo $n >"$S/ls.count"
        [ "$n" != "${FAIL_LS:-}" ] || exit 1
        [ -z "${HIDE_LS:-}" ] || [ "$n" != 1 ] || exit 0
        ls "$S/vols" ;;
    volume\ create\ *) mkdir -p "$S/vols/$3" ;;
    volume\ inspect\ *) for v; do :; done; [ "$v" != "${FAIL_VOLUME:-}" ] && [ -d "$S/vols/$v" ] && echo "$S/vols/$v" ;;
    stop\ * | start\ *) echo "$*" >>"$S/docker.log" ;;
    *) echo "unexpected docker $*" >&2; exit 1 ;;
esac
X
chmod +x "$S/pc/ssh" "$S/phone/docker"
mkdir -p "$S/boot/lisa-settings" "$S/data/apps/web/sub" "$S/data/apps/ts" "$S/vols/webdata" "$S/vols/state"
echo ' /var/lib/lisa-data ' | sed "s#/var/lib/lisa-data#$S/data#" >"$S/mounts"
echo Lisa >"$S/boot/lisa-settings/name"
echo conf >"$S/data/apps/web/sub/file"
echo nodekey >"$S/data/apps/ts/state"
head -c 3000000 /dev/urandom >"$S/vols/webdata/db"
echo nodekey >"$S/vols/state/key"
echo correct-horse-battery >"$S/password"
backup() { PATH="$S/pc:$PATH" bash "$src/lisa-backup.sh" "$@"; }
sums() { (cd "$1" && find . -type f -exec sha256sum {} + | sort); }
newest() { ls -d "$S"/backups/lisa-* | sort | tail -n 1; }

b1() {
    backup backup phone "$S/backups" "$S/password" >/dev/null || return 1
    [ "$(cat "$S/docker.log")" = "$(printf 'stop aaaa\nstart aaaa')" ] || { cat "$S/docker.log"; return 1; }
    [ -s "$S/boot/lisa-settings/backup_ok" ] && [ ! -e "$S/boot/lisa-settings/backup-stopped" ] || return 1
    [ ! -e "$(newest)/vol-state.tar.enc" ] || return 1
    ! grep -rqa -e topsecret -e nodekey -e correct-horse "$S/backups"
}
label="backup stops and restarts users of volumes, encrypted, without tailscale"; ok b1
b2() {
    backup extract "$(newest)" "$S/password" "$S/out" >/dev/null || return 1
    [ "$(sums "$S/out/vol-webdata")" = "$(sums "$S/vols/webdata")" ] &&
        [ "$(sums "$S/out/apps/apps/web")" = "$(sums "$S/data/apps/web")" ] &&
        [ "$(cat "$S/out/settings/lisa-settings/name")" = Lisa ] && [ ! -e "$S/out/apps/apps/ts" ] &&
        grep -q topsecret "$S/out/inspect.json" &&
        ! backup extract "$(newest)" "$S/password" "$S/out" 2>/dev/null   # not empty any more
}
label="backup unpacks into an empty folder with the same hashes"; ok b2
b3() {
    local before; before=$(ls -A "$S/backups")
    : >"$S/docker.log"
    FAIL_VOLUME=webdata backup backup phone "$S/backups" "$S/password" >/dev/null 2>&1 && return 1
    [ "$(cat "$S/docker.log")" = "$(printf 'stop aaaa\nstart aaaa')" ] && [ "$(ls -A "$S/backups")" = "$before" ]
}
label="a failed backup restarts containers and leaves the old one"; ok b3
b4() {
    echo no | backup restore phone "$(newest)" "$S/password" -new >/dev/null 2>&1 && return 1
    [ ! -e "$S/vols/webdata-new" ] || return 1
    echo RESTORE | backup restore phone "$(newest)" "$S/password" >/dev/null 2>&1 && return 1   # would overwrite
    echo wrong >"$S/bad"
    echo RESTORE | backup restore phone "$(newest)" "$S/bad" -new >/dev/null 2>&1 && return 1
    [ ! -e "$S/vols/webdata-new" ] || return 1
    echo RESTORE | backup restore phone "$(newest)" "$S/password" -new >/dev/null || return 1
    [ "$(sums "$S/vols/webdata-new")" = "$(sums "$S/vols/webdata")" ] && ls "$S"/data/restore-*/lisa-settings/name >/dev/null
}
label="restore asks first and never overwrites"; ok b4
b5() {
    local i
    for i in 1 2 3 4 5 6 7 8; do mkdir -p "$S/backups/lisa-20200101-00000$i"; done
    mkdir "$S/backups/unrelated"
    backup backup phone "$S/backups" "$S/password" >/dev/null || return 1
    [ "$(ls -d "$S"/backups/lisa-* | wc -l)" = 7 ] && [ -d "$S/backups/unrelated" ] && [ -f "$(newest)/SHA256SUMS" ]
}
label="seven backups are kept"; ok b5
b6() {   # a failed or stale volume listing must never lead to a write over a live volume
    echo live >"$S/vols/webdata/db"
    rm -f "$S/ls.count"
    echo RESTORE | FAIL_LS=1 backup restore phone "$(newest)" "$S/password" >/dev/null 2>&1 && return 1
    rm -f "$S/ls.count"
    echo RESTORE | HIDE_LS=1 backup restore phone "$(newest)" "$S/password" >/dev/null 2>&1 && return 1
    [ "$(cat "$S/vols/webdata/db")" = live ]
}
label="restore never writes over a volume when listing fails or is stale"; ok b6
b7() {   # deleted (dead) and repeated containers left by an earlier backup
    echo "dddd cccc aaaa cccc" >"$S/boot/lisa-settings/backup-stopped"
    : >"$S/docker.log"
    backup backup phone "$S/backups" "$S/password" >/dev/null || return 1
    [ "$(cat "$S/docker.log")" = "$(printf 'stop aaaa cccc\nstart aaaa\nstart cccc')" ] || { cat "$S/docker.log"; return 1; }
    [ ! -e "$S/boot/lisa-settings/backup-stopped" ]
}
label="missing and duplicate container ids are dropped"; ok b7

# ---------- soak ----------
cat >"$S/soak/ssh" <<'X'
#!/bin/sh
for cmd; do :; done
case "$cmd" in
    *boot_id*cut*) echo "boot=abc up=5 run_kb=1 temp=40000 avail_kb=9"; echo '"e": "The SSH service stopped and was restarted", "t": "12-25 10:00"' ;;
    *boot_id*) cat "$S/boot_id" ;;
    *sysrq* | *reboot\ -f*) echo "$cmd" >>"$S/soak.log"; [ -n "${DEAD:-}" ] || echo x >>"$S/boot_id" ;;
    *backup_ok*) [ -z "${NO_BACKUP:-}" ] ;;
    *"docker logs"*) n=$(($(cat "$S/acked") + 1)); echo $n | tee "$S/acked" ;;
    *"cat /data/seq"*) seq 1 45 | grep -vx "${LOSE:-0}" ;;
    *e2fsck*) echo 0; echo 0 ;;
    *) echo "$cmd" >>"$S/soak.log" ;;
esac
X
printf '#!/bin/sh\n' >"$S/soak/curl"
chmod +x "$S/soak/ssh" "$S/soak/curl"
soak() { : >"$S/soak.log"; echo 39 >"$S/acked"; echo boot >"$S/boot_id"; (cd "$S" && PATH="$S/soak:$PATH" LISA_SETTLE=0 LISA_TIMEOUT=2 bash "$src/lisa-soak.sh" phone "$@" 2>&1); }

s1() {
    out=$(echo phone | soak reboot 2) && [[ $out == *"PASS: 2 restarts"* ]] || { echo "$out"; return 1; }
    out=$(echo phone | DEAD=1 soak reboot 1) && return 1
    [[ $out == *"not back within"* ]]
}
label="soak: reboot passes, a timeout fails"; ok s1
s2() {
    out=$(echo phone | soak crash 2) && [[ $out == *"PASS: 2 forced"* ]] || { echo "$out"; return 1; }
    out=$(echo phone | LOSE=17 soak crash 1) && return 1
    [[ $out == *"1 confirmed writes are missing"* ]] || { echo "$out"; return 1; }
    out=$(echo phone | DEAD=1 soak crash 1) && return 1
    [[ $out == *"not back within"* ]]
}
label="soak: crash passes; one lost write or a timeout fails"; ok s2
s3() {
    out=$(echo phone | NO_BACKUP=1 soak crash 1) && return 1
    [ ! -s "$S/soak.log" ] || return 1
    out=$(echo no | soak crash 1) && return 1
    out=$(soak reboot 1 </dev/null) && return 1
    [ ! -s "$S/soak.log" ]
}
label="soak: nothing starts without a backup and a confirmation"; ok s3
s4() {
    out=$(soak watch 0 2) || return 1
    [ "$(grep -c 'run_kb=1' "$S"/lisa-soak-watch-*.log)" = 2 ] && [ "$(grep -c 'event ' "$S"/lisa-soak-watch-*.log)" = 1 ]
}
label="soak: watch logs readings, each restart event once"; ok s4
exit $failed
