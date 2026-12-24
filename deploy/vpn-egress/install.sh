#!/bin/bash
# Server exit through a VPN subscription (one per server) — for servers where Telegram, OpenAI or GitHub are closed.
#
#   install.sh --subscription secret:<account>:<NAME> | file:<path>
#              [--port 3128] [--inbound http|socks] [--auth-from-proxy-env /etc/vallis-proxy/<name>.env]
#              [--fallback http://127.0.0.1:3129] [--countries "Германия,Нидерланды"] [--name-marks "PREMIUM"]
#              [--exclude "Россия"] [--check-url https://api.openai.com/v1/models] [--download-proxy-env <file>]
#   install.sh ... --dry-run   puts xray and settings in place and only probes the subscription: no services, port untouched
#   install.sh status | refresh | remove
#
# What it puts on the server:
#   /opt/vallis-vpn-egress      xray (official release, pinned version and sha256) with its geo files, refresh.py
#   /etc/vallis-vpn-egress      settings.json, auth (user:password of the exit, root 600), xray.json (root:group 640)
#   vallis-vpn-egress.service   the exit: xray on 127.0.0.1:<port> as account vallis-vpn-egress, restarts itself
#   vallis-vpn-egress-refresh.{service,timer}   every 30 minutes (and 2 minutes after boot) keeps the exit on a live
#                               server of the subscription: the current one while it passes, otherwise the first one
#                               that passes a probe through a temporary xray (refresh.py)
# The subscription link is a secret: with secret:<account>:<NAME> it stays only in that account's credentials store
# (vallis-secret) and goes to refresh.py through a pipe on every run; with file:<path> it is read from a root-only file.
# It is never printed or logged. --auth-from-proxy-env takes user and password from the server's proxy file, so the
# consumers of that file (BB, decide, the local Bot API, «My Telegram») keep working unchanged when the exit replaces
# the previous proxy on the same port. --fallback is that previous proxy moved to another port: while the VPN server
# is dead (xray's observatory probes it every 30 s) traffic goes there, until the next refresh finds a live server.
set -uo pipefail
export LC_ALL=C.UTF-8
here=$(cd "$(dirname "$0")" && pwd)
XRAY_VERSION=26.3.27
XRAY_SHA256=23cd9af937744d97776ee35ecad4972cf4b2109d1e0fe6be9930467608f7c8ae   # Xray-linux-64.zip, GitHub release digest
opt=/opt/vallis-vpn-egress; conf=/etc/vallis-vpn-egress; state=/var/lib/vallis-vpn-egress; units=/etc/systemd/system
user=vallis-vpn-egress; unit=vallis-vpn-egress.service
action=install; subscription=""; port=3128; inbound=http; auth_env=""; fallback=""; countries=""; marks=""
exclude=""; check_url=https://api.openai.com/v1/models; download_env=""; dry=0
case "${1:-}" in status|refresh|remove) action=$1; shift;; esac
while [ $# -gt 0 ]; do
  case "$1" in
    --subscription) subscription=$2; shift 2;;
    --port) port=$2; shift 2;;
    --inbound) inbound=$2; shift 2;;
    --auth-from-proxy-env) auth_env=$2; shift 2;;
    --fallback) fallback=$2; shift 2;;
    --countries) countries=$2; shift 2;;
    --name-marks) marks=$2; shift 2;;
    --exclude) exclude=$2; shift 2;;
    --check-url) check_url=$2; shift 2;;
    --download-proxy-env) download_env=$2; shift 2;;
    --dry-run) dry=1; shift;;
    *) echo "unknown option $1" >&2; exit 64;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 77; }
fail() { echo "vpn-egress: $*" >&2; exit 1; }

if [ "$action" = status ]; then
  printf '{"exit": "%s", "refresh_timer": "%s", "current": "%s", "port": %s}\n' \
    "$(systemctl is-active $unit 2>/dev/null)" "$(systemctl is-active vallis-vpn-egress-refresh.timer 2>/dev/null)" \
    "$(cut -d: -f1 $state/current 2>/dev/null)" \
    "$(python3 -c "import json;print(json.load(open('$conf/settings.json')).get('port',0))" 2>/dev/null || echo 0)"
  exit 0
