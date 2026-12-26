#!/bin/bash
# Back up and restore the phone over SSH; everything is encrypted on this PC. Run from Git Bash (or Linux).
#   lisa-backup.sh backup  <host> <backup-dir> <password-file>
#   lisa-backup.sh extract <backup> <password-file> <empty-dir>        unpack on this PC only
#   lisa-backup.sh restore <host> <backup> <password-file> [suffix]    asks first; volumes get name+suffix
# You create the password file (first line = password) and keep a copy elsewhere: no password, no restore.
# The tailscale container keeps running and its state is not backed up (sign in again after a restore).
set -euo pipefail
umask 077
usage() { sed -n '3,5s/^# *//p' "$0" >&2; exit 2; }
die() { echo "$*" >&2; exit 1; }

pre='export PATH=/usr/sbin:/usr/bin:/sbin:/bin:/run/lisa/edge/docker-bin DOCKER_HOST=unix:///run/lisa/edge/docker.sock; set -eu; umask 077; '
run() { MSYS_NO_PATHCONV=1 ssh -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=15 "root@$host" "$pre$1"; }

use_password() {
    [ -f "$1" ] && head -n 1 "$1" | grep -q . || die "password file is missing or empty: $1"
    # Windows openssl drops a CR, Linux openssl keeps it: the same file would then be two passwords
    ! head -n 1 "$1" | grep -q $'\r' || die "password file has Windows line endings; save it with LF: $1"
    pdir=$(cd "$(dirname "$1")" && pwd) pfile=$(basename "$1")
}
# cd + relative name: the password stays off the command line and Windows openssl can open the path
crypt() { (cd "$pdir" && openssl enc "$@" -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:./$pfile"); }

stopped=
work=
restart() {
    [ -n "$stopped" ] || return 0
    for wait in 2 4 0; do
        if run "all=\$(docker ps -aq --no-trunc); all=\" \$(echo \$all) \"; rc=0
                for c in $stopped; do case \$all in *\" \$c \"*) docker start \$c >/dev/null || rc=1 ;; esac; done
                [ \$rc = 0 ] && rm -f /boot/lisa-settings/backup-stopped" </dev/null; then
            stopped=
            return 0
        fi
        sleep "$wait"
    done
    echo "COULD NOT RESTART the containers: $stopped (the phone restarts them itself after 2 hours)" >&2
    stopped=
    return 1
}
cleanup() {
    rc=$?
    trap - EXIT
    restart || rc=1
    [ -z "$work" ] || rm -rf -- "$work"
    exit "$rc"
}

# $1 = part name, $2 = command on the phone that writes it to stdout. Read back to catch a cut stream.
part() {
    run "touch -c /boot/lisa-settings/backup-stopped; $2" </dev/null | crypt >"$work/$1.enc"
    case $1 in
        *.tar) crypt -d <"$work/$1.enc" | { tar -tf - >/dev/null && cat >/dev/null; } ;;
        *) crypt -d <"$work/$1.enc" >/dev/null ;;
    esac
}

