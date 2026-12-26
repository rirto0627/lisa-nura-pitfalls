#!/usr/bin/env python3
"""PC checks for lisa-agent.py (run by lisa-test.sh). LISA_SRC=<dir> tests another copy."""
import hashlib, importlib.util, io, json, os, socket, subprocess, tarfile, tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer

src = os.environ.get("LISA_SRC") or os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("agent", os.path.join(src, "lisa-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

def refused_timeout(sock):
    try:
        sock.recv(1)
    except socket.timeout:
        return True  # still open
    return False


with tempfile.TemporaryDirectory() as tmp:
    agent.CONF = agent.EDGE = tmp
    agent.sh = lambda *a, **k: (1, "")

    # WP0-2: no network name leaves the phone in the log bundle
    old = [{"e": "Switched to Wi-Fi HomeNet", "z": "已切換到 Wi-Fi HomeNet"},
           {"e": "Could not join CafeNet; the previous network was restored", "z": "無法連上 CafeNet"},
           {"e": "Docker stopped; restarting it", "z": "x"}]
    with open(f"{tmp}/events.json", "w", encoding="utf-8") as f:
        json.dump(old, f)
    with tarfile.open(fileobj=io.BytesIO(agent.log_bundle()), mode="r:gz") as tar:
        text = tar.extractfile("events.json").read().decode()
    assert "HomeNet" not in text and "CafeNet" not in text and "Docker stopped" in text, text

    # WP1: the pushed web page, and one event per rejected update
    assert os.path.dirname(agent.WEB) == os.path.abspath(src)
    agent.BAD_APP = f"{tmp}/lisa-app.bad"
    agent.report_bad_app()
    assert not agent.events
    os.mkdir(agent.BAD_APP)
    agent.report_bad_app()
    agent.report_bad_app()
    assert [e["s"] for e in agent.events] == ["bad"], agent.events
    assert agent.snapshot()["app"] == "overlay"

    # WP2: e2fsck result and keeper notes become events, once
    def flags(name, text):
        with open(f"{tmp}/{name}", "w") as f:
            f.write(text)
        agent.events.clear()
        agent.check_flags()
        agent.check_flags()
        return [e["e"] for e in agent.events]

    assert flags("e2fsck.rc", "0\n") == [] and flags("e2fsck.rc", "1\n") == []
    assert flags("e2fsck.rc", "127\n") == []  # no e2fsck at all is not a damaged partition
    assert flags("e2fsck.rc", "4\n") == ["The data partition has unrepaired errors (e2fsck 4)"]
    assert flags("restarts", "agent\nagent\n") == ["The agent service stopped and was restarted"]
    assert flags("restarts", "weston\n") == ["The display service stopped; restart the device to restore it"]

    # WP2: every panel.txt carries a new number
    seqs = []
    for _ in range(2):
        agent.write_panel()
        seqs.append(int(agent.kv(agent.read(f"{tmp}/panel.txt"))["seq"]))
    assert seqs[1] > seqs[0], seqs

    # WP3: docker run arguments
    args, envtext = agent.run_args("web", "nginx:alpine", "8080:80", "512m", "data:/data\r\nlogs:/var/log", "A=1\nTOKEN=s e=cret")
    assert "0.0.0.0:8080:80" in args  # never on IPv6
    line = " ".join(args)
    assert "--pids-limit 512 --security-opt no-new-privileges --cpus 4" in line and "-v data:/data -v logs:/var/log" in line, line
    assert args[-1] == "nginx:alpine" and envtext == "A=1\nTOKEN=s e=cret\n" and "cret" not in line

    def refused(f, *a):
        try:
            f(*a)
        except ValueError:
            return True
        return False

    for vol in ("/etc:/x", "../:/x", "..:/x", "data:/a/../b", "data:/", "data:x", "data:/x:ro", "-v:/x", "--privileged",
                "data:/x\n--privileged", "data:/x\r--privileged"):
        assert refused(agent.run_args, "web", "nginx", "", "256m", vol), vol
    for env in ("-e=1", "--privileged", "A", "1A=2", "A=1\n--privileged", "A=1\rB=2", "A=\x00"):
        assert refused(agent.run_args, "web", "nginx", "", "256m", "", env), repr(env)
    assert refused(agent.run_args, "-web", "nginx", "", "256m") and refused(agent.run_args, "web", "--privileged", "", "256m")

    # WP3: values reach docker only through a file that is removed, and never an event
    seen, agent.events[:] = [], []
    agent.os.path.ismount = lambda p: True

    def docker_run(*a, **k):
        path = a[a.index("--env-file") + 1]
        seen.append((path, agent.read(path), " ".join(a)))
        return 125, "boom"

    agent.sh = docker_run
    agent.deploy("web", "nginx", "", "256m", "", "TOKEN=topsecret")
    for t in agent.threading.enumerate():
        if t is not agent.threading.current_thread():
            t.join(5)
    assert seen[0][1] == "TOKEN=topsecret" and "topsecret" not in seen[0][2] and not os.path.exists(seen[0][0])
    assert "topsecret" not in json.dumps(agent.events) and "topsecret" not in agent.read(f"{tmp}/events.json")
    agent.sh = lambda *a, **k: (1, "")

    # WP4: webhook against a local server that fails once, then accepts
    got, codes = [], [500]

    class Hook(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(codes.pop(0) if codes else 204)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Hook)
    agent.threading.Thread(target=server.serve_forever, daemon=True).start()
    for bad in ("http://example.com/x", "file:///etc/passwd", "https://u:p@example.com/", "https://a b/", "https://x/\n"):
        assert refused(agent.set_webhook, bad), bad
    secret = f"http://127.0.0.1:{server.server_port}/hook/SECRET"  # http only here: the web accepts https
    agent.write(f"{tmp}/webhook", secret)
    agent.UI = tmp
    agent.queue.clear()
    agent.event("ok", "一般", "routine")
    assert not agent.queue
    agent.event("bad", "壞了", "broken")
    agent.event("bad", "壞了", "broken")
    agent.event("ok", "好了", "recovered", recovery=True)
    assert len(agent.queue) == 2 and len(json.loads(agent.read(f"{tmp}/notify.json"))) == 2, agent.queue
    agent.notify_once()
    agent.notify_once()  # still backing off
    assert len(got) == 1 and len(agent.queue) == 2 and agent.retry[1] == 30
    for want in (60, 120, 240, 480, 600, 600):
        agent.retry[0], codes[:] = 0, [500]
        agent.notify_once()
        assert agent.retry[1] == want, agent.retry
    agent.retry[0], codes[:] = 0, [302]  # a redirect is a failure
    agent.notify_once()
    assert len(agent.queue) == 2
    got.clear()
    agent.retry[0] = 0
    agent.notify_once()
    agent.notify_once()
    assert not agent.queue and got[0] == {"content": "Lisa Server: 壞了", "text": "Lisa Server: 壞了"} and len(got) == 2, got
    agent.event("bad", "壞了", "broken")  # down, up, down: the second down is news
    agent.event("bad", "壞了", "broken")
    assert agent.queue == ["Lisa Server: 壞了"], agent.queue
    agent.queue.clear()
    agent.event("bad", "壞了", "broken")
    assert not agent.queue  # a repeat of the last one within 10 minutes
    agent.last_queued[1] -= 601
    agent.event("bad", "壞了", "broken")
    assert len(agent.queue) == 1
    for i in range(150):
        agent.event("bad", f"n{i}", f"n{i}")
    assert len(agent.queue) == 100 and agent.queue[-1].endswith("n149")

    # WP4: the URL is shown by host only and is in neither events nor the log bundle
    assert agent.snapshot()["hook"] == f"http://127.0.0.1:{server.server_port}/…"
    assert "SECRET" not in json.dumps(agent.snapshot())
    with tarfile.open(fileobj=io.BytesIO(agent.log_bundle()), mode="r:gz") as tar:
        assert all(b"SECRET" not in tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
    agent.queue.clear()
    agent.act({"a": "hooktest"})
    assert got[-1]["text"].endswith("測試通知")
    server.shutdown()
    server.server_close()
    assert "SECRET" not in agent.post(secret, "x") and agent.post(secret, "x")
    assert "SECRET" not in agent.post("SECRET-not-a-url", "x")
    agent.set_webhook("")
    agent.event("bad", "又壞了", "broken again")
    assert not agent.queue and agent.snapshot()["hook"] == ""

    # WP5: stale backups are reported once, and containers a lost backup left stopped come back
    agent.events.clear()
    agent.check_backup()
    assert not agent.events  # never configured
    now = int(agent.time.time())
    agent.write(f"{tmp}/backup_since", str(now - 40 * 3600))
    agent.check_backup()
    agent.check_backup()
    assert [e["e"] for e in agent.events] == ["No successful backup for more than 36 hours"], agent.events
    agent.write(f"{tmp}/backup_ok", str(now))
    agent.check_backup()
    assert agent.events[0]["e"] == "Backups are working again"
    started, broken = [], {"def456"}

    def docker(*a, **k):
        if a[1] == "ps":
            return 0, "abc123\ndef456"
        started.append(a[2:])
        return int(a[2] in broken), ""

    agent.sh = docker
    agent.write(f"{tmp}/backup-stopped", "abc123 0dead0 def456 abc123\n")
    agent.check_backup()
    assert not started  # a backup is running
    os.utime(f"{tmp}/backup-stopped", (now - 7300, now - 7300))
    agent.check_backup()
    assert started == [("abc123",), ("def456",)] and agent.read(f"{tmp}/backup-stopped") == "def456"
    agent.check_backup()
    assert len(started) == 2  # a failure waits 2 hours, not 3 seconds
    broken.clear()
    os.utime(f"{tmp}/backup-stopped", (now - 7300, now - 7300))
    agent.check_backup()
    assert started[-1] == ("def456",) and not os.path.exists(f"{tmp}/backup-stopped")
    agent.sh = lambda *a, **k: (1, "")

    # WP9: tokens from the old format stay signed in; idle ones expire; revoke and logout
    old, other, idle = (agent.digest(t) for t in ("old", "other", "idle"))
    agent.tokens[:] = [old, other, idle]
    agent.meta.clear()
    assert agent.authed(old, "Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537")
    assert agent.meta[old]["c"] >= now and agent.meta[old]["b"] == "Chrome / Windows" and len(agent.tokens) == 3
    assert json.loads(agent.read(f"{tmp}/tokens.json")) == [old, other, idle]  # still the old format
    agent.meta[idle]["u"] = now - 181 * 86400
    agent.meta[other]["u"] = now - 179 * 86400
    assert not agent.authed(agent.digest("idle")) and agent.tokens == [old, other] and idle not in agent.meta
    assert not agent.authed("") and not agent.authed(agent.digest("never"))
    listed = agent.snapshot(old)["sessions"]
    assert [s["me"] for s in listed] == [True, False] and all(len(s["id"]) == 16 for s in listed)
    assert refused(agent.act, {"a": "unpair", "n": ""}, old)
    agent.act({"a": "unpair", "n": other[:16]}, old)
    assert not agent.authed(other) and agent.authed(old)
    agent.act({"a": "logout"}, old)
    assert not agent.authed(old) and not agent.meta

    def full(*a):
        raise OSError("read-only")

    real_save, agent.save = agent.save, full
    for action in ({"a": "revoke"}, {"a": "logout"}, {"a": "unpair", "n": other[:16]}):
        agent.tokens[:] = [old, other]
        assert refused(agent.act, action, old), action
    agent.tokens[:] = [old]
    assert agent.authed(old)  # an ordinary request still works
    agent.save = real_save

    # WP9: connections beyond the limit are closed at once
    class Plain:
        def wrap_socket(self, sock, **kw):
            return sock

    agent.Server.limit = 2
    web = agent.Server(Plain(), 0)
    agent.threading.Thread(target=web.serve_forever, daemon=True).start()
    address = ("127.0.0.1", web.server_address[1])
    held = [socket.create_connection(address, 5) for _ in range(2)]
    extra = socket.create_connection(address, 5)
    assert extra.recv(1) == b""
    held[0].settimeout(0.3)
    assert refused_timeout(held[0])
    for s in held + [extra]:
        s.close()
    for _ in range(100):
        again = socket.create_connection(address, 5)
        again.sendall(b"GET /api/state HTTP/1.0\r\n\r\n")
        reply = again.recv(20)
        again.close()
        if reply:
            break
        agent.time.sleep(0.05)
    assert b"401" in reply, reply
    web.shutdown()
    web.server_close()

    # WP9: factory reset needs the device name, and only empties the named folders
    agent.CONF, agent.DATA = f"{tmp}/conf", f"{tmp}/data"
    powered = []
    agent.power = powered.append
    for path in ("conf", "data/docker/volumes", "data/apps", "data/log/boot-00001", "data/restore-1/lisa-settings", "outside"):
        os.makedirs(f"{tmp}/{path}")
    for path in ("conf/name", "conf/web.key", "data/docker/volumes/x", "data/apps/y", "data/log/boot-00001/z",
                 "data/restore-1/lisa-settings/web.key", "outside/keep"):
        agent.write(f"{tmp}/{path}", "Lisa" if path == "conf/name" else "v")
    os.symlink(f"{tmp}/outside", f"{tmp}/data/apps/link")

    def reset(**d):
        agent.act({"a": "factoryreset", **d})
        for t in agent.threading.enumerate():
            if t is not agent.threading.current_thread():
                t.join(5)

    for bad in ({}, {"n": "lisa"}, {"n": "Lisa", "data": "yes"}):
        assert refused(lambda: reset(**bad)), bad
    assert not powered and os.path.exists(f"{tmp}/conf/web.key")
    agent.write(f"{tmp}/conf/update_version", "1.4.0")
    reset(n="Lisa")
    assert agent.read(f"{tmp}/conf/update_version") == "1.4.0"  # survives, so old packages stay refused
    os.unlink(f"{tmp}/conf/update_version")
    assert powered == ["reboot"] and os.listdir(f"{tmp}/conf") == [] and os.path.exists(f"{tmp}/data/apps/y")
    agent.write(f"{tmp}/conf/name", "Lisa")
    reset(n="Lisa", data="ERASE")
    assert os.listdir(f"{tmp}/data/apps") == [] and os.listdir(f"{tmp}/data/docker") == []
    assert os.listdir(f"{tmp}/data/log") == [] and not os.path.exists(f"{tmp}/data/restore-1")
    assert os.path.exists(f"{tmp}/outside/keep")

    # a file that vanishes while being wiped is not an error
    os.makedirs(f"{tmp}/going/dir")
    agent.write(f"{tmp}/going/file", "x")
    real_unlink, real_rmtree = agent.os.unlink, agent.shutil.rmtree

    def vanish_unlink(path, *a, **k):
        real_unlink(path, *a, **k)
        real_unlink(path, *a, **k)

    agent.os.unlink = vanish_unlink
    agent.wipe(f"{tmp}/going")
    agent.os.unlink = real_unlink
    assert os.listdir(f"{tmp}/going") == []

    # WP7: voltage is only believed when present and plausible, and needs 3 low samples in a row
    agent.THERMAL = f"{tmp}/thermal"
    assert agent.battery_mv() is None  # no sensor
    os.makedirs(f"{tmp}/thermal/thermal_zone7")
    agent.write(f"{tmp}/thermal/thermal_zone7/type", "vbat")
    for raw, want in (("4384", 4384), ("2500", 2500), ("5000", 5000), ("2499", None), ("5001", None), ("0", None),
                      ("-3000", None), ("", None), ("junk", None)):
        agent.write(f"{tmp}/thermal/thermal_zone7/temp", raw)
        assert agent.battery_mv() == want, raw
    agent.CONF = f"{tmp}/conf"
    os.makedirs(agent.CONF, exist_ok=True)

    def samples(*mv):
        agent.low_samples.clear()
        return [agent.check_voltage(v) for v in mv]

    assert not any(samples(3000, 3000, 3000, 3000))  # disabled by default
    assert refused(agent.act, {"a": "lowv", "n": "4500"}) and refused(agent.act, {"a": "lowv", "n": "-1"})
    agent.act({"a": "lowv", "n": "3500"})
    assert samples(3400, 3400, 3400) == [False, False, True]
    for noisy in ((3400, 3400, 3600, 3400, 3400), (3400, 3400, None, 3400, 3400), (None,) * 5, (3500,) * 5, (3300, 3400, 3450)):
        assert not any(samples(*noisy)), noisy
    off, sent = [], []
    agent.power = lambda what, auto=False: off.append((what, auto, list(sent)))
    real_post, agent.post = agent.post, lambda url, text: sent.append(text) or ""
    agent.write(f"{agent.CONF}/webhook", "https://example.invalid/x")
    agent.queue.clear()
    agent.last_queued[:] = "", 0
    agent.low_voltage_shutdown(3400)
    assert off[0][:2] == ("shutdown", True) and "3400" in off[0][2][0], off  # told before powering off
    agent.post = real_post
    agent.set_webhook("")

    # WP7: metrics are trimmed to a week and damaged lines are skipped
    agent.DATA = f"{tmp}/metrics"
    os.makedirs(agent.DATA)
    agent.state["sys"] = {"cpu": 5, "mem": 1.5, "disk": 3.0, "temp": None, "mv": 4100}
    agent.write(f"{agent.DATA}/metrics.jsonl",
                'junk\n{"t": 1, "cpu\n[1]\n{"t": "x"}\n' + "".join(f'{{"t": {i}, "cpu": 1}}\n' for i in range(2020)))
    agent.record_metrics()
    rows = agent.metric_rows()
    assert len(rows) == 2016 == len(agent.read(f"{agent.DATA}/metrics.jsonl").split("\n")), len(rows)
    assert rows[0]["t"] == 5 and rows[-1]["mv"] == 4100
    week = agent.metric_history()
    assert len(week["cpu"]) == 168 and week["temp"][0] is None and week["mv"][-1] == 4100

    # WP8: the YAML subset, and everything else refused
    sample = """---
# three containers
version: "3.8"
services:
  web:
    image: nginx:alpine   # comment
    ports:
    - "8080:80"
    depends_on: ["db"]
    environment:
      - GREETING=it's # here
    healthcheck:
      test: ["CMD", "true"]
  db:
    image: postgres:16
    volumes:
      - data:/var/lib/postgresql/data
    environment:
      POSTGRES_PASSWORD: 'a # b'
      EMPTY:
  cache:
    image: redis:7
    cpus: 1.5
    pids_limit: 100
volumes:
  data:
"""
    doc = agent.yaml_load(sample)
    agent.compose_keys(doc)
    web, db = doc["services"]["web"], doc["services"]["db"]
    assert web["ports"] == ["8080:80"] and web["depends_on"] == ["db"]
    assert web["environment"] == ["GREETING=it's"] and web["healthcheck"]["test"] == ["CMD", "true"]
    assert db["environment"] == {"POSTGRES_PASSWORD": "a # b", "EMPTY": None} and db["volumes"] == ["data:/var/lib/postgresql/data"]
    assert doc["services"]["cache"]["cpus"] == "1.5" and doc["volumes"] == {"data": None}
    assert agent.yaml_load("a:\n  - b: 1\n    c: true\n  - - d\n") == {"a": [{"b": 1, "c": True}, ["d"]]}
    for bad in ("", "a: &x 1", "a: *x", "a: !!python/x y", "a: |\n  text", "a: 1\na: 2", '{"a":1,"a":2}', "a:\n\tb: 1",
                "a: 1\n  b: 2", "<<: {}", "a: 1\n---\nb: 2", "a: {b: c}", "a: [b]", "? a\n: b", "a: b: c", "a: 'x",
                "a:\n  - x\n b: 1", "- a\nb: 1", "a: " + "[" * 100000, "&a a: 1", "a:\u2028b: 1"):
        try:
            agent.yaml_load(bad)
        except (ValueError, RecursionError):
            continue
        assert False, bad[:60]
    for extra in ("env_file: /etc/passwd", "extends: {}", "privileged: true", "network_mode: host", "pid: host",
                  "devices: []", "cap_add: []", "build: .", "secrets: []", "security_opt: []", "volumes_from: []",
                  "label_file: /etc/x", '"env\\u005ffile": x', "'privileged': false"):
        assert refused(agent.compose_keys, agent.yaml_load(f"services:\n  a:\n    image: x\n    {extra}\n")), extra
    for top in ("include: [\"/etc/x\"]", "secrets:\n  s:\n    file: /etc/shadow", "configs: {}", "x-a: 1",
                "volumes:\n  d:\n    driver_opts:\n      device: /", "volumes:\n  d:\n    external: true",
                "volumes:\n  d:\n    name: other", "networks:\n  n:\n    external: true",
                "networks:\n  n:\n    name: host"):
        assert refused(agent.compose_keys, agent.yaml_load(f"services:\n  a:\n    image: x\n{top}\n")), top

    # WP8: the normalised config is checked, key by key
    def normal(service=None, **top):
        cfg = {"name": "p", "networks": {"default": {"name": "p_default", "ipam": {}}},
               "volumes": {"data": {"name": "p_data"}},
               "services": {"a": {"image": "nginx", "command": None, "entrypoint": None, "networks": {"default": None},
                                  "volumes": [{"type": "volume", "source": "data", "target": "/data", "volume": {}}],
                                  "ports": [{"mode": "ingress", "target": 80, "published": "8080", "protocol": "tcp"}]}}}
        cfg["services"]["a"].update(service or {})
        cfg.update(top)
        return cfg

    out = agent.compose_check(normal(), "p")["services"]["a"]
    assert out["security_opt"] == ["no-new-privileges:true"] and out["pids_limit"] == 512 and out["cpus"] == 4
    assert out["mem_limit"] == str(512 << 20) and out["restart"] == "unless-stopped"
    agent.compose_check(normal({"mem_limit": "1073741824", "cpus": 0.5, "restart": "on-failure:3", "user": "1000",
                                "depends_on": {"a": {"condition": "service_started", "required": True}}}), "p")

    def mount(**m):
        return {"volumes": [{"type": "volume", "source": "data", "target": "/data", **m}]}

    for bad in ({"privileged": True}, {"network_mode": "host"}, {"pid": "host"}, {"ipc": "host"}, {"cap_add": ["ALL"]},
                {"devices": ["/dev/sda"]}, {"userns_mode": "host"}, {"cgroup_parent": "x"}, {"security_opt": []},
                {"sysctls": {}}, {"env_file": []}, {"build": {}}, {"deploy": {}}, {"image": ""}, {"image": "-x"},
                mount(type="bind", source="/etc"), mount(type="tmpfs"), mount(source="/"), mount(source=None),
                mount(source="other"), mount(target="/"), mount(target="x"), mount(bind={}), mount(volume={"subpath": "x"}),
                {"ports": [{"mode": "host", "target": 1}]}, {"networks": {"host": None}},
                {"networks": {"default": {"ipv4_address": "1.2.3.4"}}}, {"depends_on": {"zz": {}}},
                {"healthcheck": {"x": 1}}, {"environment": ["A=1"]}, {"labels": {"com.docker.compose.project": "q"}},
                {"restart": "sometimes"}, {"mem_limit": "0"}, {"mem_limit": str(1 << 40)}, {"mem_limit": None},
                {"cpus": 0}, {"cpus": 64}, {"cpus": "nan"}, {"pids_limit": -1}, {"pids_limit": True}, {"command": 1}):
        assert refused(agent.compose_check, normal(bad), "p"), bad
    for top in ({"secrets": {}}, {"configs": {}}, {"volumes": {"data": {"name": "tailscale"}}},
                {"volumes": {"data": {"name": "p_data", "external": True}}},
                {"volumes": {"data": {"name": "p_data", "driver_opts": {"o": "bind"}}}},
                {"networks": {"default": {"name": "host", "ipam": {}}}},
                {"networks": {"default": {"name": "p_default", "driver": "host"}}}, {"services": {}}):
        assert refused(agent.compose_check, normal(**top), "p"), top

    # WP8: absent or altered plugin is reported; the checked JSON is what runs; volumes are kept
    agent.DATA = agent.EDGE = f"{tmp}/cdata"
    os.makedirs(agent.DATA)
    yaml = "services:\n  a:\n    image: nginx\n"

    def message_of(*a):
        try:
            agent.compose_up(*a)
        except ValueError as e:
            return str(e)

    assert "v5.8.1" in message_of("p", yaml) and not agent.compose_lock.locked()
    assert agent.snapshot()["compose"] == {"ready": False, "p": []}
    os.makedirs(os.path.dirname(agent.compose_plugin()))
    agent.write(agent.compose_plugin(), "not it")
    assert "SHA-256" in message_of("p", yaml)
    agent.compose_verified = lambda: None
    for name in ("", "P", "a_b", "..", "a/b", "-a"):
        assert refused(agent.compose_up, name, yaml), name
    ran, answer = [], [normal({"privileged": True})]

    def fake(folder, project, file, *args, timeout=60):
        ran.append((args, agent.read(file)))
        return 0, json.dumps(answer[0]) if args[0] == "config" else "", ""

    def wait():
        for t in agent.threading.enumerate():
            if t is not agent.threading.current_thread():
                t.join(5)

    agent.compose_run = fake
    assert refused(agent.compose_up, "p", yaml) and len(ran) == 1 and not agent.compose_lock.locked()
    assert not os.path.exists(f"{agent.DATA}/apps")
    assert refused(agent.compose_up, "p", yaml + "    env_file: /x\n") and len(ran) == 1  # compose never saw it
    answer[0] = normal()
    agent.act({"a": "compose", "n": "p", "y": yaml})
    wait()
    assert ran[-1][0] == ("up", "-d", "--remove-orphans") and "no-new-privileges" in ran[-1][1]
    assert json.loads(ran[-2][1]) == {"services": {"a": {"image": "nginx"}}}
    assert agent.act({"a": "composeget", "n": "p"})["y"] == yaml.strip() and agent.snapshot()["compose"]["p"] == ["p"]
    agent.act({"a": "composerm", "n": "p"})
    wait()
    assert ran[-1][0] == ("down", "--remove-orphans") and agent.snapshot()["compose"]["p"] == []
    assert not agent.compose_lock.locked()

    # phase 2: groups, reserved ports
    assert agent.group_of("proj", "proj_default") == "proj" and agent.group_of("", "blog") == "blog"
    assert agent.group_of("", "bridge") == agent.group_of("", "host") == agent.group_of("", "a,b") == ""
    for port in ("443:80", "80:80", "8443:1", "22:22"):
        assert refused(agent.run_args, "web", "nginx", port, "256m"), port
    for published in ("443", "8000-9000", "x"):
        assert refused(agent.compose_check, normal({"ports": [{"target": 1, "published": published}]}), "p"), published
    out = agent.compose_check(normal({"ports": [{"target": 1, "published": "9000-9001"}, {"target": 2}]}), "p")
    assert [p["host_ip"] for p in out["services"]["a"]["ports"]] == ["0.0.0.0", "0.0.0.0"]

    # Docker dying in the middle of a poll must not make us forget what was running
    dead, started = [False], []

    def dying(*a, **k):
        if a[1] == "start":
            started.append(a[2])
            return 0, ""
        if a[1] == "ps":
            return (1, "Cannot connect") if dead[0] else (0, "app|i|running|Up|||\ndb|i|running|Up|||\nold|i|exited|Exited (0)|||")
        return 0, "28"

    agent.sh, kept = dying, agent.start_docker
    agent.start_docker = lambda: dead.__setitem__(0, False)
    agent.stopping = False
    agent.write(f"{agent.EDGE}/docker.pid", str(os.getpid()))
    agent.docker_poll(set())
    dead[0] = True
    agent.docker_poll(set())
    assert [c["n"] for c in agent.containers] == ["app", "db", "old"]
    agent.write(f"{agent.EDGE}/docker.pid", "999999999")
    agent.docker_poll(set())
    assert started == ["db", "app"], started
    os.unlink(f"{agent.EDGE}/docker.pid")
    agent.start_docker = kept
    agent.containers.clear()

    # phase 2: an update that does not settle puts the old images back
    real = agent.sh, agent.project_containers, agent.settled
    made = {"Id": "c1", "Image": "sha256:old", "RestartCount": 0, "Config": {"Image": "nginx"},
            "State": {"Status": "running", "Running": True, "Restarting": False, "ExitCode": 0}}
    agent.project_containers = lambda name: [made]
    assert agent.settled("p", {}, limit=0.1, calm=0, pause=0)
    for state in ({"Restarting": True}, {"Status": "exited", "ExitCode": 1}, {"Health": {"Status": "unhealthy"}},
                  {"Health": {"Status": "starting"}}):
        agent.project_containers = lambda name: [{**made, "State": {**made["State"], **state}}]
        assert not agent.settled("p", {}, limit=0.01, calm=0, pause=0.02), state
    agent.project_containers = lambda name: [{**made, "RestartCount": 3}]
    assert not agent.settled("p", {}, pause=0) and agent.settled("p", {"c1": 3}, calm=0, pause=0)
    agent.project_containers = lambda name: [made]
    tagged, now_id, results = [], ["sha256:new"], []
    agent.sh = lambda *a, **k: (tagged.append(a[2:]) or (0, "")) if a[1] == "tag" else (0, now_id[0])
    agent.settled = lambda *a, **k: results.pop(0)
    agent.act({"a": "compose", "n": "p", "y": yaml})
    wait()
    for outcome, text in (([True], "已更新映像 p"), ([False, True], "已換回原本的映像"), ([False, False], "也失敗")):
        results[:] = outcome
        tagged.clear()
        agent.act({"a": "composepull", "n": "p"})
        wait()
        assert text in agent.events[0]["z"] and tagged == ([("sha256:old", "nginx")] if len(outcome) == 2 else []), agent.events[0]
    now_id[0] = "sha256:old"
    count = len(ran)
    agent.act({"a": "composepull", "n": "p"})
    wait()
    assert "已是最新" in agent.events[0]["z"] and [r[0][0] for r in ran[count:]] == ["pull"]
    assert not agent.compose_lock.locked()

    # phase 2: groups stop in reverse; a volume needs its name typed; values of the environment stay inside
    order = []
    agent.sh = lambda *a, **k: order.append(a[1:]) or (0, "")
    agent.containers[:] = [{"n": "app", "g": "t", "on": True}, {"n": "db", "g": "t", "on": True}, {"n": "x", "g": "", "on": True}]
    agent.act({"a": "grestart", "n": "t"})
    wait()
    assert order == [("stop", "app"), ("stop", "db"), ("start", "db"), ("start", "app")], order
    assert refused(agent.act, {"a": "gstop", "n": ""}) and refused(agent.act, {"a": "gstop", "n": "zz"})
    order.clear()
    for typed in ("", "dat", "other"):
        assert refused(agent.act, {"a": "volrm", "n": "data", "data": typed})
    assert refused(agent.act, {"a": "volrm", "n": "-f", "data": "-f"}) and not order
    agent.act({"a": "volrm", "n": "data", "data": "data"})
    agent.act({"a": "volrm", "n": "ab" * 32, "data": "ab" * 6})
    assert order == [("volume", "rm", "data"), ("volume", "rm", "ab" * 32)]
    assert refused(agent.act, {"a": "rm", "n": agent.PROXY}) and refused(agent.act, {"a": "stop", "n": agent.PROXY})

    def box(nets, running=True, **labels):
        return {"Id": "i", "Image": "sha256:" + "0" * 64, "RestartCount": 0, "Mounts": [],
                "State": {"Running": running, "Status": "running", "StartedAt": "2026-01-01T00:00:00Z", "ExitCode": 0},
                "HostConfig": {"RestartPolicy": {"Name": "no"}, "Memory": 0},
                "Config": {"Labels": labels, "Env": ["KEY=s3cret", "PATH=/x"]},
                "NetworkSettings": {"Networks": {n: {"IPAddress": "172.17.0.9"} for n in nets}}}

    boxes = {"app": box(["t"]), "solo": box(["bridge"]), "off": box(["t"], False), "h": box(["host"]),
             "going": box(["g_default"], **{"com.docker.compose.project": "g"}), agent.PROXY: box(["bridge", "old"])}
    agent.inspect = lambda *names: {n: boxes[n] for n in names if n in boxes}
    info = agent.act({"a": "info", "n": "app"})
    assert info["env"] == ["KEY", "PATH"] and "s3cret" not in json.dumps(info)

    # phase 2: routes. Names and ports are strict; the console stays the default
    for host, name, port in (("a", "app", "80"), ("a.b`)||Host(`x.y", "app", "80"), ("a.example.com", "app", "0"),
                             ("a.example.com", "app", "65536"), ("a.example.com", "no", "80"), ("*.example.com", "app", "80"),
                             ("a.example.com", agent.PROXY, "80"), ("a.example.com", "h", "80"), ("1.2.3.4", "app", "80")):
        assert refused(agent.act, {"a": "route", "n": host, "c": name, "p": port}), (host, name, port)
    for host, name in (("A.example.com", "app"), ("b.example.com", "solo"), ("c.example.com", "off"), ("d.example.com", "going")):
        agent.act({"a": "route", "n": host, "c": name, "p": "80"})
    agent.act({"a": "route", "n": "b.example.com", "c": "solo", "p": "81"})  # replaces
    os.makedirs(f"{agent.DATA}/proxy/conf")
    order.clear()
    agent.leaving.add("g")
    agent.proxy_sync()
    cfg = json.loads(agent.read(f"{agent.DATA}/proxy/conf/routes.yml"))
    urls = [s["loadBalancer"]["servers"] for s in cfg["http"]["services"].values()]
    assert urls == [[{"url": "http://app:80"}], [{"url": "http://172.17.0.9:81"}], [], []], urls
    assert order == [("network", "connect", "t", agent.PROXY), ("network", "disconnect", "old", agent.PROXY)], order
    assert cfg["tcp"]["routers"]["console"]["tls"] == {"passthrough": True} and cfg["http"]["routers"]["r0"]["tls"] == {}
    assert "http" not in json.loads(agent.proxy_config([], True))
    wild = json.loads(agent.proxy_config([("a.example.com", "")], True))["http"]["routers"]["r0"]["tls"]
    assert wild == {"certResolver": "cf", "domains": [{"main": "example.com", "sans": ["*.example.com"]}]}
    agent.act({"a": "routerm", "n": "c.example.com"})
    assert refused(agent.act, {"a": "routerm", "n": "c.example.com"}) and len(agent.snapshot()["proxy"]["r"]) == 3

    # phase 2: the token is never shown, and changing it changes the container
    before, secret = agent.proxy_args()[1], "tok_" + "x" * 30
    assert refused(agent.act, {"a": "cftoken", "n": "bad token!" + "x" * 30})
    agent.act({"a": "cftoken", "n": secret})
    assert agent.proxy_args()[1] != before and secret not in json.dumps([agent.proxy_args(), agent.snapshot(), agent.events])
    assert os.stat(f"{agent.CONF}/cf_token").st_mode & 0o777 == 0o600 and "docker.sock" not in str(agent.proxy_args())
    agent.act({"a": "cftoken", "n": ""})
    assert agent.proxy_args()[1] == before

    # phase 2: ports 80 and 443 have one owner at any time, and come back when the proxy or Docker is gone
    held, live, broken = set(), [], [False]
    agent.listen = lambda port, on: held.add(port) if on else held.discard(port)
    agent.proxy_ping = lambda: bool(live) and not broken[0]
    agent.proxy_sync = lambda: None
    agent.os.path.ismount, was_mount = (lambda p: True), agent.os.path.ismount

    def fake_docker(*a, **k):
        if a[1] == "inspect":
            return (0, live[0]) if live else (1, "")
        if a[1] == "rm":
            live.clear()
        return 0, ""

    def start():
        assert not held, "the proxy started while the ports were taken"
        live.append(f"true {agent.proxy_args()[1]}")
        return ""

    agent.sh, agent.proxy_start = fake_docker, start
    agent.stopping = False
    agent.docker_meta["on"] = True
    agent.front_step()
    assert held == {80, 443} and not live
    agent.act({"a": "proxy", "n": "1"})
    agent.front_step()
    agent.front_step()
    assert not held and live and agent.snapshot()["proxy"]["up"]
    broken[0] = True
    for _ in range(5):
        agent.front_step()
    assert not live  # five failed checks: removed
    agent.docker_meta["on"] = False
    agent.front_step()
    assert held == {80, 443} and not agent.snapshot()["proxy"]["up"]
    agent.docker_meta["on"], broken[0], agent.proxy["retry"] = True, False, 0
    agent.proxy_start = lambda: "port is already allocated"
    agent.front_step()
    agent.front_step()
    assert held == {80, 443} and "無法啟動" in agent.events[0]["z"]
    agent.proxy_start = start
    agent.proxy["retry"] = 0
    agent.front_step()
    agent.front_step()
    agent.act({"a": "proxy", "n": "0"})
    agent.front_step()
    assert held == {80, 443} and not live
    agent.docker_meta["on"] = False
    agent.os.path.ismount = was_mount
    agent.containers.clear()
    agent.sh = lambda *a, **k: (1, "")

    # WP10: signed web updates, with a key made for this run only
    keys = f"{tmp}/upd"
    os.makedirs(f"{keys}/src")
    os.makedirs(f"{keys}/boot")
    for name in ("key", "other"):
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", f"{keys}/{name}"], check=True, capture_output=True)
    public = subprocess.run(["openssl", "pkey", "-in", f"{keys}/key", "-pubout"], check=True, capture_output=True,
                            text=True).stdout.split()[-4]
    spec = importlib.util.spec_from_file_location("maker", os.path.join(src, "lisa-make-update.py"))
    maker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(maker)
    agent.CONF = agent.EDGE = keys
    agent.NEW_APP, agent.BAD_APP, agent.BUILTIN = f"{keys}/boot/lisa-app", f"{keys}/boot/lisa-app.bad", f"{keys}/builtin.py"
    agent.write(agent.BUILTIN, "built in\n")
    agent.write(f"{keys}/agent.pid", str(os.getpid()))
    agent.events.clear()
    restarts = []
    agent.restart_agent = lambda: restarts.append(1)
    good = {"version": "1.1.0", "base": hashlib.sha256(b"built in\n").hexdigest(),
            "agent.py": f'VERSION = "1.1.0"\nraise SystemExit("never run here")\n', "web.html": "<p>new</p>\n"}

    def package(change=None, key="key", raw=None):
        payload = raw if raw is not None else json.dumps({**good, **(change or {})}).encode()
        with open(f"{keys}/data", "wb") as f:
            f.write(payload)
        subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", f"{keys}/{key}", "-rawin", "-in", f"{keys}/data",
                        "-out", f"{keys}/sig"], check=True, capture_output=True)
        with open(f"{keys}/sig", "rb") as f:
            return f.read() + payload

    def rejected(blob):
        assert refused(agent.install_update, blob), blob[64:200]
        assert os.listdir(f"{keys}/boot") == [] and not restarts and not os.path.exists(f"{keys}/update_version")
        assert not agent.update_lock.locked()

    assert agent.UPDATE_KEY == "" or agent.UPDATE_KEY.startswith("MCowBQYDK2VwAyEA")
    agent.UPDATE_KEY = ""
    rejected(package())  # no public key: fail closed, even for a well signed package
    agent.UPDATE_KEY = public
    signed = package()
    rejected(signed[:-1] + bytes([signed[-1] ^ 1]))        # tampered
    rejected(bytes(64) + signed[64:])                      # unsigned
    rejected(signed[64:])
    rejected(package(key="other"))                         # someone else's key
    rejected(b"")
    rejected(signed[:64])
    rejected(signed + bytes(agent.UPDATE_MAX))             # oversized
    for version in ("1.0.0", "0.9.9", "1.1", "1.1.0-x", "../2"):
        rejected(package({"version": version, "agent.py": f'VERSION = "{version}"\n'}))
    for extra in ({"../agent.py": "x"}, {"/etc/passwd": "x"}, {"base2": "x"}):  # no names but the fixed ones
        rejected(package(extra))
    rejected(package({"base": "0" * 64}))
    rejected(package({"agent.py": 'VERSION = "1.1.0"\ndef (:\n'}))
    rejected(package({"agent.py": 'VERSION = "1.2.0"\n'}))
    rejected(package({"web.html": ""}))
    rejected(package({"web.html": 1}))
    for raw in (b"[]", b"not json", b"\xff\xfe", b'{"version":"9.0.0","version":"1.1.0"}', b"\x1f\x8b" + bytes(100)):
        rejected(package(raw=raw))
    agent.write(f"{keys}/agent.pid", "1")                  # an image without run_agent
    rejected(signed)
    agent.write(f"{keys}/agent.pid", str(os.getpid()))

    real_rename = agent.os.rename

    def no_rename(*a):
        raise OSError("rename failed")

    agent.os.rename = no_rename  # a failed swap must not use up the version
    try:
        agent.install_update(signed)
        assert False
    except OSError:
        assert not restarts and not os.path.exists(f"{keys}/update_version") and not agent.update_lock.locked()
    agent.os.rename = real_rename
    os.makedirs(agent.BAD_APP)
    assert agent.install_update(signed) == {"version": "1.1.0"} and restarts == [1]
    assert sorted(os.listdir(f"{keys}/boot")) == ["lisa-app"]
    assert sorted(os.listdir(agent.NEW_APP)) == ["agent.py", "base", "web.html"]
    assert agent.read(f"{agent.NEW_APP}/base") == good["base"] and agent.read(f"{agent.NEW_APP}/web.html") == "<p>new</p>"
    agent.shutil.rmtree(agent.NEW_APP)                     # rolled back or reverted: the same package is now old
    restarts.clear()
    assert refused(agent.install_update, signed) and os.listdir(f"{keys}/boot") == [] and not restarts

    # WP10: the PC tool makes what the agent accepts, and refuses a key the agent would not trust
    agent.write(f"{keys}/src/lisa-web.html", "<p>tool</p>")
    agent.write(f"{keys}/src/lisa-agent.py", f'VERSION = "1.2.0"\nUPDATE_KEY = "{public}"')
    assert maker.build(f"{keys}/key", agent.BUILTIN, f"{keys}/out", f"{keys}/src") == "1.2.0"
    with open(f"{keys}/out", "rb") as f:
        assert agent.check_package(f.read())["web.html"] == "<p>tool</p>"
    try:
        maker.build(f"{keys}/other", agent.BUILTIN, f"{keys}/out2", f"{keys}/src")
        assert False
    except SystemExit:
        assert not os.path.exists(f"{keys}/out2")

    # WP10: over HTTP, nobody unpaired or oversized gets as far as the check
    calls = []
    agent.install_update = lambda body: calls.append(len(body)) or {}
    agent.tokens[:] = [agent.digest("paired")]
    agent.meta.clear()
    web = agent.Server(Plain(), 0)
    agent.threading.Thread(target=web.serve_forever, daemon=True).start()

    def upload(cookie, size, kind="application/octet-stream", body=b""):
        with socket.create_connection(("127.0.0.1", web.server_address[1]), 5) as s:
            s.sendall(f"POST /api/update HTTP/1.0\r\nCookie: lisa={cookie}\r\nContent-Type: {kind}\r\n"
                      f"Content-Length: {size}\r\n\r\n".encode() + body)
            return s.recv(20).split()[1]

    assert upload("stranger", 100) == b"401"
    for size in (-1, 0, 64, agent.UPDATE_MAX + 1, "x"):
        assert upload("paired", size) == b"400", size
    assert upload("paired", 100, "text/plain") == b"400" and not calls
    assert upload("paired", 100, body=bytes(100)) == b"200" and calls == [100]
    web.shutdown()
    web.server_close()

print("ok   agent checks")
