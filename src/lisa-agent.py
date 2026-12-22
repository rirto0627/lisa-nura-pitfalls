#!/usr/sbin/python3
"""lisa device agent: real status, actions, pairing login and HTTPS for the web console and the panel.
Stdlib only. Runs as root. Settings live in /boot/lisa-settings (microSD), runtime files in /run/lisa/edge."""
import glob, hashlib, json, os, re, secrets, signal, socket, ssl, struct, subprocess, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
EDGE, UI = "/run/lisa/edge", "/run/lisa/edge/ui"
CONF = "/boot/lisa-settings"
BB = "/run/lisa/bin/busybox"
WEB = "/usr/share/lisa-oci/web.html"
DOCKER_HOST = "unix:///run/lisa/edge/docker.sock"
os.environ.update(DOCKER_HOST=DOCKER_HOST, PATH="/usr/sbin:/usr/bin:/sbin:/bin:" + EDGE + "/docker-bin")

lock = threading.RLock()
state = {}
tokens, events, targets = [], [], []
pair = {"code": "", "until": 0, "fail": 0}
sources = {}  # client address -> [failed attempts, blocked until]
stopping = False
boot_time = time.monotonic()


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


def event(level, zh, en):
    with lock:
        events.insert(0, {"s": level, "z": zh, "e": en, "t": time.strftime("%m-%d %H:%M") if time.time() > 1_700_000_000 else "--", "ack": int(level == "ok")})
        del events[60:]
        try:
            save("events", events)
        except OSError as e:  # microSD full or read-only: keep the event in memory
            print("events", e, file=sys.stderr, flush=True)


def setting(name, default):
    return read(f"{CONF}/{name}", default) or default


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
         "temp": round(max(temps)) if temps else None, "persist": where != "/",
         "uptime": int(float(read("/proc/uptime", "0").split()[0]))}
    for k, val in (("cpu", r["cpu"]), ("mem", r["mem"]), ("disk", r["disk"]), ("temp", r["temp"] or 0)):
        hist[k] = (hist[k] + [val])[-40:]
    return r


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


def docker_loop():
    failed, running = set(), []
    while True:
        pid = read(f"{EDGE}/docker.pid")
        if pid.isdigit() and not stopping and not os.path.exists(f"/proc/{pid}"):
            event("bad", "Docker 已停止，正在重新啟動", "Docker stopped; restarting it")
            start_docker()
            # dockerd marks containers that died with it as stopped by hand, so their restart policy is ignored
            if running:
                sh("docker", "start", *running, timeout=60)
        rc, ver = sh("docker", "version", "--format", "{{.Server.Version}}")
        docker_meta["on"], docker_meta["ver"] = rc == 0, ver if rc == 0 else ""
        out = []
        if rc == 0:
            stats = {}
            for l in sh("docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", timeout=30)[1].splitlines():
                p = l.split("|")
                if len(p) == 3:
                    stats[p[0]] = p[1:]
            for l in sh("docker", "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.State}}|{{.Status}}|{{.Ports}}")[1].splitlines():
                p = l.split("|")
                if len(p) != 5:
                    continue
                n, img, st, status, ports = p
                code = re.match(r"Exited \((\d+)\)", status)
                bad = st != "running" and code is not None and code[1] not in ("0", "137", "143")
                out.append({"n": n, "img": img, "on": st == "running", "err": bad, "cpu": stats.get(n, ["", ""])[0],
                            "mem": stats.get(n, ["", ""])[1].split(" / ")[0], "port": ports.replace("0.0.0.0:", "")})
                if bad and n not in failed:
                    event("bad", f"容器 {n} 已停止（結束代碼 {code[1]}）", f"Container {n} stopped (exit code {code[1]})")
                failed.add(n) if bad else failed.discard(n)
            docker_meta["images"] = " ".join(sh("docker", "system", "df", "--format", "{{.Type}} {{.Size}}", timeout=30)[1].splitlines()[:1])
        containers[:] = out
        if rc == 0:
            running = [c["n"] for c in out if c["on"]]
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
                    event("ok", f"{t['n']} 已恢復", f"{t['n']} has recovered")
            t.update(s=s, ms=ms, h=(t.get("h", []) + [s])[-30:])
        for _ in range(60):
            if any("s" not in t for t in targets):
                break
            time.sleep(1)


def fingerprint():
    out = sh("/usr/bin/openssl", "x509", "-in", f"{CONF}/web.crt", "-noout", "-fingerprint", "-sha256")[1]
    return out.split("=", 1)[1] if "=" in out else ""


def status_loop():
    was_up, fp = None, ""
    hot = full = volatile = False
    while True:
        try:
            net, ssh, sysinfo, boots = network(), ssh_info(), system(), boots_left()
            up = bool(net["ip"])
            if was_up is not None and up != was_up:
                event("ok", "Wi-Fi 已重新連線", "Wi-Fi reconnected") if up else event("bad", "Wi-Fi 已中斷", "Wi-Fi disconnected")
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
            restarted = read(f"{EDGE}/restarts")
            if restarted:
                os.unlink(f"{EDGE}/restarts")
                for name in sorted(set(restarted.split())):
                    event("bad", f"{name} 服務中斷，已自動重啟", f"The {name} service stopped and was restarted")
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
        "screen": int(state.get("screen", True)), "fp": state.get("fp", "")[:23],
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


