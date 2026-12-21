#!/usr/bin/env python3
"""Server exit through a VPN subscription: keep the xray exit on a live node of the subscription.

The provider gives a subscription link: a list of servers (vless:// lines, plain or base64). Servers come and go, so
a fixed one breaks sooner or later. Every run (timer, 30 minutes):

1. read the subscription (the link comes on stdin, it is a secret: never printed, never written to disk);
2. keep VLESS Reality servers whose name has the configured marks and one of the configured countries;
3. the current server first: still in the list and passing a live probe — nothing changes;
4. otherwise probe the servers one by one with a temporary xray on a test port (request to the check address through
   it) and write the first one that passes into the live config, restart the exit.

The live config also has a fallback (the server's previous exit, for example an HTTP proxy through a tunnel): xray's
observatory probes the VPN server every half minute and the balancer sends traffic to the fallback while it is dead,
so a dying server costs seconds, not the half hour until the next run.

Prints only the country/name of a server, its host and the outcome. Exit code 1 when no server works (the live config
then stays as it was: its fallback keeps the server online).

    refresh.py [--settings /etc/vallis-vpn-egress/settings.json] [--dry-run] < subscription-link
"""
import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

SETTINGS = "/etc/vallis-vpn-egress/settings.json"
DEFAULTS = {
    "xray": "/opt/vallis-vpn-egress/xray",
    "assets": "/opt/vallis-vpn-egress",
    "live_config": "/etc/vallis-vpn-egress/xray.json",
    "state": "/var/lib/vallis-vpn-egress/current",
    "unit": "vallis-vpn-egress.service",
    "listen": "127.0.0.1",
    "port": 3128,
    "inbound": "http",            # http (CONNECT and plain) or socks
    "auth_file": "",              # file with one line user:password for the inbound and the fallback (root, 600)
    "fallback": "",               # http://127.0.0.1:3129 — the previous exit; empty: no fallback
    "test_port": 10899,
    "check_url": "https://api.openai.com/v1/models",   # any HTTP answer through the server counts as a pass
    "probe_url": "https://www.gstatic.com/generate_204",
    "probe_interval": "30s",
    "name_marks": [],             # every mark must be in the server name, e.g. ["PREMIUM"]
    "countries": [],              # one of them must be in the server name; empty: any
    "exclude": [],                # none of them may be in the name
    "fetch_proxy": "",            # read the subscription through this proxy when the direct way fails
    "config_group": "vallis-vpn-egress",   # the exit runs as this account: the live config is root:<group> 640
}


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def load_settings(path):
    s = dict(DEFAULTS)
    if path and os.path.exists(path):
        with open(path) as f:
            s.update(json.load(f))
    return s


def read_auth(path):
    if not path:
        return None
    with open(path) as f:
        line = f.read().strip()
    user, _, password = line.partition(":")
    return (user, password) if user and password else None


def fetch(url, tries=3, proxy=""):
    """Subscription text: directly, then (when given) through the fallback proxy. Retries only transient errors;
    the link and error text are never printed."""
    try:
        return _fetch(url, tries, "")
    except RuntimeError:
        if not proxy:
            raise
        log("subscription not reachable directly — through the proxy")
        return _fetch(url, tries, proxy)


