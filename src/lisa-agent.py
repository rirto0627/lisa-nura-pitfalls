#!/usr/sbin/python3
"""lisa device agent: real status, actions, pairing login and HTTPS for the web console and the panel.
Stdlib only. Runs as root. Settings live in /boot/lisa-settings (microSD), runtime files in /run/lisa/edge."""
import base64, glob, hashlib, io, itertools, json, os, re, secrets, shutil, signal, socket, ssl, struct, subprocess, sys, tarfile, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
EDGE, UI = "/run/lisa/edge", "/run/lisa/edge/ui"
CONF = "/boot/lisa-settings"
DATA = "/var/lib/lisa-data"
BB = "/run/lisa/bin/busybox"
APP = os.path.dirname(os.path.abspath(__file__))  # built in, or the pushed copy in /boot/lisa-app
WEB = os.path.join(APP, "web.html")
NEW_APP = "/boot/lisa-app"
BAD_APP = "/boot/lisa-app.bad"
BUILTIN = "/usr/share/lisa-oci/agent.py"
# Ed25519 public key for web updates: the base64 line of `openssl pkey -pubout`. Empty: web updates are refused.
UPDATE_KEY = ""
UPDATE_MAX = 2 << 20
DOCKER_HOST = "unix:///run/lisa/edge/docker.sock"
THERMAL = "/sys/class/thermal"
METRICS_KEPT = 2016  # 7 days of 5 minute samples
# Official plugin, not in boot_a: github.com/docker/compose releases, docker-compose-linux-aarch64 (31400799 bytes).
# It is run only if the file under DATA/docker-config has exactly this SHA-256.
COMPOSE_VERSION = "v5.8.1"
COMPOSE_SHA = "e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce"
# Reverse proxy: official image, pinned by digest. It never gets the Docker socket, only a folder with routes.
PROXY = "lisa-proxy"
PROXY_IMAGE = "traefik:v3.8.3@sha256:1b619d8d1a5b81c0669c88bb131d09e8fbf578f5105e6d4bc516121ef7db0a09"
CONSOLE_PORT, PING_PORT = 8443, 48080  # 8443 is always this program; 80 and 443 go to the proxy while it is healthy
RESERVED = (22, 80, 443, CONSOLE_PORT, PING_PORT)
os.environ.update(DOCKER_HOST=DOCKER_HOST, PATH="/usr/sbin:/usr/bin:/sbin:/bin:" + EDGE + "/docker-bin")

lock = threading.RLock()
state = {}
tokens, events, targets = [], [], []
meta = {}  # token digest -> {"c": created, "u": last used, "b": browser}; kept apart so an older agent still reads tokens.json
IDLE = 180 * 86400
backup_stale = False
pair = {"code": "", "until": 0, "fail": 0}
sources = {}  # client address -> [failed attempts, blocked until]
queue, last_queued = [], ["", 0]  # webhook texts not delivered yet; the last one queued and when
retry = [0, 0]  # webhook: not before (monotonic), current delay
stopping = False
boot_time = time.monotonic()
panel_seq = itertools.count(1)  # the panel treats a number that stops changing as a dead agent


def sh(*args, timeout=15):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace")
        return p.returncode, p.stdout.strip() or p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def write(path, text, mode=0o644):
    """Atomic, so a power cut never leaves a half-written setting."""
    tmp = path + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def num(text, default):
    try:
        return int(text)
    except ValueError:
        return default


def load(name, default):
    try:
        return json.loads(read(f"{CONF}/{name}.json") or "null") or default
    except ValueError:
        return default


def save(name, value):
    write(f"{CONF}/{name}.json", json.dumps(value, ensure_ascii=False), 0o600)


def event(level, zh, en, recovery=False):
    with lock:
        if level == "bad" or recovery:
            notify(zh, en)
        events.insert(0, {"s": level, "z": zh, "e": en, "t": time.strftime("%m-%d %H:%M") if time.time() > 1_700_000_000 else "--", "ack": int(level == "ok")})
        del events[60:]
        try:
            save("events", events)
        except OSError as e:  # microSD full or read-only: keep the event in memory
            print("events", e, file=sys.stderr, flush=True)


def setting(name, default):
    return read(f"{CONF}/{name}", default) or default


# ---------- webhook ----------
# The URL is a secret: never print it, an exception text that may quote it, or more than its host.
def message(zh, en):
    return f"{setting('name', 'Lisa Server')}: {en if num(read(f'{UI}/lang') or setting('lang', '0'), 0) else zh}"


def notify(zh, en):
    """Queue one message, at most 100; a repeat of the last one within 10 minutes is skipped."""
    if not read(f"{CONF}/webhook"):
        return
    text, now = message(zh, en), time.monotonic()
    with lock:
        if text == last_queued[0] and now - last_queued[1] < 600:
            return
        last_queued[:] = text, now
        queue.append(text)
        del queue[:-100]
        try:
            save("notify", queue)
        except OSError as e:
            print("notify", e, file=sys.stderr, flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):  # a followed redirect turns the POST into a GET that "succeeds"
        return None


def post(url, text):
    """Empty string when delivered, else a reason that does not contain the URL."""
    try:
        body = json.dumps({"content": text, "text": text}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json", "User-Agent": "lisa-server"})
        urllib.request.build_opener(NoRedirect).open(req, timeout=10).close()
        return ""
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except Exception as e:
        return type(e).__name__


def notify_once():
    url = read(f"{CONF}/webhook")
    with lock:
        if not url or not queue or time.monotonic() < retry[0]:
            return
        text = queue[0]
    error = post(url, text)
    with lock:
        if error:
            retry[1] = min(retry[1] * 2 or 30, 600)
            retry[0] = time.monotonic() + retry[1]
            print("webhook", error, file=sys.stderr, flush=True)
            return
        retry[:] = 0, 0
        if queue[:1] == [text]:
            del queue[0]
            save("notify", queue)


def notify_loop():
    while True:
        notify_once()
        time.sleep(2)


def set_webhook(url):
    need(not url or len(url) <= 500 and re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/?&=%+-]*)?", url),
         "網址必須是 https://")
    with lock:
        write(f"{CONF}/webhook", url, 0o600)
        retry[:] = 0, 0
        if not url:
            queue.clear()
            last_queued[:] = "", 0
            save("notify", queue)


def masked(url):
    m = re.match(r"https?://[^/?]+", url)
    return m[0] + "/…" if m else ""


# ---------- probes ----------
def wpa(*args):
    return sh("/sbin/wpa_cli", "-p", f"{EDGE}/wpa", "-i", "wlan0", *args)[1]


def kv(text):
    return dict(l.split("=", 1) for l in text.splitlines() if "=" in l)


_net_last = [0, 0, time.monotonic()]


def network():
    st, sig = kv(wpa("status")), kv(wpa("signal_poll"))
    ip = (re.search(r"inet addr:([\d.]+)", sh(BB, "ifconfig", "wlan0")[1]) or [None, ""])[1]
    rx = int(read("/sys/class/net/wlan0/statistics/rx_bytes", "0"))
    tx = int(read("/sys/class/net/wlan0/statistics/tx_bytes", "0"))
    now = time.monotonic()
    dt = max(now - _net_last[2], 0.1)
    down, up = (rx - _net_last[0]) * 8 / dt / 1e6, (tx - _net_last[1]) * 8 / dt / 1e6
    _net_last[:] = rx, tx, now
    ssid = st.get("ssid", "")
    try:  # wpa_cli escapes non-ASCII bytes as \xNN
        ssid = ssid.encode("latin-1").decode("unicode_escape").encode("latin-1").decode("utf-8")
    except (UnicodeError, ValueError):
        pass
    return {"ssid": ssid, "ip": ip if st.get("wpa_state") == "COMPLETED" else "", "gw": read(f"{EDGE}/gateway"),
            "dns": read(f"{EDGE}/dns"), "freq": int(sig.get("FREQUENCY", 0) or 0), "rssi": sig.get("RSSI", ""),
            "down": round(max(down, 0), 1), "up": round(max(up, 0), 1)}


def ssh_info():
    peers = []
    for line in read("/proc/net/tcp").splitlines()[1:] + read("/proc/net/tcp6").splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[3] == "01" and f[1].endswith(":0016"):
            h = f[2].split(":")[0][-8:]
            peers.append(socket.inet_ntoa(struct.pack("<I", int(h, 16))))
    fp = sh("/usr/bin/dropbearkey", "-y", "-f", "/etc/dropbear/dropbear_ed25519_host_key")[1]
    m = re.search(r"SHA256[: ][A-Za-z0-9+/=:]+", fp)
    return {"on": sh(BB, "pidof", "dropbear")[0] == 0, "peers": peers,
            "keys": len([l for l in read("/root/.ssh/authorized_keys").splitlines() if l.strip()]),
            "fp": m.group(0) if m else ""}


_cpu_last = [0, 0]
hist = {"cpu": [], "mem": [], "disk": [], "temp": []}


def system():
    f = [int(x) for x in read("/proc/stat").splitlines()[0].split()[1:9]]
    total, idle = sum(f), f[3] + f[4]
    dt, di = total - _cpu_last[0], idle - _cpu_last[1]
    _cpu_last[:] = total, idle
    mi = {l.split(":")[0]: int(l.split()[1]) for l in read("/proc/meminfo").splitlines()}
    where = "/var/lib/lisa-data" if os.path.ismount("/var/lib/lisa-data") else "/"
    v = os.statvfs(where)
    temps = []
    for base in glob.glob("/sys/class/thermal/thermal_zone*"):
        if re.search("cpu|charger_therm", read(base + "/type"), re.I):
            t = read(base + "/temp", "0")
            if t.lstrip("-").isdigit() and 1000 <= int(t) <= 150000:
                temps.append(int(t) / 1000)
    r = {"cpu": round(100 * (dt - di) / dt) if dt > 0 else 0, "cores": os.cpu_count(),
         "mem": round((mi["MemTotal"] - mi["MemAvailable"]) / 1048576, 1), "memT": round(mi["MemTotal"] / 1048576, 1),
         "disk": round((v.f_blocks - v.f_bfree) * v.f_frsize / 1e9, 1), "diskT": round(v.f_blocks * v.f_frsize / 1e9, 1),
         "temp": round(max(temps)) if temps else None, "persist": where != "/", "mv": battery_mv(),
         "uptime": int(float(read("/proc/uptime", "0").split()[0]))}
    for k, val in (("cpu", r["cpu"]), ("mem", r["mem"]), ("disk", r["disk"]), ("temp", r["temp"] or 0)):
        hist[k] = (hist[k] + [val])[-40:]
    return r


def battery_mv():
    """Millivolts from the PMIC's "vbat" thermal zone (power_supply is empty here); None if missing or implausible."""
    for base in glob.glob(f"{THERMAL}/thermal_zone*"):
        if read(base + "/type") == "vbat":
            mv = num(read(base + "/temp"), 0)
            return mv if 2500 <= mv <= 5000 else None
    return None