backup() {
    host=$1 dir=$2
    use_password "$3"
    mkdir -p "$dir"
    run 'grep -q " /var/lib/lisa-data " /proc/mounts && docker info >/dev/null 2>&1
         [ -s /boot/lisa-settings/backup_since ] || date +%s >/boot/lisa-settings/backup_since' </dev/null ||
        die "cannot reach the phone, or its data partition or Docker is not available"

    # containers that mount the state of tailscale: which volumes and folders to leave out
    skip_volumes=' ' exclude=
    mounts=$(run 'cs=$(docker ps -aq) || exit 1; for c in $cs; do docker inspect -f "{{.Name}} {{.Config.Image}}{{range .Mounts}} {{.Type}}:{{.Name}}:{{.Source}}{{end}}" $c; done | grep tailscale || true' </dev/null)
    for word in $mounts; do
        case $word in
            volume:*) name=${word#volume:}; skip_volumes+="${name%%:*} " ;;
            bind::/var/lib/lisa-data/apps/*)
                path=${word#bind::/var/lib/lisa-data/}
                [[ $path =~ ^[A-Za-z0-9_./-]+$ ]] || die "cannot exclude the tailscale folder: unusual path"
                exclude+=" ${path%/}" ;;
        esac
    done
    volumes=$(run 'docker volume ls -q' </dev/null)

    # running containers with mounts, plus any that an interrupted backup left stopped
    ids=$(run 'cs=$(docker ps -q --no-trunc) || exit 1; for c in $cs; do docker inspect -f "{{.Id}} {{.Name}} {{.Config.Image}}{{range .Mounts}} mount={{.Type}}{{end}}" $c; done | grep -v tailscale | grep " mount=" | cut -d" " -f1
              cat /boot/lisa-settings/backup-stopped 2>/dev/null || true' </dev/null)
    all=$(run 'docker ps -aq --no-trunc' </dev/null)
    all=" $(echo $all) "
    keep=
    for id in $ids; do   # once each, and only containers that still exist
        if [[ $all == *" $id "* && " $keep " != *" $id "* ]]; then keep+="${keep:+ }$id"; fi
    done
    ids=$keep
    [[ $ids =~ ^[0-9a-f\ ]*$ ]] || die "unexpected container list"

    work=$(mktemp -d "$dir/.partial-XXXXXX")
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP
    if [ -n "$ids" ]; then
        stopped=$ids
        run "echo $ids >/boot/lisa-settings/backup-stopped; sync; docker stop $ids >/dev/null" </dev/null
    fi
    # ponytail: no lock; two backups at once would restart containers under each other
    part settings.tar 'x=$(mktemp); echo lisa-settings/backup-stopped >$x; tar -C /boot -X $x -cf - lisa-settings; rm -f $x'
    part apps.tar "x=\$(mktemp); printf '%s\\n' $exclude >\$x; mkdir -p /var/lib/lisa-data/apps; tar -C /var/lib/lisa-data -X \$x -cf - apps; rm -f \$x"
    for v in $volumes; do
        [[ $v =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "unexpected volume name"
        case "$skip_volumes" in *" $v "*) continue ;; esac
        case $v in *tailscale*) continue ;; esac
        part "vol-$v.tar" "d=\$(docker volume inspect -f '{{.Mountpoint}}' $v); tar -C \"\$d\" -cf - ."
    done
    part inspect.json 'c=$(docker ps -aq) || exit 1; if [ -n "$c" ]; then docker inspect $c; else echo "[]"; fi'
    restart

    (cd "$work" && sha256sum -- *.enc >SHA256SUMS)
    final=$dir/lisa-$(date +%Y%m%d-%H%M%S)
    [ ! -e "$final" ] || die "$final already exists"
    mv "$work" "$final"
    work=
    # keep 7; only complete backups carry this name
    ls -d "$dir"/lisa-????????-?????? | sort -r | tail -n +8 | while read -r old; do rm -rf -- "$old"; done
    run 'date +%s >/boot/lisa-settings/backup_ok; sync' </dev/null || die "backup saved, but the phone could not be told"
    echo "backup saved: $final"
}

verify() {  # $1 = backup folder: checksums and password, before anything is written
    [ -f "$1/SHA256SUMS" ] || die "not a backup folder: $1"
    (cd "$1" && sha256sum -c SHA256SUMS >/dev/null) || die "checksum mismatch in $1"
    for f in "$1"/*.enc; do crypt -d <"$f" >/dev/null 2>&1 || die "cannot decrypt $f: wrong password?"; done
}

extract() {
    from=$1 to=$3
    use_password "$2"
    verify "$from"
    [ ! -e "$to" ] || { [ -d "$to" ] && [ -z "$(ls -A "$to")" ]; } || die "$to is not an empty folder"
    mkdir -p "$to"
    for f in "$from"/*.tar.enc; do
        name=${f##*/}
        mkdir "$to/${name%.tar.enc}"
        crypt -d <"$f" | tar -xf - -C "$to/${name%.tar.enc}"
    done
    crypt -d <"$from/inspect.json.enc" >"$to/inspect.json"
    echo "unpacked into $to (contains secrets in plain text)"
}

restore() {
    host=$1 from=$2 suffix=${4:-}
    use_password "$3"
    [[ $suffix =~ ^[A-Za-z0-9_.-]*$ ]] || die "bad suffix"
    verify "$from"
    have=$(run 'docker volume ls -q' </dev/null) || die "cannot list the volumes on the phone; nothing was written"
    have=" $(echo $have) "
    names=()
    for f in "$from"/vol-*.tar.enc; do
        [ -e "$f" ] || continue
        v=${f##*/vol-}
        v=${v%.tar.enc}
        [[ $v =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "unexpected volume name in the backup"
        case "$have" in *" $v$suffix "*) die "volume $v$suffix already exists; nothing was written (choose a suffix)" ;; esac
        names+=("$v")
    done
    stage=/var/lib/lisa-data/restore-$(date +%Y%m%d-%H%M%S)
    echo "Restore $from to $host:"
    for v in ${names[@]+"${names[@]}"}; do echo "  new volume $v$suffix"; done
    echo "  settings, container config (and apps, if the phone already has some) into $stage; nothing is overwritten"
    read -r -p "Type RESTORE to continue: " answer || answer=
    [ "$answer" = RESTORE ] || die "cancelled"

    run "grep -q ' /var/lib/lisa-data ' /proc/mounts; mkdir $stage" </dev/null
    for v in ${names[@]+"${names[@]}"}; do
        crypt -d <"$from/vol-$v.tar.enc" |
            run "l=\$(docker volume ls -q); case \" \$(echo \$l) \" in *' $v$suffix '*) echo 'volume $v$suffix already exists' >&2; exit 1 ;; esac
                docker volume create $v$suffix >/dev/null; d=\$(docker volume inspect -f '{{.Mountpoint}}' $v$suffix); tar -C \"\$d\" -xf -"
    done
    crypt -d <"$from/settings.tar.enc" | run "tar -C $stage -xf -"
    crypt -d <"$from/inspect.json.enc" | run "cat >$stage/inspect.json"
    crypt -d <"$from/apps.tar.enc" |
        run "if [ -z \"\$(ls -A /var/lib/lisa-data/apps 2>/dev/null)\" ]; then tar -C /var/lib/lisa-data -xf -; else tar -C $stage -xf -; fi"
    echo "restored. Containers are not recreated: deploy them again using $stage/inspect.json"
}

case "${1:-}:$#" in
    backup:4) shift; backup "$@" ;;
    extract:4) shift; extract "$@" ;;
    restore:4 | restore:5) shift; restore "$@" ;;
    *) usage ;;
esac