fi
if [ "$action" = refresh ]; then systemctl start vallis-vpn-egress-refresh.service; journalctl -u vallis-vpn-egress-refresh.service -n 20 --no-pager -o cat; exit 0; fi
if [ "$action" = remove ]; then
  systemctl disable -q --now vallis-vpn-egress-refresh.timer $unit 2>/dev/null
  rm -f $units/vallis-vpn-egress.service $units/vallis-vpn-egress-refresh.{service,timer}; systemctl daemon-reload
  rm -rf "$opt" "$conf" "$state"; echo "removed (the previous proxy on the port is not restored by this script)"; exit 0
fi

case "$subscription" in secret:*:*|file:/*) ;; *) fail "--subscription secret:<account>:<NAME> or file:<absolute path> is required";; esac
case "$inbound" in http|socks) ;; *) fail "--inbound is http or socks";; esac
[[ $port =~ ^[1-9][0-9]{2,4}$ ]] || fail "bad --port"
if [ -n "$fallback" ] && ! [[ $fallback =~ ^http://127\.0\.0\.1:[0-9]+$ ]]; then fail "--fallback is http://127.0.0.1:<port>"; fi
if [[ $subscription == secret:* ]]; then
  acct=$(cut -d: -f2 <<<"$subscription"); name=$(cut -d: -f3 <<<"$subscription")
  id "$acct" >/dev/null 2>&1 || fail "no account $acct"
  [[ $name =~ ^[A-Z_][A-Z0-9_]*$ ]] || fail "bad secret name $name"
fi
for cmd in curl python3; do command -v $cmd >/dev/null || fail "$cmd is needed"; done

# xray: the official release with its sha256; the previous copy stays until the new one is checked.
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
if [ "$("$opt/xray" version 2>/dev/null | awk 'NR==1{print $2}')" != "$XRAY_VERSION" ]; then
  ( [ -n "$download_env" ] && { set -a; . "$download_env"; set +a; }
    curl -fsSL --retry 2 -o "$work/xray.zip" \
      "https://github.com/XTLS/Xray-core/releases/download/v$XRAY_VERSION/Xray-linux-64.zip" ) || fail "download of xray failed"
  [ "$(sha256sum "$work/xray.zip" | cut -c1-64)" = "$XRAY_SHA256" ] || fail "xray checksum does not match the pinned one; nothing installed"
  python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2], ["xray", "geoip.dat", "geosite.dat"])' \
    "$work/xray.zip" "$work/x" || fail "xray archive is not as expected"
  chmod 755 "$work/x/xray"
  "$work/x/xray" version >/dev/null || fail "xray does not run here"
  install -d -m 755 "$opt"; install -m 755 "$work/x/xray" "$opt/xray.new"; mv -f "$opt/xray.new" "$opt/xray"
  install -m 644 "$work/x/geoip.dat" "$work/x/geosite.dat" "$opt/"
fi
install -m 755 "$here/refresh.py" "$opt/refresh.py"

id "$user" >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$user"
install -d -m 750 -o root -g "$user" "$conf"; install -d -m 700 "$state"

# user:password of the exit — from the server's proxy file, so its consumers keep working unchanged.
if [ -n "$auth_env" ]; then
  python3 - "$auth_env" "$conf/auth" <<'PY' || fail "no user:password in the proxy URL of $auth_env"
import os, re, sys
from urllib.parse import unquote, urlparse
url = ""
for line in open(sys.argv[1]):
    m = re.match(r"\s*(?:export\s+)?(HTTPS_PROXY|https_proxy|HTTP_PROXY|http_proxy)=(.*)", line)
    if m:
        url = m.group(2).strip().strip("'\""); break
p = urlparse(url)
if not (p.username and p.password):
    sys.exit(1)
old = os.umask(0o077)
with open(sys.argv[2], "w") as f:
    f.write(f"{unquote(p.username)}:{unquote(p.password)}\n")
os.umask(old)
PY
  chmod 600 "$conf/auth"
  # git asks a proxy without credentials first and waits for 407 on the same connection; xray closes it after 407
  # ("Proxy CONNECT aborted"), so git on this server sends Basic credentials at once — harmless for any proxy.
  if [ "$inbound" = http ] && command -v git >/dev/null; then git config --system http.proxyAuthMethod basic; fi
fi

python3 - "$conf/settings.json" <<PY
import json, sys
split = lambda v: [x.strip() for x in v.split(",") if x.strip()]
fallback = "$fallback"
auth = "$conf/auth" if "$auth_env" else ""
s = {"xray": "$opt/xray", "assets": "$opt", "live_config": "$conf/xray.json", "state": "$state/current",
     "unit": "$unit", "listen": "127.0.0.1", "port": int("$port"), "inbound": "$inbound", "auth_file": auth,
     "fallback": fallback, "check_url": "$check_url", "countries": split("$countries"),
     "name_marks": split("$marks"), "exclude": split("$exclude"), "config_group": "$user",
     "subscription": "$subscription"}
if fallback:
    from urllib.parse import urlparse
    p = urlparse(fallback)
    if auth:
        user, _, pw = open(auth).read().strip().partition(":")
        s["fetch_proxy"] = f"http://{user}:{pw}@{p.hostname}:{p.port}"
    else:
        s["fetch_proxy"] = fallback
json.dump(s, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
PY
chmod 600 "$conf/settings.json"

# How the refresh gets the link on every run: through a pipe, never through a file or an argument.
cat > "$opt/refresh-run" <<'SH'
#!/bin/bash
set -uo pipefail
sub=$(python3 -c "import json;print(json.load(open('/etc/vallis-vpn-egress/settings.json'))['subscription'])")
case "$sub" in
  secret:*)
    acct=$(cut -d: -f2 <<<"$sub"); name=$(cut -d: -f3 <<<"$sub"); home=$(getent passwd "$acct" | cut -d: -f6)
    path="$home/runtime/node/bin:$home/.local/bin:/usr/local/bin:/usr/bin:/bin"
    sudo -u "$acct" -H env PATH="$path" VALLIS_SECRET_OUTPUT=raw vallis-secret run "$name" -- sh -c "printf '%s\n' \"\$$name\"" \
      | /usr/bin/python3 /opt/vallis-vpn-egress/refresh.py "$@";;
  file:*) /usr/bin/python3 /opt/vallis-vpn-egress/refresh.py "$@" < "${sub#file:}";;
esac
SH
chmod 700 "$opt/refresh-run"
if [ $dry = 1 ]; then "$opt/refresh-run" --dry-run; exit $?; fi
if ss -ltn "sport = :$port" | grep -q LISTEN && ! systemctl is-active -q $unit; then
  echo "port $port is busy (the previous proxy?): move it first (for a tunnel — to the fallback port), then run again" >&2
  exit 3
fi

cat > $units/vallis-vpn-egress.service <<UNIT
[Unit]
Description=Server exit through a VPN subscription (xray on 127.0.0.1:$port)
After=network-online.target
Wants=network-online.target

[Service]
User=$user
Group=$user
Environment=XRAY_LOCATION_ASSET=$opt
ExecStart=$opt/xray run -c $conf/xray.json
Restart=always
RestartSec=2
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
MemoryMax=256M

[Install]
WantedBy=multi-user.target
UNIT
cat > $units/vallis-vpn-egress-refresh.service <<UNIT
[Unit]
Description=Keep the VPN exit on a live server of the subscription
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$opt/refresh-run
UNIT
cat > $units/vallis-vpn-egress-refresh.timer <<UNIT
[Unit]
Description=Keep the VPN exit on a live server of the subscription (every 30 minutes)

[Timer]
OnBootSec=2min
OnUnitActiveSec=30min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable -q $unit vallis-vpn-egress-refresh.timer

# First choice of a server now: the state is reset so the live config is written from these settings.
rm -f "$state/current"
"$opt/refresh-run" || fail "no server of the subscription passed the probe; see journalctl -u vallis-vpn-egress-refresh"
systemctl start vallis-vpn-egress-refresh.timer
systemctl is-active -q $unit || fail "the exit did not start: journalctl -u $unit"
echo "vpn-egress: exit on 127.0.0.1:$port, server $(cut -d: -f1 $state/current)"