def power(what):
    event("ok", {"reboot": "使用者要求重新開機", "shutdown": "使用者要求關機", "fastboot": "使用者要求進入 FASTBOOT"}[what],
          f"Power action: {what}")

    def run():
        global stopping
        stopping = True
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
        if sh(BB, "umount", "/var/lib/lisa-data")[0] != 0:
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
                event("ok", f"已切換到 Wi-Fi {ssid}", f"Switched to Wi-Fi {ssid}")
                return
        wpa("remove_network", new)
        wpa("select_network", old)
        renew_dhcp()
        event("bad", f"無法連上 {ssid}，已改回原本的 Wi-Fi", f"Could not join {ssid}; the previous network was restored")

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


def deploy(name, image, port, memory):
    need(NAME.fullmatch(name), "名稱只能用英數、底線、點和連字號")
    need(IMAGE.fullmatch(image), "映像名稱格式不符")
    need(not port or re.fullmatch(r"\d{1,5}:\d{1,5}", port), "連接埠格式為 主機:容器")
    need(memory in ("256m", "512m", "1g"))
    need(all(c["n"] != name for c in containers), "這個名稱已被使用")
    need(os.path.ismount("/var/lib/lisa-data"), "資料分區未掛載，暫停部署")
    args = ["docker", "run", "-d", "--name", name, "--restart", "unless-stopped", "--memory", memory]
    if port:
        args += ["-p", port]

    def run():
        rc, out = sh(*args, image, timeout=900)
        if rc == 0:
            event("ok", f"已部署 {name}", f"Deployed {name}")
        else:
            msg = out.splitlines()[-1][:160] if out else ""
            event("bad", f"部署 {name} 失敗：{msg}", f"Deploying {name} failed: {msg}")

    threading.Thread(target=run, daemon=True).start()


def act(d, keep_token=""):
    a, n = d.get("a"), str(d.get("n", ""))
    if a in ("start", "stop", "restart", "rm", "logs"):
        need(NAME.fullmatch(n))
        cmd = {"rm": ["rm", "-f"], "logs": ["logs", "--tail", "80"]}.get(a, [a])
        if a == "logs":
            p = subprocess.run(["docker", *cmd, n], capture_output=True, text=True, timeout=20, errors="replace")
            return {"log": (p.stdout + p.stderr)[-8000:]}
        rc, out = sh("docker", *cmd, n, timeout=60)
        need(rc == 0, out[-200:])
    elif a == "deploy":
        deploy(n, str(d.get("i", "")), str(d.get("p", "")), str(d.get("m", "512m")))
    elif a == "docker":
        global stopping
        stopping = True
        try:
            pid = read(f"{EDGE}/docker.pid")
            if pid.isdigit() and os.path.exists(f"/proc/{pid}"):
                os.kill(int(pid), signal.SIGTERM)
                for _ in range(60):
                    if not os.path.exists(f"/proc/{pid}"):
                        break
                    time.sleep(0.5)
                need(not os.path.exists(f"/proc/{pid}"), "Docker 尚未停止，請稍後再試")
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
            save("tokens", tokens)
        event("ok", "已登出其他瀏覽器", "Other browsers were signed out")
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


def snapshot():
    with lock:
        return {"name": setting("name", "Lisa Server"), "ver": VERSION, "lang": num(read(f"{UI}/lang") or setting("lang", "0"), 0),
                "bright": num(read(f"{UI}/brightness") or setting("brightness", "60"), 60), "off": num(setting("off", "5"), 5),
                "boots": state.get("boots"), "net": state.get("net", {}), "usb": state.get("usb", False),
                "ssh": state.get("ssh", {}), "sys": state.get("sys", {}), "hist": hist, "docker": docker_meta,
                "c": containers, "w": targets, "e": events}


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


# ---------- web ----------
def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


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
        return self.token() in tokens

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply(200, read(WEB).encode(), "text/html; charset=utf-8")
        if not self.authed():
            return self.reply(401, {"error": "pair"})
        if path == "/api/state":
            return self.reply(200, snapshot())
        if path == "/api/screen":
            try:
                return self.reply(200, screenshot(), "image/png")
            except (OSError, ValueError) as e:
                return self.reply(503, {"error": str(e)})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            need(0 <= size <= 4096 and self.headers.get("Content-Type", "").startswith("application/json"))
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
                    save("tokens", tokens)
                    pair.update(code="", fail=0)
                event("ok", f"新的瀏覽器已配對（{self.client_address[0]}）", f"A browser was paired ({self.client_address[0]})")
                return self.reply(200, {}, cookie=token)
            if not self.authed():
                return self.reply(401, {"error": "pair"})
            need(self.path == "/api/act")
            self.reply(200, act(d, self.token()))
        except (ValueError, OSError, subprocess.TimeoutExpired) as e:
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

    def __init__(self, ctx):
        self.ctx = ctx
        super().__init__(("0.0.0.0", 443), Handler)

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


def main():
    os.makedirs(CONF, exist_ok=True)
    tokens[:] = load("tokens", [])
    events[:] = load("events", [])
    targets[:] = load("watch", [])
    if setting("ssh_off", "0") == "1":
        sh(BB, "killall", "dropbear")
    for loop in (status_loop, docker_loop, watch_loop, panel_loop):
        threading.Thread(target=forever, args=(loop,), daemon=True).start()
    try:
        threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", 80), Redirect).serve_forever, daemon=True).start()
    except OSError as e:
        print("port 80", e, file=sys.stderr, flush=True)
    Server(certificate()).serve_forever()


if __name__ == "__main__":
    main()
