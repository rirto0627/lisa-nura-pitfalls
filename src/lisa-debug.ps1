<#
.SYNOPSIS
  Debug helper for the Nura phone (SSH over Wi-Fi). No phone-side install needed.
.EXAMPLE
  .\lisa-debug.ps1 find                 # discover the phone (dropbear on port 22)
  .\lisa-debug.ps1 shot                 # screenshot -> .\lisa-debug-out\screen-<time>.png
  .\lisa-debug.ps1 logs                 # dashboard + boot log + wayland errors
  .\lisa-debug.ps1 dmesg                # kernel log tail
  .\lisa-debug.ps1 touch                # recent touch/swipe events
  .\lisa-debug.ps1 status               # time, uptime, Wi-Fi, Docker, brightness
  .\lisa-debug.ps1 fastboot             # reboot the phone into FASTBOOT
  .\lisa-debug.ps1 shot -Ip 192.168.1.50 -Key C:\path\id_ed25519
#>
param(
    [Parameter(Position = 0)][ValidateSet('find', 'shot', 'logs', 'dmesg', 'touch', 'status', 'fastboot')][string]$Cmd = 'status',
    [string]$Ip,
    [string]$Key = "$HOME\.ssh\id_ed25519",
    [string]$Subnet = ''
)
$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot 'lisa-debug-out'
New-Item -ItemType Directory -Force $out | Out-Null

function Find-Phone {
    if (-not $Subnet) {
        $mine = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like '192.168.*' -or $_.IPAddress -like '10.*' } | Select-Object -First 1).IPAddress
        $Subnet = ($mine -replace '\.\d+$', '')
    }
    $probes = 1..254 | ForEach-Object { $h = "$Subnet.$_"; $c = New-Object Net.Sockets.TcpClient; [pscustomobject]@{ ip = $h; c = $c; t = $c.ConnectAsync($h, 22) } }
    Start-Sleep -Seconds 3
    foreach ($p in $probes) {
        if ($p.t.IsCompleted -and -not $p.t.IsFaulted -and $p.c.Connected) {
            try {
                $s = $p.c.GetStream(); $s.ReadTimeout = 2000
                $b = New-Object byte[] 64; $n = $s.Read($b, 0, 64)
                if ([Text.Encoding]::ASCII.GetString($b, 0, $n) -match 'dropbear') { $p.ip }
            } catch { }
        }
    }
    $probes | ForEach-Object { $_.c.Close() }
}

if ($Cmd -eq 'find') { Find-Phone; return }
if (-not $Ip) { $Ip = Find-Phone | Select-Object -First 1 }
if (-not $Ip) { throw 'phone not found: is it booted, on Wi-Fi, and on the same subnet? (try -Ip or -Subnet 192.168.1)' }

$sshArgs = @('-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=8', '-i', $Key, "root@$Ip")
function Invoke-Phone([string]$script) {
    # LF endings, no BOM: PowerShell 5.1 would otherwise send CRLF + BOM and break sh
    $tmp = Join-Path $env:TEMP 'lisa-debug-remote.sh'
    [IO.File]::WriteAllBytes($tmp, (New-Object Text.UTF8Encoding($false)).GetBytes(($script -replace "`r`n", "`n")))
    $k = '"' + $Key + '"'
    cmd /c "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 -i $k root@$Ip sh -s < `"$tmp`" 2>&1"
    Remove-Item $tmp -ErrorAction SilentlyContinue
}

switch ($Cmd) {
    'shot' {
        Invoke-Phone 'rm -f /run/lisa/edge/ui/screen.png; kill -USR1 $(pidof lisa-dashboard); for i in 1 2 3 4 5 6 7 8 9 10; do [ -s /run/lisa/edge/ui/screen.png ] && break; sleep 0.5; done; grep -a dashboard_debug /run/lisa/edge/dashboard.out | tail -1'
        $png = Join-Path $out ("screen-{0}.png" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
        $keyQ = '"' + $Key + '"'
        cmd /c "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -i $keyQ root@$Ip cat /run/lisa/edge/ui/screen.png > `"$png`""
        if ((Get-Item $png).Length -gt 0) { "saved $png" } else { throw 'empty screenshot (is the dashboard running?)' }
    }
    'logs' {
        Invoke-Phone @'
echo "== dashboard.out"; tail -n 25 /run/lisa/edge/dashboard.out
echo "== boot log (settings/ssh/ntp/wifi/docker)"; grep -aE "^(settings_|dashboard_stage|wifi_association|wifi_dhcp|docker_container_egress|docker_cpu_swap)" /boot/lisa-native-boot-v1.log | tail -25
echo "== wayland errors"; grep -aiE "error|fail" /run/lisa/edge/wayland.log | tail -8
echo "== dropbear"; tail -n 5 /run/lisa/edge/dropbear.log
'@
    }
    'dmesg' { Invoke-Phone 'dmesg | tail -n 60' }
    'touch' { Invoke-Phone 'grep -aE "dashboard_touch|dashboard_setting" /run/lisa/edge/dashboard.out | tail -n 30; echo ---; grep -a "wl_touch#.*\.\(down\|up\)" /run/lisa/edge/wayland.log | tail -n 6 | cut -c1-120' }
    'status' {
        Invoke-Phone @'
echo "time:   $(date -u)"; echo "uptime: $(cut -d. -f1 /proc/uptime)s   kernel: $(uname -r)"
echo "wifi:   $(ip -4 addr show wlan0 | grep -o "inet [0-9./]*")"
echo "bright: $(cat /sys/class/backlight/*/brightness)/$(cat /sys/class/backlight/*/max_brightness)   saved: $(cat /boot/lisa-settings/brightness 2>/dev/null) lang=$(cat /boot/lisa-settings/lang 2>/dev/null)"
export DOCKER_HOST=unix:///run/lisa/edge/docker.sock
echo "docker: $(docker ps --format "{{.Names}}:{{.Status}}" 2>&1 | tr "\n" " ")"
'@
    }
    'fastboot' { Invoke-Phone 'lisa-fastboot' }
}
