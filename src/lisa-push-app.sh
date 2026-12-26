#!/bin/bash
# Replace the agent and web page without flashing. Run from Git Bash on the PC (or Linux).
# Usage: lisa-push-app.sh <host> [--revert]
# The phone rejects the copy by itself if it fails 3 times (run_agent in lisa-oci-launch.sh).
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
host=${1:?usage: lisa-push-app.sh <host> [--revert]}
mode=${2:-}
[ -z "$mode" ] || [ "$mode" = --revert ] || { echo "unknown option $mode" >&2; exit 2; }
run() { ssh -o BatchMode=yes -o ConnectTimeout=8 "root@$host" "$@"; }
# reload marker: this restart is deliberate and must not count as a failure
restart=': >/run/lisa/edge/agent.reload; kill $(cat /run/lisa/edge/agent.pid)'
run 'test -s /run/lisa/edge/agent.pid' || { echo "no agent.pid: the flashed image cannot take pushed apps, or the agent is restarting" >&2; exit 1; }

if [ "$mode" = --revert ]; then
    # an older built-in agent knows no reverse proxy and needs ports 80 and 443 for itself
    run 'export PATH=$PATH:/run/lisa/edge/docker-bin DOCKER_HOST=unix:///run/lisa/edge/docker.sock
         echo 0 >/boot/lisa-settings/proxy; sleep 4; docker rm -f lisa-proxy >/dev/null 2>&1 || true'
    run "rm -rf /boot/lisa-app /boot/lisa-app.new /boot/lisa-app.bad && sync && $restart"
    echo "reverted to the built-in agent"
    exit 0
fi

if command -v wsl.exe >/dev/null && command -v cygpath >/dev/null; then
    wsl.exe -d lisa-build -u root --exec sh "$(pwd -W | sed 's#^C:#/mnt/c#')/lisa-test.sh"
else
    sh ./lisa-test.sh
fi
free=$(run "df -Pk /boot | tail -1" | awk '{print $4}')
[ "$free" -gt 5120 ] || { echo "/boot has only ${free} KB free" >&2; exit 1; }
run 'rm -rf /boot/lisa-app.new && mkdir /boot/lisa-app.new'
for pair in lisa-agent.py:agent.py lisa-web.html:web.html; do
    run "cat >/boot/lisa-app.new/${pair#*:}" <"${pair%:*}"
    want=$(sha256sum "${pair%:*}" | cut -d' ' -f1)
    got=$(run "sha256sum /boot/lisa-app.new/${pair#*:}" | cut -d' ' -f1)
    [ "$want" = "$got" ] || { echo "checksum mismatch: ${pair#*:}" >&2; exit 1; }
done
run "/usr/sbin/python3 -c 'compile(open(\"/boot/lisa-app.new/agent.py\",\"rb\").read(),\"agent.py\",\"exec\")'"
run "set -e
sha256sum /usr/share/lisa-oci/agent.py | cut -d' ' -f1 >/boot/lisa-app.new/base
rm -rf /boot/lisa-app /boot/lisa-app.bad
mv /boot/lisa-app.new /boot/lisa-app
sync
$restart"
sleep 15
run 'tr "\0" " " </proc/$(cat /run/lisa/edge/agent.pid)/cmdline' | grep /boot/lisa-app/ ||
    { echo "the pushed agent is not running; see /run/lisa/edge/agent.log" >&2; exit 1; }