# ---------- 7 day metrics and low voltage ----------
def metric_rows():
    rows = []
    for line in read(f"{DATA}/metrics.jsonl").split("\n"):
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):  # cut by a power loss
            continue
        if isinstance(r, dict) and isinstance(r.get("t"), int):
            rows.append(r)
    return rows


def record_metrics():
    s = state.get("sys")
    if not s or time.time() < 1_700_000_000 or not os.path.ismount(DATA):
        return
    row = {"t": int(time.time()), **{k: s.get(k) for k in ("cpu", "mem", "disk", "temp", "mv")}}
    rows = (metric_rows() + [row])[-METRICS_KEPT:]
    write(f"{DATA}/metrics.jsonl", "".join(json.dumps(r) + "\n" for r in rows), 0o600)


def metric_history():
    """At most 168 points (hourly over a full week) per value, for the web page."""
    rows = metric_rows()
    step = max(1, -(-len(rows) // 168))

    def mean(chunk, key):
        v = [r[key] for r in chunk if type(r.get(key)) in (int, float)]
        return round(sum(v) / len(v), 1) if v else None

    chunks = [rows[i:i + step] for i in range(0, len(rows), step)]
    return {k: [mean(c, k) for c in chunks] for k in ("cpu", "mem", "disk", "temp", "mv")}


low_samples = []


def check_voltage(mv):
    """True after 3 samples in a row under the threshold and not rising: a drained phone that just got
    power back must not switch itself off again. Off (0) until someone sets it after calibration."""
    limit = num(setting("lowv", "0"), 0)
    low = 3000 <= limit <= 3800 and mv is not None and mv < limit
    if not low:
        low_samples.clear()
        return False
    low_samples.append(mv)
    del low_samples[:-3]
    return len(low_samples) == 3 and low_samples[2] <= low_samples[0]


def low_voltage_shutdown(mv):
    low_samples.clear()
    event("bad", f"電池電壓過低（{mv} mV），自動關機", f"Battery voltage is low ({mv} mV); shutting down")

    def send():  # try to get the warning out first; what fails stays queued for the next boot
        retry[0] = 0
        for _ in range(min(len(queue), 10)):
            notify_once()

    t = threading.Thread(target=send, daemon=True)
    t.start()
    t.join(15)
    power("shutdown", auto=True)


def metrics_loop():
    # one sample a minute, so a short sag under load never reaches 3 in a row
    for i in itertools.count(1):
        time.sleep(60)
        if stopping:
            continue
        mv = battery_mv()
        if check_voltage(mv):
            low_voltage_shutdown(mv)
        elif i % 5 == 0:
            record_metrics()


def boots_left():
    """Read-only: slot attributes of boot_a in the GPT (bits 51-53 retry count, 54 successful)."""
    try:
        for name in os.listdir("/sys/class/block"):
            if "PARTNAME=boot_a\n" not in read(f"/sys/class/block/{name}/uevent") + "\n":
                continue
            disk = os.path.basename(os.path.dirname(os.path.realpath(f"/sys/class/block/{name}")))
            major, minor = map(int, read(f"/sys/class/block/{disk}/dev").split(":"))
            node = "/dev/lisa-gpt-disk"  # /run is mounted nodev
            if not os.path.exists(node):
                os.mknod(node, 0o400 | 0o060000, os.makedev(major, minor))
            bs = int(read(f"/sys/class/block/{disk}/queue/logical_block_size", "4096"))
            with open(node, "rb", buffering=0) as f:
                f.seek(bs)
                head = f.read(bs)
                if head[:8] != b"EFI PART":
                    return None
                lba, count, size = struct.unpack_from("<QII", head, 72)
                f.seek(lba * bs)
                table = f.read((count * size + bs - 1) // bs * bs)
            for i in range(count):
                e = table[i * size:(i + 1) * size]
                if e[56:128].decode("utf-16le", "ignore").rstrip("\0") == "boot_a":
                    attr = struct.unpack_from("<Q", e, 48)[0]
                    return None if attr >> 54 & 1 else attr >> 51 & 7
    except (OSError, ValueError, struct.error):
        pass
    return None


containers, docker_meta = [], {"on": False, "ver": "", "images": ""}


def group_of(label, networks):
    """The Compose project, or the one private network that hand-made containers share."""
    own = [n for n in networks.split(",") if n not in ("", "bridge", "host", "none")]
    return label or (own[0] if len(own) == 1 else "")


def docker_died():
    pid = read(f"{EDGE}/docker.pid")
    return pid.isdigit() and not os.path.exists(f"/proc/{pid}")


def docker_poll(failed):
    if docker_died() and not stopping:
        event("bad", "Docker 已停止，正在重新啟動", "Docker stopped; restarting it")
        start_docker()
        # dockerd marks containers that died with it as stopped by hand, so their restart policy is ignored
        lost = [n for n in read(f"{EDGE}/running").split() if sh("docker", "start", n, timeout=60)[0]]
        if lost:
            event("bad", f"這些容器沒有恢復：{', '.join(lost)[:120]}", f"These containers did not come back: {', '.join(lost)[:120]}")
    rc, ver = sh("docker", "version", "--format", "{{.Server.Version}}")
    docker_meta["on"], docker_meta["ver"] = rc == 0, ver if rc == 0 else ""
    if rc:
        containers.clear()
        return
    out, stats = [], {}
    for l in sh("docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", timeout=30)[1].splitlines():
        p = l.split("|")
        if len(p) == 3:
            stats[p[0]] = p[1:]
    rc, listed = sh("docker", "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.State}}|{{.Status}}|{{.Ports}}|{{.Networks}}|"
                    '{{.Label "com.docker.compose.project"}}')
    if rc or docker_died():
        return  # Docker died just now: an empty list here would make us forget what to start again
    for l in listed.splitlines():
        p = l.split("|", 6)
        if len(p) != 7:
            continue
        n, img, st, status, ports, nets, project = p
        code = re.match(r"Exited \((\d+)\)", status)
        bad = st != "running" and code is not None and code[1] not in ("0", "137", "143")
        out.append({"n": n, "img": img, "on": st == "running", "err": bad, "g": "" if n == PROXY else group_of(project, nets),
                    "cpu": stats.get(n, ["", ""])[0], "mem": stats.get(n, ["", ""])[1].split(" / ")[0],
                    "port": ports.replace("0.0.0.0:", "")})
        if bad and n not in failed:
            event("bad", f"容器 {n} 已停止（結束代碼 {code[1]}）", f"Container {n} stopped (exit code {code[1]})")
        failed.add(n) if bad else failed.discard(n)
    docker_meta["images"] = " ".join(sh("docker", "system", "df", "--format", "{{.Type}} {{.Size}}", timeout=30)[1].splitlines()[:1])
    containers[:] = out
    # oldest first, so databases start before what needs them; front_loop looks after the proxy
    running = "\n".join(c["n"] for c in reversed(out) if c["on"] and c["n"] != PROXY)
    if running != read(f"{EDGE}/running"):
        write(f"{EDGE}/running", running)  # a file in RAM: survives a restart of this program, not of the phone


def docker_loop():
    failed = set()
    while True:
        docker_poll(failed)
        time.sleep(4)


def start_docker():
    subprocess.run(["/run/lisa/docker-probe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, start_new_session=True)


def check(t):
    start = time.monotonic()
    try:
        if t["t"] == "HTTP":
            url = t["a"] if "://" in t["a"] else "http://" + t["a"]
            urllib.request.urlopen(url, timeout=5).read(1)
            ok = True
        elif t["t"] == "TCP":
            host, port = t["a"].rsplit(":", 1)
            socket.create_connection((host, int(port)), 5).close()
            ok = True
        else:
            ok = sh(BB, "ping", "-c", "1", "-W", "3", t["a"], timeout=6)[0] == 0
    except Exception:
        ok = False
    ms = round((time.monotonic() - start) * 1000)
    return ("bad" if not ok else "warn" if ms > 700 else "ok"), (ms if ok else 0)


def watch_loop():
    while True:
        for t in list(targets):
            s, ms = check(t)
            if s != t.get("s") and (s == "bad" or t.get("s") == "bad"):
                if s == "bad":
                    event("bad", f"{t['n']} 沒有回應", f"{t['n']} is not responding")
                else:
                    event("ok", f"{t['n']} 已恢復", f"{t['n']} has recovered", recovery=True)
            t.update(s=s, ms=ms, h=(t.get("h", []) + [s])[-30:])
        for _ in range(60):
            if any("s" not in t for t in targets):
                break
            time.sleep(1)


def fingerprint():
    out = sh("/usr/bin/openssl", "x509", "-in", f"{CONF}/web.crt", "-noout", "-fingerprint", "-sha256")[1]
    return out.split("=", 1)[1] if "=" in out else ""


def check_flags():
    """One-shot notes left by the boot and keeper scripts."""
    rc = read(f"{EDGE}/e2fsck.rc")
    if rc:
        os.unlink(f"{EDGE}/e2fsck.rc")
        if num(rc, 0) >= 4 and rc != "127":  # 127: there is no e2fsck to run
            event("bad", f"資料分區有未修復錯誤（e2fsck {rc}）", f"The data partition has unrepaired errors (e2fsck {rc})")
    restarted = read(f"{EDGE}/restarts")
    if restarted:
        os.unlink(f"{EDGE}/restarts")
        for name in sorted(set(restarted.split())):
            if name == "weston":  # not restarted
                event("bad", "畫面服務已停止，重新開機才能恢復", "The display service stopped; restart the device to restore it")
            else:
                event("bad", f"{name} 服務中斷，已自動重啟", f"The {name} service stopped and was restarted")


def check_backup():
    """Fed by lisa-backup.sh on the PC: warn when it stops succeeding, and restart what a lost PC left stopped."""
    global backup_stale
    now = time.time()
    if now < 1_700_000_000:
        return
    marker = f"{CONF}/backup-stopped"
    try:
        abandoned = now - os.path.getmtime(marker) > 7200
    except OSError:
        abandoned = False
    if abandoned:
        rc, out = sh("docker", "ps", "-aq", "--no-trunc", timeout=60)
        if rc == 0:  # else docker is not up yet: try again shortly
            ids = [i for i in dict.fromkeys(read(marker).split()) if i in out.split()]  # once each, still existing
            failed = [i for i in ids if sh("docker", "start", i, timeout=60)[0] != 0]
            if failed:
                write(marker, " ".join(failed))  # new time stamp: next try in 2 hours
                event("bad", "備份中斷：有容器無法重新啟動", "A backup was interrupted; some containers could not be restarted")
            else:
                os.unlink(marker)
                event("bad", "備份中斷：已重新啟動被停下的容器", "A backup was interrupted; its stopped containers were restarted")
    last = num(read(f"{CONF}/backup_ok"), 0) or num(read(f"{CONF}/backup_since"), 0)  # since: never succeeded yet
    stale = last > 0 and now - last > 36 * 3600
    if stale != backup_stale:
        backup_stale = stale
        if stale:
            event("bad", "超過 36 小時沒有成功的備份", "No successful backup for more than 36 hours")
        else:
            event("ok", "備份已恢復", "Backups are working again", recovery=True)


def status_loop():
    was_up, fp = None, ""
    hot = full = volatile = False
    while True:
        try:
            open(f"{EDGE}/agent.beat", "w").close()  # the launch script kills an agent that stops doing this
            net, ssh, sysinfo, boots = network(), ssh_info(), system(), boots_left()
            up = bool(net["ip"])
            if was_up is not None and up != was_up:
                event("ok", "Wi-Fi 已重新連線", "Wi-Fi reconnected", recovery=True) if up else event("bad", "Wi-Fi 已中斷", "Wi-Fi disconnected")
            was_up = up
            # warnings only; thresholds with hysteresis so a reading on the edge does not flood the log
            t, used = sysinfo["temp"] or 0, sysinfo["disk"] / (sysinfo["diskT"] or 1)
            if not hot and t >= 70:
                hot = True
                event("bad", f"機身溫度過高 {t}°C", f"Device temperature is high: {t}°C")
            elif hot and t < 65:
                hot = False
            if not full and used > 0.85:
                event("bad", "儲存空間使用超過 85%", "Storage is more than 85% full")
            full = used > 0.85
            if not volatile and not sysinfo["persist"] and time.monotonic() - boot_time > 120:
                volatile = True
                event("bad", "資料分區未掛載：目前使用記憶體，重開機會遺失", "Data partition not mounted: running from RAM, data is lost on reboot")
            check_flags()
            check_backup()
            # never leave the USB backup path down
            if "inet addr" not in sh(BB, "ifconfig", "usb0")[1]:
                sh(BB, "ifconfig", "usb0", "169.254.42.1", "netmask", "255.255.0.0", "up")
            usb_link = read("/sys/class/net/usb0/carrier") == "1"
            fp = fp or fingerprint()
            with lock:
                if pair["code"] and time.time() > pair["until"]:
                    pair["code"] = ""
                state.update(net=net, ssh=ssh, sys=sysinfo, boots=boots, usb=usb_link, fp=fp)
                write_panel()
        except Exception as e:
            print("status_loop", repr(e), file=sys.stderr, flush=True)
        time.sleep(3)


def open_events():
    return [e for e in events if not e["ack"]]


def write_panel():
    n, s = state.get("net", {}), state.get("sys", {})
    opened = open_events()
    bad = next((e for e in opened if e["s"] == "bad"), opened[0] if opened else None)
    lines = {
        "name": setting("name", "Lisa Server"), "ip": n.get("ip", ""), "ssid": n.get("ssid", ""),
        "rssi": n.get("rssi", ""), "freq": n.get("freq", ""), "down": n.get("down", ""), "up": n.get("up", ""),
        "usb": int(state.get("usb", False)), "cpu": s.get("cpu", ""), "mem": s.get("mem", ""), "memt": s.get("memT", ""),
        "disk": s.get("disk", ""), "diskt": s.get("diskT", ""), "temp": s.get("temp") or "",
        "issues": len(opened), "level": bad["s"] if bad else "ok", "alert_zh": bad["z"] if bad else "",
        "alert_en": bad["e"] if bad else "", "docker": int(docker_meta["on"]), "pair": pair["code"],
        "screen": int(state.get("screen", True)), "fp": state.get("fp", "")[:23], "seq": next(panel_seq),
    }
    text = "".join(f"{k}={str(v).replace(chr(10), ' ')}\n" for k, v in lines.items())
    text += "".join(f"c={c['n']}|{'ok' if c['on'] else 'bad' if c['err'] else 'off'}\n" for c in containers[:8])
    write(f"{EDGE}/panel.txt", text)
    url = f"https://{n.get('ip')}" if n.get("ip") else "https://169.254.42.1"
    if url != state.get("url"):
        try:  # ASCII output: two characters per module, '#' is dark
            out = subprocess.run(["/usr/bin/qrencode", "-t", "ASCII", "-m", "0", url], capture_output=True, text=True, timeout=10, check=True).stdout
            write(f"{EDGE}/qr.txt", "".join("".join("1" if c == "#" else "0" for c in l[::2]) + "\n" for l in out.split("\n") if l))
            state["url"] = url
        except (OSError, subprocess.SubprocessError) as e:
            print("qrencode", e, file=sys.stderr)


def new_code():
    with lock:
        pair.update(code=f"{secrets.randbelow(10**6):06d}", until=time.time() + 60)
        write_panel()


def backlight(on):
    base = "/sys/class/backlight/panel0-backlight"
    mx = int(read(base + "/max_brightness", "0") or 0)
    pct = max(10, min(100, num(read(f"{UI}/brightness") or setting("brightness", "60"), 60)))
    try:
        with open(base + "/brightness", "w") as f:
            f.write(str(mx * pct // 100 if on else 0))
    except OSError:
        pass


def panel_loop():
    """Commands from the on-screen panel, and screen blanking."""
    awake_at, on = time.time(), True
    state["screen"] = True
    while True:
        cmd = read(f"{UI}/cmd")
        if cmd:
            try:
                os.unlink(f"{UI}/cmd")
            except OSError:
                pass
            if cmd == "pair":
                new_code()
            elif cmd in ("reboot", "shutdown"):
                power(cmd)
        try:
            awake_at = max(awake_at, os.stat(f"{UI}/touch").st_mtime)
        except OSError:
            pass
        minutes = num(setting("off", "5"), 5)
        want = minutes == 0 or time.time() - awake_at < minutes * 60
        if time.time() < 1_700_000_000 or boot_time + 120 > time.monotonic():
            want = True  # clock not set yet: do not blank on a time jump
        if want != on:
            on = want
            backlight(on)
            with lock:
                state["screen"] = on
                write_panel()
        time.sleep(0.5)


def power(what, auto=False):
    if not auto:  # the caller has already said why
        event("ok", {"reboot": "使用者要求重新開機", "shutdown": "使用者要求關機", "fastboot": "使用者要求進入 FASTBOOT"}[what],
              f"Power action: {what}")

    def run():
        global stopping
        stopping = True
        try:
            open(f"{EDGE}/stopping", "w").close()  # the log copier lets go of the data partition
        except OSError:
            pass
        time.sleep(1)
        # TERM lets dockerd stop containers cleanly; restart policy brings them back after boot.
        pid = read(f"{EDGE}/docker.pid")
        if pid.isdigit():
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
            for _ in range(40):
                if not os.path.exists(f"/proc/{pid}"):
                    break
                time.sleep(0.5)
        os.sync()
        sh(BB, "umount", "/var/lib/lisa-data/docker")
        for _ in range(5):
            if sh(BB, "umount", "/var/lib/lisa-data")[0] == 0:
                break
            time.sleep(0.5)
        else:
            sh(BB, "mount", "-o", "remount,ro", "/var/lib/lisa-data")
        os.sync()
        if what == "fastboot":
            subprocess.Popen(["/run/lisa/return"])
        else:
            # the Magisk busybox has no reboot applet; the system one does
            rc, out = sh("/sbin/reboot" if what == "reboot" else "/sbin/poweroff", "-f")
            event("bad", f"電源動作失敗：{out[:80]}", f"Power action failed ({rc}): {out[:80]}")

    threading.Thread(target=run, daemon=True).start()


# ---------- actions ----------
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}")
IMAGE = re.compile(r"[a-z0-9][a-zA-Z0-9._/:@-]{0,199}")


def need(ok, msg="invalid input"):
    if not ok:
        raise ValueError(msg)


def change_wifi(ssid, password):
    need(1 <= len(ssid.encode()) <= 32 and 8 <= len(password) <= 63, "SSID 或密碼長度不符")
    old = kv(wpa("status")).get("id", "0")
    psk = hashlib.pbkdf2_hmac("sha1", password.encode(), ssid.encode(), 4096, 32).hex()
    new = wpa("add_network")
    need(new.isdigit(), "wpa_cli failed")
    for k, v in (("ssid", ssid.encode().hex()), ("psk", psk), ("sae_password", json.dumps(password)),
                 ("key_mgmt", "WPA-PSK SAE"), ("ieee80211w", "1")):
        wpa("set_network", new, k, v)
    def finish():
        time.sleep(1)  # let the HTTP reply leave over the current network first
        wpa("select_network", new)
        for _ in range(30):
            time.sleep(1)
            st = kv(wpa("status"))
            if st.get("wpa_state") == "COMPLETED" and st.get("id") == new:
                write(f"{CONF}/wifi-private.conf",
                      f"ctrl_interface={EDGE}/wpa\nnetwork={{\nssid={ssid.encode().hex()}\npsk={psk}\n"
                      f"sae_password={json.dumps(password)}\nkey_mgmt=WPA-PSK SAE\nieee80211w=1\n}}\n", 0o600)
                renew_dhcp()
                event("ok", "已切換 Wi-Fi 網路", "Wi-Fi network changed")
                return
        wpa("remove_network", new)
        wpa("select_network", old)
        renew_dhcp()
        event("bad", "無法連上新的 Wi-Fi，已改回原本的網路", "The new Wi-Fi could not be joined; the previous network was restored")

    threading.Thread(target=finish, daemon=True).start()


def renew_dhcp():
    pid = read(f"{EDGE}/udhcpc.pid")
    if pid.isdigit():
        for sig in (signal.SIGUSR2, signal.SIGUSR1):
            try:
                os.kill(int(pid), sig)
            except OSError:
                pass
            time.sleep(1)


def run_args(name, image, port, memory, volumes="", env=""):
    """Validated `docker run` arguments, and the env file text: values stay off the command line."""
    need(NAME.fullmatch(name), "名稱只能用英數、底線、點和連字號")
    need(IMAGE.fullmatch(image), "映像名稱格式不符")
    need(not port or re.fullmatch(r"\d{1,5}:\d{1,5}", port), "連接埠格式為 主機:容器")
    need(not port or int(port.split(":")[0]) not in RESERVED, "這個主機連接埠由系統使用")
    need(memory in ("256m", "512m", "1g"))
    args = ["docker", "run", "-d", "--name", name, "--restart", "unless-stopped", "--memory", memory,
            "--pids-limit", "512", "--security-opt", "no-new-privileges", "--cpus", "4"]
    if port:
        args += ["-p", "0.0.0.0:" + port]  # Docker's default also opens IPv6, which may be reachable from the internet
    for line in filter(None, volumes.replace("\r\n", "\n").split("\n")):
        m = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,63}:(/[A-Za-z0-9_./-]{1,200})", line)
        need(m and m[1].strip("/.") and ".." not in m[1].split("/"), "資料卷格式為 名稱:/路徑")
        args += ["-v", line]
    lines = list(filter(None, env.replace("\r\n", "\n").split("\n")))
    need(all(re.match(r"[A-Za-z_][A-Za-z0-9_]*=", l) and l.isprintable() for l in lines), "環境變數每行格式為 KEY=值")
    return args + [image], "".join(l + "\n" for l in lines)


def deploy(name, image, port, memory, volumes="", env=""):
    args, envtext = run_args(name, image, port, memory, volumes, env)
    need(all(c["n"] != name for c in containers), "這個名稱已被使用")
    need(os.path.ismount("/var/lib/lisa-data"), "資料分區未掛載，暫停部署")
    path = ""
    if envtext:  # in RAM (/run), removed as soon as docker has read it
        fd, path = tempfile.mkstemp(dir=EDGE, prefix="env-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(envtext)
        args[-1:-1] = ["--env-file", path]

    def run():
        rc, out = sh(*args, timeout=900)
        if path:
            os.unlink(path)
        if rc == 0:
            event("ok", f"已部署 {name}", f"Deployed {name}")
        else:
            msg = out.splitlines()[-1][:160] if out else ""
            event("bad", f"部署 {name} 失敗：{msg}", f"Deploying {name} failed: {msg}")

    threading.Thread(target=run, daemon=True).start()


# ---------- compose ----------
# The YAML from the web is parsed here (a strict subset), checked against allow lists, and handed to Compose as
# JSON, so Compose cannot read it differently. Its normalised output is checked again and that is what runs.
SERVICE_KEYS = set("image command entrypoint environment ports volumes networks depends_on restart healthcheck "
                   "mem_limit cpus pids_limit labels user working_dir".split())
PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")  # no "_": <project>_<volume> stays unambiguous
YAML_KEY = re.compile(r"""("(?:\\.|[^"\\])*"|'(?:[^']|'')*'|[A-Za-z0-9_][A-Za-z0-9_./-]*) *:(?: +(.*))?""")
YAML_COMMENT = re.compile(r"""((?<![^\s\[{,:])(?:"(?:\\.|[^"\\])*"|'(?:[^']|'')*'))|(?<!\S)#.*""")
compose_lock = threading.Lock()


def unique(pairs):
    need(len({k for k, _ in pairs}) == len(pairs), "YAML 有重複的鍵")
    return dict(pairs)


def yaml_value(text):
    if text[0] in '[{"':  # flow lists, maps and double quotes: JSON spelling only
        try:
            return json.loads(text, object_pairs_hook=unique)
        except json.JSONDecodeError:
            need(False, f'[ ]、{{ }} 與雙引號需用 JSON 寫法（字串加雙引號）：{text[:40]}')
    if text[0] == "'":
        need(re.fullmatch(r"'(?:[^']|'')*'", text), "YAML 引號格式不符")
        return text[1:-1].replace("''", "'")
    need(text[0] not in "&*!|>%@`]},?" and text != "-" and not text.startswith("- ") and ": " not in text
         and not text.endswith(":"), f"不支援的 YAML 寫法：{text[:40]}")
    if text in ("null", "Null", "NULL", "~"):
        return None
    if text in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return text.lower() == "true"
    return int(text) if re.fullmatch(r"-?(0|[1-9][0-9]{0,15})", text) else text


def yaml_load(text):
    """Block maps and lists with one-line values. Anchors, tags, block text, tabs and the rest are refused."""
    lines, pos = [], 0
    for raw in text.replace("\r\n", "\n").split("\n"):
        need(raw.isprintable(), "YAML 不可含 Tab 或控制字元")
        line = YAML_COMMENT.sub(lambda m: m[1] or "", raw).rstrip()
        if line:
            lines.append((len(line) - len(line.lstrip(" ")), line.lstrip(" ")))
    if lines[:1] == [(0, "---")]:
        del lines[0]
    need(lines, "YAML 是空的")

    def item(line):
        return line == "-" or line.startswith("- ")

    def block(depth):
        nonlocal pos
        need(depth < 20, "YAML 層數太多")
        indent, seq = lines[pos][0], item(lines[pos][1])
        out = [] if seq else {}
        while pos < len(lines) and lines[pos][0] >= indent:
            found, line = lines[pos]
            need(found == indent, f"YAML 縮排不符或不支援多行值：{line[:40]}")
            if seq:
                if not item(line):
                    break
                rest = line[1:].lstrip(" ")
                if rest and (item(rest) or YAML_KEY.fullmatch(rest)):  # "- key: value": a block inside the item
                    lines[pos] = (indent + len(line) - len(rest), rest)
                    out.append(block(depth + 1))
                    continue
                pos += 1
                nested = not rest and pos < len(lines) and lines[pos][0] > indent
                out.append(block(depth + 1) if nested else yaml_value(rest) if rest else None)
            else:
                m = YAML_KEY.fullmatch(line)
                need(m, f"不支援的 YAML 寫法：{line[:40]}")
                key = yaml_value(m[1]) if m[1][0] in "\"'" else m[1]
                need(key not in out, "YAML 有重複的鍵")
                pos += 1
                nested = not m[2] and pos < len(lines) and (
                    lines[pos][0] > indent or lines[pos][0] == indent and item(lines[pos][1]))
                out[key] = block(depth + 1) if nested else yaml_value(m[2]) if m[2] else None
        return out

    result = block(0)
    need(pos == len(lines), "YAML 結構不符")
    return result


def only(value, allowed, where):
    need(isinstance(value, dict), f"{where} 格式不符")
    extra = ", ".join(sorted(str(k) for k in set(value) - set(allowed)))
    need(not extra, f"{where} 不允許：{extra[:120]}")
    return value


def compose_keys(doc):
    """Before Compose sees the file: env_file, include, extends, secrets and the like would read host files."""
    only(doc, ("version", "name", "services", "volumes", "networks"), "最上層")
    need(isinstance(doc.get("services"), dict) and doc["services"], "沒有 services")
    for name, service in doc["services"].items():
        only(service, SERVICE_KEYS, f"服務 {name[:40]}")
    for kind, allowed in (("volumes", ("labels",)), ("networks", ("labels", "internal"))):
        need(isinstance(doc.get(kind) or {}, dict), f"{kind} 格式不符")
        for name, value in (doc.get(kind) or {}).items():
            only(value or {}, allowed, f"{kind} {name[:40]}")


def compose_check(cfg, project):
    """Allow list over `compose config --format json`; adds the same limits a single deploy gets."""
    def strings(value, where, empty=False):
        need(isinstance(value, dict) and all(isinstance(v, str) or empty and v is None for v in value.values()),
             f"{where} 格式不符")
        return value

    def labels(value):
        need(not any(k.lower().startswith("com.docker.") for k in strings(value, "labels")), "labels 不可用 com.docker.")

    only(cfg, ("name", "services", "volumes", "networks"), "最上層")
    volumes, networks, services = (cfg.get(k) or {} for k in ("volumes", "networks", "services"))
    need(all(isinstance(x, dict) for x in (volumes, networks, services)) and services, "設定格式不符")
    # a custom "name" would attach a volume or network that already exists ("host" is one)
    need(all(NAME.fullmatch(k) for k in (*volumes, *networks)), "volumes／networks 名稱不符")
    for key, v in volumes.items():
        only(v, ("name", "labels"), f"volumes {key}")
        need(v.get("name") == f"{project}_{key}", f"volumes {key} 不可指定名稱")
        labels(v.get("labels") or {})
    for key, v in networks.items():
        only(v, ("name", "labels", "internal", "ipam"), f"networks {key}")
        need(v.get("name") == f"{project}_{key}" and not v.get("ipam"), f"networks {key} 不可指定名稱或 ipam")
        labels(v.get("labels") or {})
    for name, s in services.items():
        where = f"服務 {name[:40]}"
        need(NAME.fullmatch(name), f"{where} 名稱不符")
        only(s, SERVICE_KEYS, where)
        need(isinstance(s.get("image"), str) and IMAGE.fullmatch(s["image"]), f"{where} 映像名稱格式不符")
        for m in s.get("volumes") or []:
            only(m, ("type", "source", "target", "read_only", "volume"), f"{where} volumes")
            need(m.get("type") == "volume" and m.get("source") in volumes and not m.get("volume"),
                 f"{where} 只能掛載具名資料卷")
            need(str(m.get("target", "")).startswith("/") and m["target"].strip("/."), f"{where} 掛載路徑不符")
        for p in s.get("ports") or []:
            only(p, ("mode", "target", "published", "protocol", "host_ip", "name", "app_protocol"), f"{where} ports")
            need(p.get("mode", "ingress") == "ingress", f"{where} ports 不允許 host 模式")
            p["host_ip"] = p.get("host_ip") or "0.0.0.0"  # not IPv6, as in run_args
            m = re.fullmatch(r"(\d{1,5})(?:-(\d{1,5}))?", str(p.get("published") or "0"))
            need(m and not any(int(m[1]) <= r <= int(m[2] or m[1]) for r in RESERVED), f"{where} 的主機連接埠由系統使用")
        joined = s.get("networks") or {}
        need(isinstance(joined, dict) and set(joined) <= set(networks), f"{where} networks 不符")
        for v in joined.values():
            only(v or {}, ("aliases",), f"{where} networks")
        needs = s.get("depends_on") or {}
        need(isinstance(needs, dict) and set(needs) <= set(services), f"{where} depends_on 不符")
        for v in needs.values():
            only(v, ("condition", "required", "restart"), f"{where} depends_on")
        only(s.get("healthcheck") or {}, ("test", "interval", "timeout", "retries", "start_period", "start_interval",
                                          "disable"), f"{where} healthcheck")
        strings(s.get("environment") or {}, f"{where} environment", empty=True)
        labels(s.get("labels") or {})
        for k in ("command", "entrypoint"):
            v = s.get(k)
            need(v is None or isinstance(v, str) or isinstance(v, list) and all(isinstance(x, str) for x in v),
                 f"{where} {k} 格式不符")
        need(all(isinstance(s.get(k, ""), str) for k in ("user", "working_dir")), f"{where} user／working_dir 格式不符")
        s.setdefault("restart", "unless-stopped")
        need(re.fullmatch(r"no|always|unless-stopped|on-failure(:\d+)?", str(s["restart"])), f"{where} restart 不符")
        s.setdefault("mem_limit", str(512 << 20))
        s.setdefault("cpus", 4)
        s.setdefault("pids_limit", 512)
        need(6 << 20 <= int(str(s["mem_limit"])) <= 4 << 30, f"{where} mem_limit 需在 6m 到 4g")
        need(0 < float(str(s["cpus"])) <= 4, f"{where} cpus 需在 0 到 4")
        need(1 <= int(str(s["pids_limit"])) <= 4096, f"{where} pids_limit 需在 1 到 4096")
        s["security_opt"] = ["no-new-privileges:true"]
    return cfg


def compose_plugin():
    return f"{DATA}/docker-config/cli-plugins/docker-compose"


def compose_verified():
    path, h = compose_plugin(), hashlib.sha256()
    need(os.path.isfile(path), f"尚未安裝 Compose 外掛：需要 docker/compose {COMPOSE_VERSION} 的 "
                               f"docker-compose-linux-aarch64，放到 {path} 並 chmod 755")
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    need(h.hexdigest() == COMPOSE_SHA, f"Compose 外掛的 SHA-256 不符（需要 {COMPOSE_VERSION}）")
    return path


def compose_run(folder, project, file, *args, timeout=60):
    """(exit code, stdout, stderr). Nothing from the agent's environment reaches ${VARIABLES} in the file."""
    env = {"PATH": os.environ["PATH"], "HOME": folder, "DOCKER_HOST": DOCKER_HOST,
           "DOCKER_CONFIG": f"{DATA}/docker-config"}
    p = subprocess.run([compose_plugin(), "-p", project, "--project-directory", folder, "-f", file, *args], cwd=folder,
                       env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def compose_folder(name):
    need(PROJECT.fullmatch(name), "專案名稱只能用小寫英數和連字號")
    need(os.path.ismount(DATA), "資料分區未掛載")
    return f"{DATA}/apps/compose/{name}"


def compose_later(name, done, zh, en, work):
    """Run a slow Compose command in the background; the caller holds compose_lock."""
    def run():
        try:
            rc, _, err = work()
            if rc is None:
                event("ok", f"{name}：{err}", f"{name}: already up to date")
            elif rc == 0:
                done()
                event("ok", f"已{zh} {name}", f"Compose {en} finished: {name}")
            else:
                msg = err.strip().splitlines()[-1][:160] if err.strip() else ""
                event("bad", f"{zh} {name} 失敗：{msg}", f"Compose {en} failed for {name}: {msg}")
        except (OSError, subprocess.TimeoutExpired) as e:
            event("bad", f"{zh} {name} 失敗", f"Compose {en} failed for {name}: {type(e).__name__}")
        finally:
            compose_lock.release()

    threading.Thread(target=run, daemon=True).start()


def compose_up(name, text):
    folder = compose_folder(name)
    doc = yaml_load(text)
    compose_keys(doc)
    doc.pop("name", None)
    doc.pop("version", None)
    compose_verified()
    need(compose_lock.acquire(blocking=False), "另一個 Compose 操作進行中")
    started = False
    try:
        with tempfile.TemporaryDirectory(dir=EDGE, prefix="compose-") as tmp:
            write(f"{tmp}/in.json", json.dumps(doc, ensure_ascii=False), 0o600)
            rc, out, err = compose_run(tmp, name, f"{tmp}/in.json", "config", "--format", "json")
        need(rc == 0, err.strip()[-200:])
        final = json.dumps(compose_check(json.loads(out), name), ensure_ascii=False)
        os.makedirs(folder, 0o700, exist_ok=True)
        write(f"{folder}/compose.yaml", text, 0o600)
        write(f"{folder}/compose.json", final, 0o600)
        compose_later(name, lambda: None, "部署", "deploy", lambda: compose_run(
            folder, name, f"{folder}/compose.json", "up", "-d", "--remove-orphans", timeout=900))
        started = True
    finally:
        if not started:
            compose_lock.release()


def compose_down(name):
    """Removes containers and networks; named volumes are kept."""
    folder = compose_folder(name)
    need(os.path.isfile(f"{folder}/compose.json"), "找不到這個專案")
    compose_verified()
    need(compose_lock.acquire(blocking=False), "另一個 Compose 操作進行中")

    def forget():
        for f in ("compose.json", "compose.yaml"):
            if os.path.exists(f"{folder}/{f}"):
                os.unlink(f"{folder}/{f}")
        os.rmdir(folder)

    def down():
        leaving.add(name)  # a network the proxy is still in cannot be removed
        try:
            proxy_sync()
            return compose_run(folder, name, f"{folder}/compose.json", "down", "--remove-orphans", timeout=300)
        finally:
            leaving.discard(name)

    compose_later(name, forget, "刪除", "remove", down)


def inspect(*names):
    """name -> `docker inspect` object; names that do not exist are left out."""
    out = sh("docker", "inspect", "--type", "container", *names, timeout=30)[1] if names else ""
    try:
        return {c["Name"].lstrip("/"): c for c in json.loads(out)}
    except ValueError:
        return {}


def project_containers(name):
    ids = sh("docker", "ps", "-aq", "--no-trunc", "--filter", f"label=com.docker.compose.project={name}")
    return list(inspect(*ids[1].split()).values()) if ids[0] == 0 else []


def settled(name, restarts, limit=90, calm=30, pause=5):
    """True once every container of the project has stayed up for `calm` seconds and none is unhealthy or restarting."""
    start = time.monotonic()
    while True:
        time.sleep(pause)
        found, waiting = project_containers(name), False
        for c in found:
            s = c["State"]
            health = (s.get("Health") or {}).get("Status")
            if (s["Restarting"] or c["RestartCount"] > restarts.get(c["Id"], 0) or health == "unhealthy"
                    or s["Status"] == "exited" and s["ExitCode"] != 0):
                return False
            waiting |= health == "starting" or s["Status"] == "created"
        spent = time.monotonic() - start
        if found and not waiting and spent >= calm:
            return True
        if spent >= limit:
            return False


def compose_update(name):
    """Pull newer images and recreate; if the project does not settle, put the old images back. Data is not rolled back."""
    folder = compose_folder(name)
    file = f"{folder}/compose.json"
    need(os.path.isfile(file), "找不到這個專案")
    compose_verified()
    need(compose_lock.acquire(blocking=False), "另一個 Compose 操作進行中")

    def work():
        before = project_containers(name)
        old = {c["Config"]["Image"]: c["Image"] for c in before}
        restarts = {c["Id"]: c["RestartCount"] for c in before}
        pulled = compose_run(folder, name, file, "pull", timeout=900)
        if pulled[0] != 0:
            return pulled  # nothing was changed
        changed = {ref: i for ref, i in old.items() if sh("docker", "image", "inspect", "-f", "{{.Id}}", ref)[1] != i}
        if before and not changed:
            return None, "", "已是最新版本"
        up = compose_run(folder, name, file, "up", "-d", timeout=900)
        if up[0] == 0 and settled(name, restarts):
            return up
        for ref, i in changed.items():
            sh("docker", "tag", i, ref)
        back = compose_run(folder, name, file, "up", "-d", timeout=900)
        ok = back[0] == 0 and settled(name, restarts)
        return 1, "", "新版無法正常執行，" + ("已換回原本的映像" if ok else "換回原本的映像也失敗，請查看日誌")

    compose_later(name, lambda: None, "更新映像", "update", work)


# ---------- groups, volumes, images, details ----------
VOLUME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


def background(work, zh, en):
    """work() returns an error text, or "" when it went well."""
    def run():
        try:
            error = work()
        except (OSError, ValueError, KeyError) as e:
            error = str(e)
        if error:
            event("bad", f"{zh}失敗：{error[:160]}", f"{en} failed: {error[:160]}")
        else:
            event("ok", f"{zh}完成", f"{en} finished")

    threading.Thread(target=run, daemon=True).start()


def group_act(a, group):
    # `docker ps` lists the newest first; what others depend on was created first
    names = [c["n"] for c in reversed(containers) if group and c["g"] == group]
    need(names, "找不到這個群組")

    def work():
        errors = []
        if a != "gstart":
            errors += [n for n in reversed(names) if sh("docker", "stop", n, timeout=60)[0]]
        if a != "gstop":
            errors += [n for n in names if sh("docker", "start", n, timeout=60)[0]]
        return ", ".join(errors)

    zh, en = {"gstart": ("啟動", "Start"), "gstop": ("停止", "Stop"), "grestart": ("重新啟動", "Restart")}[a]
    background(work, f"{zh} {group} ", f"{en} {group}")


def storage():
    rc, out = sh("docker", "system", "df", "-v", "--format", '{"v":{{json .Volumes}},"i":{{json .Images}}}', timeout=60)
    need(rc == 0, out[-200:])
    d, users = json.loads(out), {}
    for name, c in inspect(*sh("docker", "ps", "-aq")[1].split()).items():
        for m in c["Mounts"]:
            if m["Type"] == "volume":
                users.setdefault(m["Name"], []).append(name)
    unused = [i for i in d["i"] or [] if str(i.get("Containers")) == "0"]
    return {"v": sorted(({"n": v["Name"], "size": v["Size"], "by": sorted(users.get(v["Name"], []))} for v in d["v"] or []),
                        key=lambda v: (not v["by"], v["n"])),
            "i": len(d["i"] or []), "iu": [f"{i['Repository']}:{i['Tag']} ({i['Size']})" for i in unused]}


def confirm_text(volume):
    return volume if len(volume) <= 40 else volume[:12]  # nobody types a 64 digit name


def remove_volume(name, typed):
    need(VOLUME.fullmatch(name), "資料卷名稱不符")
    need(typed == confirm_text(name), "輸入的名稱不符，沒有刪除")
    rc, out = sh("docker", "volume", "rm", name, timeout=120)  # docker itself refuses one that a container uses
    need(rc == 0, "仍有容器使用這個資料卷" if "in use" in out else out[-200:])
    event("ok", f"已刪除資料卷 {confirm_text(name)}", f"Deleted volume {confirm_text(name)}")


def prune_images():
    need(compose_lock.acquire(blocking=False), "另一個 Compose 操作進行中")

    def work():
        try:
            rc, out = sh("docker", "image", "prune", "-a", "-f", timeout=300)
            return out[-160:] if rc else ""
        finally:
            compose_lock.release()

    background(work, "清理未使用的映像", "Image clean-up")


def container_info(name):
    c = inspect(name).get(name)
    need(c, "找不到這個容器")
    s, h = c["State"], c["HostConfig"]
    return {"started": s["StartedAt"][:19], "restarts": c["RestartCount"], "policy": h["RestartPolicy"]["Name"] or "no",
            "health": (s.get("Health") or {}).get("Status", ""), "exit": s["ExitCode"], "status": s["Status"],
            "nets": sorted(c["NetworkSettings"]["Networks"]), "memory": h["Memory"], "id": c["Image"][7:19],
            "mounts": [f"{m.get('Name') or m['Source']} → {m['Destination']}" + ("" if m["RW"] else " (ro)") for m in c["Mounts"]],
            "env": sorted({e.split("=")[0] for e in c["Config"]["Env"] or []})}  # names only: values hold passwords


# ---------- reverse proxy ----------
HOST = re.compile(r"(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
leaving = set()  # Compose projects being deleted
proxy_lock = threading.Lock()
proxy = {"up": False, "certs": {}, "warned": set(), "since": 0, "fails": 0, "retry": 0, "told": False}


def routes():
    return load("routes", [])


def set_route(host, container, port):
    host = host.strip().lower()
    need(HOST.fullmatch(host), "網域名稱格式不符，例如 app.example.com")
    need(port.isascii() and port.isdigit() and 1 <= int(port) <= 65535, "連接埠需為 1 到 65535")
    c = inspect(container).get(container) if NAME.fullmatch(container) and container != PROXY else None
    need(c, "找不到這個容器")
    need(set(c["NetworkSettings"]["Networks"]) - {"host", "none"}, "這個容器使用主機網路，不能設定路由")
    with lock:
        kept = [r for r in routes() if r["h"] != host]
        need(len(kept) < 50, "最多 50 個路由")
        save("routes", sorted(kept + [{"h": host, "c": container, "p": int(port)}], key=lambda r: r["h"]))
    proxy["certs"].pop(host, None)


def remove_route(host):
    with lock:
        kept = [r for r in routes() if r["h"] != host]
        need(len(kept) < len(routes()), "找不到這個路由")
        save("routes", kept)


def proxy_config(items, token):
    """items: [(host, url or "")]. JSON is valid YAML, so names never need quoting rules."""
    http = {"routers": {}, "services": {}}
    for i, (host, url) in enumerate(items):
        base = host.split(".", 1)[1]
        # one wildcard certificate: names of services do not show up in public certificate logs
        tls = {"certResolver": "cf", "domains": [{"main": base, "sans": ["*." + base]}]} if token and "." in base else {}
        http["routers"][f"r{i}"] = {"rule": f"Host(`{host}`)", "entryPoints": ["websecure"], "service": f"r{i}", "tls": tls}
        http["services"][f"r{i}"] = {"loadBalancer": {"servers": [{"url": url}] if url else []}}
    # everything else, an IP address included, reaches this program with its own certificate
    tcp = {"routers": {"console": {"rule": "HostSNI(`*`)", "entryPoints": ["websecure"], "service": "console",
                                   "tls": {"passthrough": True}}},
           "services": {"console": {"loadBalancer": {"servers": [{"address": f"host.docker.internal:{CONSOLE_PORT}"}]}}}}
    return json.dumps({**({"http": http} if items else {}), "tcp": tcp}, indent=1)


def proxy_sync():
    """Point every route at its container as it is now, and be in exactly the networks that takes."""
    with proxy_lock:
        wanted = routes()
        found = inspect(PROXY, *{r["c"] for r in wanted})
        me = found.get(PROXY)
        if not me or not me["State"]["Running"]:
            return
        joined, needed, items = set(me["NetworkSettings"]["Networks"]), {"bridge"}, []
        for r in wanted:
            c, url = found.get(r["c"]), ""
            if c and c["State"]["Running"] and c["Config"]["Labels"].get("com.docker.compose.project") not in leaving:
                nets = c["NetworkSettings"]["Networks"]
                own = sorted(n for n in nets if n not in ("bridge", "host", "none"))
                net = next((n for n in own if n in joined), own[0] if own else "")
                if net:
                    needed.add(net)
                    if net in joined or sh("docker", "network", "connect", net, PROXY)[0] == 0:
                        joined.add(net)
                        url = f"http://{r['c']}:{r['p']}"
                elif nets.get("bridge", {}).get("IPAddress"):  # the default bridge has no names
                    url = f"http://{nets['bridge']['IPAddress']}:{r['p']}"
            items.append((r["h"], url))
        text, path = proxy_config(items, bool(read(f"{CONF}/cf_token"))), f"{DATA}/proxy/conf/routes.yml"
        if read(path) != text:
            write(path, text, 0o600)
        for net in joined - needed:
            sh("docker", "network", "disconnect", net, PROXY)


def proxy_args():
    args = ["docker", "run", "-d", "--name", PROXY, "--restart", "no", "--memory", "256m", "--pids-limit", "512",
            "--read-only", "--cap-drop", "ALL", "--cap-add", "NET_BIND_SERVICE", "--security-opt", "no-new-privileges",
            "--add-host", "host.docker.internal:host-gateway", "-p", "0.0.0.0:80:80",
            "-p", "0.0.0.0:443:443",
            "-p", f"127.0.0.1:{PING_PORT}:8080", "-v", f"{DATA}/proxy/conf:/conf:ro", "-v", f"{DATA}/proxy/acme:/acme"]
    flags = ["--global.checknewversion=false", "--global.sendanonymoususage=false", "--log.level=WARN", "--ping=true",
             "--global.aliasheadersstrategy=delete",
             "--providers.file.directory=/conf", "--entrypoints.web.address=:80", "--entrypoints.websecure.address=:443",
             "--entrypoints.web.http.redirections.entrypoint.to=websecure",
             "--entrypoints.web.http.redirections.entrypoint.scheme=https"]
    token = read(f"{CONF}/cf_token")
    if token:  # as a file: `docker inspect` shows environment values
        args += ["-v", f"{CONF}/cf_token:/cf_token:ro", "-e", "CF_DNS_API_TOKEN_FILE=/cf_token"]
        flags += ["--certificatesresolvers.cf.acme.storage=/acme/acme.json",
                  "--certificatesresolvers.cf.acme.dnschallenge.provider=cloudflare",
                  "--certificatesresolvers.cf.acme.dnschallenge.resolvers=1.1.1.1:53,8.8.8.8:53"]
    mark = digest(json.dumps([args, PROXY_IMAGE, flags, token]))[:16]
    return args + ["--label", f"lisa.args={mark}", PROXY_IMAGE, *flags], mark


def proxy_start():
    """"" or an error. Ports 80 and 443 must be free."""
    for folder in ("conf", "acme"):
        os.makedirs(f"{DATA}/proxy/{folder}", 0o700, exist_ok=True)
    if not os.path.exists(f"{DATA}/proxy/conf/routes.yml"):
        write(f"{DATA}/proxy/conf/routes.yml", proxy_config([], False), 0o600)
    rc, out = sh(*proxy_args()[0], timeout=60)
    if rc:
        sh("docker", "rm", "-f", PROXY, timeout=30)
        return out.splitlines()[-1][:160] if out else "docker run"
    return ""


def proxy_ping():
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{PING_PORT}/ping", timeout=3).status == 200
    except OSError:
        return False


def check_certs():
    """host -> expiry time of a trusted certificate, or 0 while it is still the self-signed one."""
    token, now = bool(read(f"{CONF}/cf_token")), time.time()
    for r in routes():
        try:
            with socket.create_connection(("127.0.0.1", 443), 5) as s:
                with ssl.create_default_context().wrap_socket(s, server_hostname=r["h"]) as t:
                    end = int(ssl.cert_time_to_seconds(t.getpeercert()["notAfter"]))
        except (OSError, ValueError):
            end = 0
        proxy["certs"][r["h"]] = end
        if token and r["h"] not in proxy["warned"]:
            if end and end - now < 14 * 86400:
                proxy["warned"].add(r["h"])
                event("bad", f"{r['h']} 的憑證 14 天內到期，自動更新沒有成功", f"The certificate of {r['h']} expires within 14 days; renewal has not worked")
            elif not end and time.monotonic() - proxy["since"] > 900:
                proxy["warned"].add(r["h"])
                event("bad", f"{r['h']} 申請不到憑證，請查看 {PROXY} 的日誌", f"No certificate for {r['h']}; see the log of {PROXY}")
        if end and end - now >= 14 * 86400:
            proxy["warned"].discard(r["h"])


listeners = {}
web_ctx = None


def listen(port, on):
    if on and port not in listeners:
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), Redirect) if port == 80 else Server(web_ctx, port)
        except OSError as e:
            print("port", port, e, file=sys.stderr, flush=True)
            return
        listeners[port] = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
    elif not on and port in listeners:
        server = listeners.pop(port)
        server.shutdown()
        server.server_close()


def front_step():
    """One owner for ports 80 and 443: the proxy while it is wanted and healthy, else this program."""
    want = setting("proxy", "0") == "1"
    rc, out = sh("docker", "inspect", "-f", '{{.State.Running}} {{index .Config.Labels "lisa.args"}}', PROXY)
    exists, now = rc == 0, time.monotonic()
    if stopping:
        return
    if exists and out == f"true {proxy_args()[1]}" and want:
        for port in (80, 443):
            listen(port, False)
        proxy["fails"] = 0 if proxy_ping() else proxy["fails"] + 1
        proxy["up"] = proxy["fails"] == 0
        if proxy["up"]:
            proxy["told"] = False
            proxy_sync()
        elif proxy["fails"] >= 5:
            sh("docker", "rm", "-f", PROXY, timeout=30)
        return
    proxy["up"] = False
    if exists:  # not wanted, stopped, or made with other settings
        sh("docker", "rm", "-f", PROXY, timeout=30)
    if want and now >= proxy["retry"] and docker_meta["on"] and os.path.ismount(DATA):
        proxy["retry"] = now + 20
        error = ""
        if sh("docker", "image", "inspect", PROXY_IMAGE)[0]:  # download first, while the web page still answers
            rc, out = sh("docker", "pull", "-q", PROXY_IMAGE, timeout=600)
            error = out[-160:] if rc else ""
        if not error:
            for port in (80, 443):
                listen(port, False)
            error = proxy_start()
        if not error:
            proxy.update(fails=0, since=time.monotonic())
            return
        if not proxy["told"] and not docker_died():
            proxy["told"] = True
            event("bad", f"反向代理無法啟動：{error}", f"The reverse proxy could not start: {error}")
    for port in (80, 443):
        listen(port, True)


def front_loop():
    checked = 0
    while True:
        listen(CONSOLE_PORT, True)
        front_step()
        if proxy["up"] and time.monotonic() - checked > 60:
            checked = time.monotonic()
            check_certs()
        time.sleep(3)


def set_token(token):
    need(not token or re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token), "權杖格式不符")
    if token:
        write(f"{CONF}/cf_token", token, 0o600)
    elif os.path.exists(f"{CONF}/cf_token"):
        os.unlink(f"{CONF}/cf_token")
    proxy["warned"].clear()  # front_step sees the changed settings and makes the container again


def proxy_snapshot():
    on = {c["n"]: c["on"] for c in containers}
    return {"on": setting("proxy", "0") == "1", "up": proxy["up"], "tok": os.path.exists(f"{CONF}/cf_token"),
            "r": [{**r, "ok": on.get(r["c"], False), "cert": proxy["certs"].get(r["h"])} for r in routes()]}


def stop_docker():
    pid = read(f"{EDGE}/docker.pid")
    if pid.isdigit() and os.path.exists(f"/proc/{pid}"):
        os.kill(int(pid), signal.SIGTERM)
        for _ in range(60):
            if not os.path.exists(f"/proc/{pid}"):
                break
            time.sleep(0.5)
        need(not os.path.exists(f"/proc/{pid}"), "Docker 尚未停止，請稍後再試")


def wipe(folder, keep=()):
    """Delete what is inside one real folder, except the names in keep; links are removed, never followed."""
    if os.path.islink(folder) or not os.path.isdir(folder):
        return
    def gone_already(function, path, info):
        if not isinstance(info[1], FileNotFoundError):
            raise info[1]

    for entry in list(os.scandir(folder)):
        if entry.name in keep:
            continue
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, onerror=gone_already)
        else:
            try:
                os.unlink(entry.path)
            except FileNotFoundError:
                pass


def factory_reset(name, data):
    """name must be the device name; data == "ERASE" also deletes containers, volumes, images and app files."""
    need(name == setting("name", "Lisa Server"), "裝置名稱不符")
    need(data in ("", "ERASE"), "要清除容器資料請輸入 ERASE，否則留空")
    need(not data or os.path.ismount(DATA), "資料分區未掛載")

    def run():
        global stopping
        stopping = True
        try:
            if data:
                stop_docker()
                sh(BB, "umount", f"{DATA}/docker")
                mounted = [l.split()[1] for l in read("/proc/mounts").splitlines()]
                need(not any(m.startswith((f"{DATA}/docker", f"{DATA}/apps")) for m in mounted), "資料仍在使用中")
                open(f"{EDGE}/stopping", "w").close()  # the log copier stops writing
                time.sleep(1)
                for folder in ("docker", "apps", "log", "proxy"):
                    wipe(f"{DATA}/{folder}")
                if os.path.exists(f"{DATA}/metrics.jsonl"):
                    os.unlink(f"{DATA}/metrics.jsonl")
            for old in glob.glob(f"{DATA}/restore-*"):  # plain-text secrets from lisa-backup.sh restore
                if os.path.isdir(old) and not os.path.islink(old):
                    wipe(old)
                    os.rmdir(old)
                else:
                    os.unlink(old)
            with lock:
                for held in (tokens, meta, events, targets, queue):
                    held.clear()
                wipe(CONF, keep=("update_version",))  # or old signed updates could be replayed
        except (OSError, ValueError) as e:
            stopping = False
            if os.path.exists(f"{EDGE}/stopping"):
                os.unlink(f"{EDGE}/stopping")
            event("bad", f"恢復原廠失敗：{e}", f"Factory reset failed: {e}")
            return
        power("reboot")

    threading.Thread(target=run, daemon=True).start()


def act(d, keep_token=""):
    a, n = d.get("a"), str(d.get("n", ""))
    if a in ("start", "stop", "restart", "rm", "logs"):
        need(NAME.fullmatch(n))
        need(n != PROXY or a in ("logs", "restart"), "請到「網站」頁開關反向代理")
        cmd = {"rm": ["rm", "-f"], "logs": ["logs", "--tail", "300"]}.get(a, [a])
        if a == "logs":
            p = subprocess.run(["docker", *cmd, n], capture_output=True, text=True, timeout=20, errors="replace")
            return {"log": re.sub(r"\x1b\[[0-9;]*m", "", p.stdout + p.stderr)[-60000:]}  # without colour codes
        rc, out = sh("docker", *cmd, n, timeout=60)
        need(rc == 0, out[-200:])
    elif a == "deploy":
        deploy(n, *(str(d.get(k, "")) for k in "ip"), str(d.get("m", "512m")), *(str(d.get(k, "")) for k in "ve"))
    elif a == "compose":
        compose_up(n, str(d.get("y", "")))
    elif a in ("gstart", "gstop", "grestart"):
        group_act(a, n)
    elif a == "info":
        need(NAME.fullmatch(n))
        return container_info(n)
    elif a == "storage":
        return storage()
    elif a == "volrm":
        remove_volume(n, str(d.get("data", "")))
    elif a == "prune":
        prune_images()
    elif a == "proxy":
        need(n in ("0", "1"))
        write(f"{CONF}/proxy", n)
        proxy["retry"] = 0
    elif a == "route":
        set_route(n, str(d.get("c", "")), str(d.get("p", "")))
    elif a == "routerm":
        remove_route(n)
    elif a == "cftoken":
        set_token(n.strip())
    elif a == "composepull":
        compose_update(n)
    elif a == "composerm":
        compose_down(n)
    elif a == "composeget":
        return {"y": read(f"{compose_folder(n)}/compose.yaml")}
    elif a == "lowv":
        need(n == "0" or re.fullmatch(r"\d{4}", n) and 3000 <= int(n) <= 3800, "門檻需為 0（停用）或 3000–3800 mV")
        write(f"{CONF}/lowv", n)
    elif a == "docker":
        global stopping
        stopping = True
        try:
            stop_docker()
            start_docker()
        finally:
            stopping = False
    elif a == "sshoff":
        write(f"{CONF}/ssh_off", "1")
        sh(BB, "killall", "dropbear")
    elif a == "sshon":
        write(f"{CONF}/ssh_off", "0")  # the keeper in the launch script starts it within seconds
    elif a == "revoke":
        with lock:
            tokens[:] = [t for t in tokens if t == keep_token]
            need(save_sessions(), "無法寫入 microSD：已登出，但重開機後會恢復，請排除後再試")
        event("ok", "已登出其他瀏覽器", "Other browsers were signed out")
    elif a in ("unpair", "logout"):
        with lock:
            gone = keep_token if a == "logout" else next((t for t in tokens if t[:16] == n), "")
            need(gone in tokens, "找不到這個瀏覽器")
            tokens.remove(gone)
            need(save_sessions(), "無法寫入 microSD：已登出，但重開機後會恢復，請排除後再試")
        event("ok", "已撤銷一個瀏覽器的配對", "A browser was signed out")
    elif a == "factoryreset":
        factory_reset(n, str(d.get("data", "")))
    elif a == "webhook":
        set_webhook(n.strip())
    elif a == "hooktest":
        url = read(f"{CONF}/webhook")
        need(url, "尚未設定通知網址")
        error = post(url, message("測試通知", "Test notification"))
        need(not error, f"傳送失敗：{error}")
    elif a == "rewifi":
        wpa("reassociate")
        threading.Thread(target=renew_dhcp, daemon=True).start()
    elif a == "chwifi":
        change_wifi(n, str(d.get("p", "")))
    elif a == "lang":
        need(n in ("0", "1"))
        write(f"{UI}/lang", n)
    elif a == "bright":
        need(n.isdigit() and 10 <= int(n) <= 100)
        write(f"{UI}/brightness", n)
    elif a == "off":
        need(n in ("0", "1", "5", "30"))
        write(f"{CONF}/off", n)
    elif a == "rename":
        need(0 < len(n.strip()) <= 24 and n.isprintable())
        write(f"{CONF}/name", n.strip())
    elif a in ("reboot", "shutdown", "fastboot"):
        power(a)
    elif a == "watchadd":
        t, addr = d.get("t"), str(d.get("addr", "")).strip()
        need(0 < len(n.strip()) <= 24 and t in ("Ping", "HTTP", "TCP") and len(targets) < 20)
        need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/?=&%-]{0,79}", addr), "位址格式不符")
        need(t != "TCP" or re.fullmatch(r"[^:/]+:\d{1,5}", addr), "TCP 需要 主機:連接埠")
        targets.append({"n": n.strip(), "a": addr, "t": t})
        save("watch", [{k: x[k] for k in "nat"} for x in targets])
    elif a == "watchrm":
        need(n.isdigit() and int(n) < len(targets))
        del targets[int(n)]
        save("watch", [{k: x[k] for k in "nat"} for x in targets])
    elif a in ("ack", "ackall"):
        with lock:
            for i, e in enumerate(events):
                if a == "ackall" or str(i) == n:
                    e["ack"] = 1
            save("events", events)
    else:
        need(False, "unknown action")
    return {}


def snapshot(me=""):
    with lock:
        return {"name": setting("name", "Lisa Server"), "ver": VERSION, "app": "builtin" if APP == "/usr/share/lisa-oci" else "overlay", "upd": bool(UPDATE_KEY), "lang": num(read(f"{UI}/lang") or setting("lang", "0"), 0),
                "bright": num(read(f"{UI}/brightness") or setting("brightness", "60"), 60), "off": num(setting("off", "5"), 5),
                "boots": state.get("boots"), "net": state.get("net", {}), "usb": state.get("usb", False),
                "ssh": state.get("ssh", {}), "sys": state.get("sys", {}), "hist": hist, "docker": docker_meta,
                "c": containers, "w": targets, "e": events, "lowv": num(setting("lowv", "0"), 0),
                "compose": {"ready": os.path.isfile(compose_plugin()),
                            "p": sorted(os.path.basename(p) for p in glob.glob(f"{DATA}/apps/compose/*"))},
                "proxy": proxy_snapshot(), "hook": masked(read(f"{CONF}/webhook")), "hookq": len(queue),
                "sessions": [{"id": t[:16], "me": t == me, **meta.get(t, {})} for t in tokens]}


def screenshot():
    path = f"{UI}/screen.png"
    before = os.path.getmtime(path) if os.path.exists(path) else 0
    pid = sh(BB, "pidof", "lisa-dashboard")[1].split()
    need(pid and pid[0].isdigit(), "panel not running")
    os.kill(int(pid[0]), signal.SIGUSR1)
    for _ in range(30):
        if os.path.exists(path) and os.path.getmtime(path) != before:
            break
        time.sleep(0.1)
    with open(path, "rb") as f:
        return f.read()


def log_bundle():
    """Events plus the logs of the last three boots as one tar.gz."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path in sorted(glob.glob("/var/lib/lisa-data/log/boot-*"))[-3:]:
            tar.add(path, arcname=os.path.basename(path))
        try:
            with open(f"{CONF}/events.json", encoding="utf-8") as f:
                # older versions put the network name into these two events
                kept = [e for e in json.load(f) if not e["e"].startswith(("Switched to Wi-Fi ", "Could not join "))]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            kept = None  # unreadable: leave it out rather than ship it unfiltered
        if kept is not None:
            data = json.dumps(kept, ensure_ascii=False).encode()
            info = tarfile.TarInfo("events.json")
            info.size, info.mtime = len(data), int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


# ---------- signed web update ----------
# A package is a 64 byte Ed25519 signature followed by the signed JSON (made by lisa-make-update.py). There is no
# archive: the two file names are fixed here, so nothing in a package can choose a path or expand in size.
update_lock = threading.Lock()


def version_tuple(text):
    m = re.fullmatch(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", text if isinstance(text, str) else "")
    return tuple(map(int, m.groups())) if m else None


def verify_signature(signature, payload):
    need(UPDATE_KEY.startswith("MCowBQYDK2VwAyEA") and len(UPDATE_KEY) == 60, "尚未設定更新公鑰，網頁更新停用")
    with tempfile.TemporaryDirectory(dir=EDGE, prefix="verify-") as tmp:  # RAM; openssl needs real files
        for name, data in (("key", f"-----BEGIN PUBLIC KEY-----\n{UPDATE_KEY}\n-----END PUBLIC KEY-----\n".encode()),
                           ("sig", signature), ("data", payload)):
            with open(f"{tmp}/{name}", "wb") as f:
                f.write(data)
        p = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", f"{tmp}/key", "-rawin",
                            "-in", f"{tmp}/data", "-sigfile", f"{tmp}/sig"], capture_output=True, timeout=30)
    need(p.returncode == 0, "簽章驗證失敗")


def check_package(package):
    """The signature comes first: not one byte is parsed before it has been verified."""
    need(64 < len(package) <= UPDATE_MAX, "更新檔大小不符")
    payload = package[64:]
    verify_signature(package[:64], payload)
    d = json.loads(payload.decode(), object_pairs_hook=unique)
    need(isinstance(d, dict) and set(d) == {"version", "base", "agent.py", "web.html"}
         and all(isinstance(v, str) and v for v in d.values()), "更新檔格式不符")
    new = version_tuple(d["version"])
    # update_version remembers the newest install, so reverting to the built-in agent does not reopen older ones
    newest = max(version_tuple(VERSION), version_tuple(read(f"{CONF}/update_version")) or (0, 0, 0))
    need(new and new > newest, f"版本需比 {'.'.join(map(str, newest))} 新")
    with open(BUILTIN, "rb") as f:
        need(d["base"] == hashlib.sha256(f.read()).hexdigest(), "這個更新檔不是給目前的系統映像用的")
    need(re.search(f'^VERSION = "{re.escape(d["version"])}"$', d["agent.py"], re.M), "版本與 agent 內容不一致")
    try:
        compile(d["agent.py"], "agent.py", "exec")  # syntax only; nothing runs
    except (SyntaxError, ValueError):
        need(False, "agent 語法錯誤")
    return d


def restart_agent():
    """run_agent in lisa-oci-launch.sh starts the new copy, and rejects it if it keeps failing."""
    open(f"{EDGE}/agent.reload", "w").close()  # deliberate: not a failure
    threading.Timer(1, os._exit, (0,)).start()  # after the HTTP reply has left


def install_update(package):
    need(update_lock.acquire(blocking=False), "另一個更新進行中")
    try:
        d = check_package(package)
        need(read(f"{EDGE}/agent.pid") == str(os.getpid()), "目前的系統映像不支援網頁更新")
        staging = NEW_APP + ".new"
        need(shutil.disk_usage(os.path.dirname(NEW_APP)).free > len(package) + (5 << 20), "/boot 空間不足")
        shutil.rmtree(staging, ignore_errors=True)
        os.mkdir(staging)
        for name in ("agent.py", "web.html", "base"):
            with open(f"{staging}/{name}", "wb") as f:  # bytes: exactly what was signed
                f.write(d[name].encode() + (b"\n" if name == "base" else b""))
                f.flush()
                os.fsync(f.fileno())
        # a power cut between these leaves no overlay, which means the built-in agent
        for old in (NEW_APP, BAD_APP):
            if os.path.exists(old):
                shutil.rmtree(old)
        os.rename(staging, NEW_APP)
        write(f"{CONF}/update_version", d["version"])  # only once it is in place
        os.sync()
        event("ok", f"已安裝更新 {d['version']}，服務重新啟動", f"Update {d['version']} installed; restarting")
        restart_agent()
        return {"version": d["version"]}
    finally:
        update_lock.release()


# ---------- web ----------
def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def save_sessions():
    for gone in set(meta) - set(tokens):
        del meta[gone]
    try:
        save("tokens", tokens)
        save("sessions", meta)
        return True
    except OSError as e:  # microSD full or read-only: keep them in memory
        print("sessions", e, file=sys.stderr, flush=True)
        return False


def browser(agent):
    def first(table):
        return next((name for key, name in table if key in agent), "")

    kind = first((("Edg", "Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("CriOS", "Chrome"), ("Safari", "Safari")))
    system = first((("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux")))
    return " / ".join(filter(None, (kind, system))) or "?"


def authed(token, agent=""):
    """Is this token paired? Also dates old entries and drops those unused for 180 days."""
    with lock:
        now = int(time.time()) if time.time() > 1_700_000_000 else 0  # 0: clock not set, do not judge age
        changed = False
        for t in list(tokens):
            m = meta.get(t)
            if m is None:  # paired before these records existed
                meta[t] = {"c": now, "u": now, "b": ""}
                changed = True
            elif now and not m["u"]:
                m.update(c=m["c"] or now, u=now)
                changed = True
            elif now and now - m["u"] > IDLE:
                tokens.remove(t)
                changed = True
        ok = token in tokens
        if ok:
            m = meta[token]
            if now // 86400 > m["u"] // 86400 or (agent and not m["b"]):  # once a day: spare the microSD
                m.update(u=now or m["u"], b=browser(agent) if agent else m["b"])
                changed = True
        if changed:
            save_sessions()
        return ok


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "lisa", "", 20

    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", kind="application/json", cookie=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                     ("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' blob:")):
            self.send_header(k, v)
        if cookie:
            self.send_header("Set-Cookie", f"lisa={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=31536000")
        self.end_headers()
        self.wfile.write(body)

    def token(self):
        m = re.search(r"(?:^|;\s*)lisa=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        return digest(m[1]) if m else ""

    def authed(self):
        return authed(self.token(), self.headers.get("User-Agent", ""))

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply(200, read(WEB).encode(), "text/html; charset=utf-8")
        if not self.authed():
            return self.reply(401, {"error": "pair"})
        if path == "/api/state":
            return self.reply(200, snapshot(self.token()))
        if path == "/api/metrics":
            return self.reply(200, metric_history())
        if path == "/api/logs":
            try:
                return self.reply(200, log_bundle(), "application/gzip")
            except (OSError, tarfile.TarError) as e:
                return self.reply(503, {"error": str(e)})
        if path == "/api/screen":
            try:
                return self.reply(200, screenshot(), "image/png")
            except (OSError, ValueError) as e:
                return self.reply(503, {"error": str(e)})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        try:
            if self.path == "/api/update":  # signed in first, size second, only then is the body read
                if not self.authed():
                    return self.reply(401, {"error": "pair"})
                size = int(self.headers.get("Content-Length", "0"))
                need(self.headers.get("Content-Type") == "application/octet-stream" and 64 < size <= UPDATE_MAX,
                     "更新檔大小不符")
                return self.reply(200, install_update(self.rfile.read(size)))
            size = int(self.headers.get("Content-Length", "0"))
            need(0 <= size <= (32768 if self.path == "/api/act" else 4096) and self.headers.get("Content-Type", "").startswith("application/json"))
            d = json.loads(self.rfile.read(size) or b"{}")
            need(isinstance(d, dict))
            if self.path == "/api/pair":
                with lock:
                    src = sources.setdefault(self.client_address[0], [0, 0])
                    if time.time() < src[1]:
                        return self.reply(429, {"error": "嘗試次數太多，請 60 秒後再試"})
                    if not pair["code"] or time.time() > pair["until"] or not secrets.compare_digest(str(d.get("code", "")), pair["code"]):
                        src[0] += 1
                        pair["fail"] += 1
                        if src[0] >= 5:
                            src[:] = [0, time.time() + 60]
                        if pair["fail"] >= 20:  # guessing from many addresses: drop the code
                            pair.update(fail=0, code="")
                        return self.reply(403, {"error": "配對碼不正確或已過期"})
                    token = secrets.token_urlsafe(32)
                    tokens.append(digest(token))
                    del tokens[:-20]
                    now = int(time.time()) if time.time() > 1_700_000_000 else 0
                    meta[digest(token)] = {"c": now, "u": now, "b": browser(self.headers.get("User-Agent", ""))}
                    save_sessions()
                    pair.update(code="", fail=0)
                event("ok", f"新的瀏覽器已配對（{self.client_address[0]}）", f"A browser was paired ({self.client_address[0]})")
                return self.reply(200, {}, cookie=token)
            if not self.authed():
                return self.reply(401, {"error": "pair"})
            need(self.path == "/api/act")
            self.reply(200, act(d, self.token()))
        except (ValueError, OSError, RecursionError, subprocess.TimeoutExpired) as e:
            self.reply(400, {"error": str(e)[:200]})


class Redirect(BaseHTTPRequestHandler):
    """Port 80 only sends browsers to HTTPS."""
    server_version, sys_version, timeout = "lisa", "", 10

    def log_message(self, *args):
        pass

    def do_GET(self):
        host = self.headers.get("Host", "")
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,100}(:80)?", host):
            return self.send_error(400)
        self.send_response(301)
        self.send_header("Location", "https://" + host.removesuffix(":80") + "/")
        self.send_header("Content-Length", "0")
        self.end_headers()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    limit = 64  # connections at once; more are closed straight away

    def __init__(self, ctx, port=443):
        self.ctx = ctx
        self.slots = threading.BoundedSemaphore(self.limit)
        super().__init__(("0.0.0.0", port), Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def get_request(self):  # handshake happens in the worker thread, so a slow client cannot stall accept
        sock, addr = super().get_request()
        sock.settimeout(20)
        return self.ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

    def handle_error(self, request, client_address):
        pass


def certificate():
    crt, key = f"{CONF}/web.crt", f"{CONF}/web.key"
    # a certificate signed before the clock was set is already expired: sign a new one
    if os.path.exists(crt) and time.time() > 1_700_000_000 and sh("/usr/bin/openssl", "x509", "-in", crt, "-noout", "-checkend", "0")[0] != 0:
        os.unlink(crt)
    if not (os.path.exists(crt) and os.path.exists(key)):
        for _ in range(180):  # the phone boots in 1970; wait for NTP so the certificate is not born expired
            if time.time() > 1_700_000_000:
                break
            time.sleep(1)
        rc, out = sh("/usr/bin/openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                     "-nodes", "-days", "3650", "-subj", "/CN=lisa", "-addext", "subjectAltName=DNS:lisa,IP:169.254.42.1",
                     "-keyout", key, "-out", crt, timeout=60)
        need(rc == 0, out)
        os.chmod(key, 0o600)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    return ctx


def forever(loop):
    """A background loop must never die silently."""
    while True:
        try:
            loop()
        except Exception as e:
            print(loop.__name__, repr(e), file=sys.stderr, flush=True)
            time.sleep(5)


def report_bad_app():
    """One event per rejected update."""
    if os.path.isdir(BAD_APP) and not os.path.exists(f"{BAD_APP}/reported"):
        event("bad", "推送的更新無法正常執行，已改回內建版", "The pushed update failed; the built-in version is running")
        try:
            write(f"{BAD_APP}/reported", "")
        except OSError as e:
            print("report_bad_app", e, file=sys.stderr, flush=True)


def main():
    os.makedirs(CONF, exist_ok=True)
    tokens[:] = load("tokens", [])
    meta.update(load("sessions", {}))
    events[:] = load("events", [])
    targets[:] = load("watch", [])
    queue[:] = load("notify", [])
    report_bad_app()
    if setting("ssh_off", "0") == "1":
        sh(BB, "killall", "dropbear")
    global web_ctx
    for loop in (status_loop, docker_loop, watch_loop, panel_loop, notify_loop, metrics_loop):
        threading.Thread(target=forever, args=(loop,), daemon=True).start()
    web_ctx = certificate()
    forever(front_loop)


if __name__ == "__main__":
    main()