def _fetch(url, tries, proxy):
    req = urllib.request.Request(url, headers={"User-Agent": "v2rayNG/1.8"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
    for attempt in range(tries):
        try:
            with opener.open(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as e:
            e.close()
            if e.code not in (408, 429, 500, 502, 503, 504) or attempt == tries - 1:
                raise RuntimeError(f"subscription answered HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            if attempt == tries - 1:
                raise RuntimeError("subscription is not reachable") from None
        delay = 5 * (attempt + 1)
        log(f"subscription not reachable, try {attempt + 2}/{tries} in {delay} s")
        time.sleep(delay)
    raise RuntimeError("subscription is not reachable")


def parse(raw):
    """vless:// Reality servers from a subscription (plain text or base64)."""
    text = raw
    if "://" not in raw:
        try:
            text = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
        except (ValueError, UnicodeError):
            text = raw
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("vless://"):
            continue
        p = urlparse(line)
        q = {k: v[0] for k, v in parse_qs(p.query).items()}
        if q.get("security") != "reality" or not p.hostname or not p.port or not p.username:
            continue
        out.append({
            "name": unquote(p.fragment).strip(), "host": p.hostname, "port": p.port, "uuid": p.username,
            "flow": q.get("flow", ""), "sni": q.get("sni", ""), "fp": q.get("fp", "chrome"),
            "pbk": q.get("pbk", ""), "sid": q.get("sid", ""), "spx": q.get("spx", "/"),
            "type": q.get("type", "tcp"),
        })
    return out


def wanted(servers, s):
    marks, countries, exclude = s["name_marks"], s["countries"], s["exclude"]
    fit = [x for x in servers
           if all(m in x["name"] for m in marks)
           and (not countries or any(c in x["name"] for c in countries))
           and not any(e in x["name"] for e in exclude)]
    # countries are listed in order of preference: the first listed country that has a live server wins
    rank = lambda x: next((i for i, c in enumerate(countries) if c in x["name"]), len(countries))
    return sorted(fit, key=rank)


def key(x):
    return f"{x['host']}:{x['port']}"


def vless_outbound(x, tag="vpn"):
    return {
        "tag": tag, "protocol": "vless",
        "settings": {"vnext": [{"address": x["host"], "port": x["port"],
                                "users": [{"id": x["uuid"], "encryption": "none", "flow": x["flow"]}]}]},
        "streamSettings": {"network": x["type"], "security": "reality",
                           "realitySettings": {"serverName": x["sni"], "fingerprint": x["fp"],
                                               "publicKey": x["pbk"], "shortId": x["sid"], "spiderX": x["spx"]}},
    }


def http_server(url, auth):
    p = urlparse(url)
    server = {"address": p.hostname, "port": p.port or 80}
    if auth:
        server["users"] = [{"user": auth[0], "pass": auth[1]}]
    return server


def live_config(x, s, auth):
    """The exit itself: inbound on the configured port, the VPN server, the fallback and the balancer between them."""
    inbound = {"tag": "in", "listen": s["listen"], "port": int(s["port"]), "protocol": s["inbound"], "settings": {}}
    if s["inbound"] == "http":
        inbound["settings"] = {"accounts": [{"user": auth[0], "pass": auth[1]}]} if auth else {}
    else:
        inbound["settings"] = ({"auth": "password", "accounts": [{"user": auth[0], "pass": auth[1]}]}
                               if auth else {"auth": "noauth"})
        inbound["settings"]["udp"] = False
    outbounds = [vless_outbound(x)]
    if s["fallback"]:
        outbounds.append({"tag": "fallback", "protocol": "http",
                          "settings": {"servers": [http_server(s["fallback"], auth)]}})
    outbounds.append({"tag": "block", "protocol": "blackhole"})
    rules = [{"type": "field", "ip": ["geoip:private"], "outboundTag": "block"}]
    # no access log: the journal would otherwise list every address the server's agents visit
    cfg = {"log": {"loglevel": "warning", "access": "none"}, "inbounds": [inbound], "outbounds": outbounds}
    if s["fallback"]:
        cfg["observatory"] = {"subjectSelector": ["vpn"], "probeUrl": s["probe_url"],
                              "probeInterval": s["probe_interval"], "enableConcurrency": False}
        cfg["routing"] = {"balancers": [{"tag": "exit", "selector": ["vpn"], "fallbackTag": "fallback",
                                         "strategy": {"type": "leastPing"}}],
                          "rules": rules + [{"type": "field", "inboundTag": ["in"], "balancerTag": "exit"}]}
    else:
        cfg["routing"] = {"rules": rules + [{"type": "field", "inboundTag": ["in"], "outboundTag": "vpn"}]}
    return cfg


def test_config(x, port):
    return {"log": {"loglevel": "warning"},
            "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
            "outbounds": [vless_outbound(x)]}


def through(port, url, timeout=12):
    """Any HTTP answer from the check address through a SOCKS port on this host (curl: no Python SOCKS needed)."""
    r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", str(timeout), "-w", "%{http_code}",
                        "--socks5-hostname", f"127.0.0.1:{port}", url], capture_output=True, text=True)
    code = r.stdout.strip()
    return code.isdigit() and 100 <= int(code) < 600


def probe(x, s):
    """A temporary xray with only this server on the test port; passes when the check address answers through it."""
    fd, cfg = tempfile.mkstemp(prefix="vpn-egress-test-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(test_config(x, int(s["test_port"])), f)
    env = dict(os.environ, XRAY_LOCATION_ASSET=s["assets"])
    try:
        proc = subprocess.Popen([s["xray"], "run", "-c", cfg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=env)
    except OSError:
        os.remove(cfg)                 # the temporary config never outlives a failed start
        raise
    try:
        for _ in range(25):
            try:
                socket.create_connection(("127.0.0.1", int(s["test_port"])), 0.3).close()
                break
            except OSError:
                time.sleep(0.2)
        t = time.time()
        ok = through(int(s["test_port"]), s["check_url"])
        return ok, int((time.time() - t) * 1000)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        os.remove(cfg)


def current(s):
    try:
        with open(s["state"]) as f:
            return f.read().strip()
    except OSError:
        return ""


def apply(x, s, auth):
    base, ext = os.path.splitext(s["live_config"])
    tmp = base + ".new" + (ext or ".json")          # xray picks the format by the extension
    old = os.umask(0o077)
    try:
        with open(tmp, "w") as f:
            json.dump(live_config(x, s, auth), f, indent=1)
    finally:
        os.umask(old)
    check = subprocess.run([s["xray"], "run", "-test", "-c", tmp], capture_output=True, text=True,
                           env=dict(os.environ, XRAY_LOCATION_ASSET=s["assets"]))
    if check.returncode != 0:
        os.remove(tmp)
        tail = [l for l in (check.stdout + check.stderr).splitlines() if "Failed" in l or "failed" in l]
        raise RuntimeError("xray rejected the generated config: " + (tail[-1][-300:] if tail else "no reason given"))
    group = s.get("config_group")
    if group:
        try:
            import grp
            os.chown(tmp, 0, grp.getgrnam(group).gr_gid)
            os.chmod(tmp, 0o640)
        except (KeyError, PermissionError):
            pass
    os.replace(tmp, s["live_config"])
    subprocess.run(["systemctl", "restart", s["unit"]], check=True)
    os.makedirs(os.path.dirname(s["state"]), exist_ok=True)
    with open(s["state"], "w") as f:
        f.write(key(x))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--settings", default=SETTINGS)
    ap.add_argument("--dry-run", action="store_true", help="probe and print, change nothing")
    a = ap.parse_args(argv)
    s = load_settings(a.settings)
    url = sys.stdin.readline().strip()
    if not url:
        log("no subscription link on stdin"); return 1
    if not os.access(s["xray"], os.X_OK):
        log(f"xray is not found at {s['xray']}: run deploy/vpn-egress/install.sh"); return 1
    try:
        servers = wanted(parse(fetch(url, proxy=s["fetch_proxy"])), s)
    except RuntimeError as e:
        log(str(e)); return 1
    log(f"servers in the subscription that fit: {len(servers)}")
    if not servers:
        return 1
    auth = read_auth(s["auth_file"])
    cur = current(s)
    servers.sort(key=lambda x: key(x) != cur)          # the current one first: no jumping without need
    for x in servers:
        ok, ms = probe(x, s)
        log(f"{'OK ' if ok else 'no '} {x['name'][:40]:40} {x['host']} {ms} ms")
        if not ok:
            continue
        if key(x) == cur and os.path.exists(s["live_config"]):
            log("current server works — kept"); return 0
        if a.dry_run:
            log("dry run: would switch to this server"); return 0
        try:
            apply(x, s, auth)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            log(f"could not apply this server: {e}"); return 2
        log(f"switched to {x['name'][:40]} ({x['host']}), exit restarted"); return 0
    log("no server of the subscription passed the probe; the live config is unchanged")
    return 1


if __name__ == "__main__":
    sys.exit(main())
