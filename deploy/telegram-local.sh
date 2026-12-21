#!/bin/bash
# Local Telegram Bot API server: one per machine, shared by every bot on it (large files, up to 2 GB).
# Run as root.
#
#   telegram-local.sh install --credentials FILE [--egress-proxy FILE]
#                                                           set up the shared server, or reuse the running one
#   telegram-local.sh egress --proxy FILE | --off           the server's exit to Telegram through a proxy, or back to direct
#   telegram-local.sh egress --host-user USER [--proxy FILE] | --drop-host-user USER
#                                                           the same exit for a host service account (My Telegram: vallis-tg-<instance>)
#   telegram-local.sh switch  --bb-user USER --bb-url URL --bb-data DIR [--to local|cloud] [--restart-unit UNIT] [--bb-path PATH]
#                                                           move one bot's bridge to the local server or back
#   telegram-local.sh upgrade                               recreate the server from the pinned image (data kept); the previous
#                                                           container stays stopped as vallis-telegram-api-prev for a rollback
#   telegram-local.sh bots-talk --bb-data DIR [--api URL]   turn on bot-to-bot communication for this bridge's bot (setMySettings
#                                                           can_communicate_with_bots, Bot API 10.5+): agents of the organization
#                                                           see each other in shared chats; switch to local does it too
#   telegram-local.sh avatar --bb-data DIR --file IMAGE [--api URL]
#                                                           set the bot's profile photo from the employee's passport picture
#                                                           (setMyProfilePhoto, static; PNG is converted to JPG by ffmpeg) and
#                                                           check it through getUserProfilePhotos. Only this method: with no
#                                                           photo, removeMyProfilePhoto would delete the current one
#
# FILE holds TELEGRAM_API_ID and TELEGRAM_API_HASH of a Telegram application (my.telegram.org). It is copied
# to /var/lib/telegram-api/credentials.env (600, root) and never printed.
# Without this server a bridge works through api.telegram.org with the usual file size limits.
#
# Exit through a proxy (a server where Telegram is closed): telegram-bot-api talks to Telegram's data centres over
# MTProto and has no proxy setting of its own (its --proxy is for webhooks only). With --egress-proxy the container
# runs in a docker network of its own, and every TCP connection it opens to a public address is redirected on this
# host to redsocks (Ubuntu package), which passes it through the server's HTTP proxy (CONNECT). FILE holds
# PROXY_URL=http://[user:password@]host:port; it is copied to /var/lib/telegram-api/egress/ (600, root) and never
# printed. The rules and redsocks live in the unit vallis-telegram-api-egress.service; requests from this host to the
# server (bridges) are not affected. `egress --off` removes the unit and the rules and recreates the container on the
# default network (data kept).
#
# A host service that talks MTProto itself (My Telegram's vallis-tg-<instance>) is added with --host-user: every new
# TCP connection that account opens to a public address goes to the same redsocks (iptables nat OUTPUT, matched by
# the process owner; loopback and private addresses stay direct, so its sign-in page behind the web server is not
# affected). The list is $EGRESS/host-users; the service's code has no proxy setting and needs none.
set -euo pipefail

NAME=vallis-telegram-api
# Bot API 10.5 or later: setMySettings (bot-to-bot communication) is not in 10.0. Pinned by digest.
IMAGE=aiogram/telegram-bot-api@sha256:e5dda1cf525887aa6a9629824bc5984a9809614d9c2109aed9374c25ae29f957
ROOT=/var/lib/telegram-api
PORT=${PORT:-8083}
URL=http://127.0.0.1:$PORT
SERVICE_USER=telegram-api
NET=vallis-telegram-api                       # docker network of the server when it exits through a proxy
EGRESS=$ROOT/egress; EGRESS_UNIT=vallis-telegram-api-egress; EGRESS_PORT=12345
EGRESS_RULES=/usr/local/lib/vallis-telegram-api/egress-rules

cmd=${1:-}; shift || true
declare -A opt
while [ $# -gt 0 ]; do opt[${1#--}]=${2:-}; shift 2 || break; done

need() { [ -n "${opt[$1]:-}" ] || { echo "missing --$1" >&2; exit 2; }; }

egress_on() { [ -f $EGRESS/proxy.env ]; }

# The proxy file into redsocks' configuration (values never printed), the rules and the unit; starts the unit.
egress_setup() {
  [ -f "$1" ] || { echo "no proxy file" >&2; exit 2; }
  grep -q '^PROXY_URL=' "$1" || { echo "the proxy file needs PROXY_URL=http://[user:password@]host:port" >&2; exit 2; }
  command -v redsocks >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq redsocks >/dev/null; }
  systemctl disable -q --now redsocks.service 2>/dev/null || true    # the package's own unit: ours runs instead
  install -d -m 0700 -o root -g root $EGRESS
  [ "$1" = $EGRESS/proxy.env ] || install -m 0600 -o root -g root "$1" $EGRESS/proxy.env
  docker network inspect $NET >/dev/null 2>&1 || docker network create --driver bridge $NET >/dev/null
  local subnet gateway
  subnet=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' $NET)
  gateway=$(docker network inspect -f '{{range .IPAM.Config}}{{.Gateway}}{{end}}' $NET)
  [ -n "$subnet" ] && [ -n "$gateway" ] || { echo "docker network $NET has no subnet" >&2; exit 1; }
  ( umask 077; python3 - "$EGRESS/proxy.env" "$gateway" "$EGRESS_PORT" > $EGRESS/redsocks.conf ) <<'EOF' || { echo "PROXY_URL is not http://[user:password@]host:port" >&2; exit 2; }
import socket, sys, urllib.parse
url = next(l.split("=", 1)[1].strip().strip('"\'') for l in open(sys.argv[1]) if l.startswith("PROXY_URL="))
u = urllib.parse.urlsplit(url)
if u.scheme != "http" or not u.hostname or not u.port:
    sys.exit(1)
q = lambda v: '"%s"' % urllib.parse.unquote(v).replace("\\", "\\\\").replace('"', '\\"')
auth = ("  login = %s;\n  password = %s;\n" % (q(u.username), q(u.password or ""))) if u.username else ""
print('base {\n  log_debug = off;\n  log_info = on;\n  log = "syslog:daemon";\n  daemon = off;\n'
      '  redirector = iptables;\n  user = redsocks;\n  group = redsocks;\n}\n'
      'redsocks {\n  local_ip = %s;\n  local_port = %s;\n  ip = %s;\n  port = %d;\n  type = http-connect;\n%s}'
      % (sys.argv[2], sys.argv[3], socket.gethostbyname(u.hostname), u.port, auth))   # redsocks takes an address
EOF
  install -d -m 0755 "$(dirname $EGRESS_RULES)"
  cat > $EGRESS_RULES <<EOF
#!/bin/sh
# Put by deploy/telegram-local.sh: TCP from the local Telegram server's network ($subnet) to public addresses goes to
# redsocks ($gateway:$EGRESS_PORT), which passes it through the server's proxy. up | down
# Host service accounts listed in $EGRESS/host-users go the same way (nat OUTPUT by the process owner).
iptables -t nat -D PREROUTING -s $subnet -j VALLIS_TG_EGRESS 2>/dev/null
iptables -t nat -S OUTPUT | grep -e '-j VALLIS_TG_EGRESS_HOST\$' | sed 's/^-A //' | while read -r r; do eval iptables -t nat -D \$r; done
for c in VALLIS_TG_EGRESS VALLIS_TG_EGRESS_HOST; do iptables -t nat -F \$c 2>/dev/null; iptables -t nat -X \$c 2>/dev/null; done
[ "\$1" = up ] || exit 0
private="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4"
iptables -t nat -N VALLIS_TG_EGRESS
for d in \$private; do iptables -t nat -A VALLIS_TG_EGRESS -d \$d -j RETURN; done
iptables -t nat -A VALLIS_TG_EGRESS -p tcp -j REDIRECT --to-ports $EGRESS_PORT
iptables -t nat -I PREROUTING 1 -s $subnet -j VALLIS_TG_EGRESS
iptables -t nat -N VALLIS_TG_EGRESS_HOST
for d in \$private; do iptables -t nat -A VALLIS_TG_EGRESS_HOST -d \$d -j RETURN; done
iptables -t nat -A VALLIS_TG_EGRESS_HOST -p tcp -j DNAT --to-destination $gateway:$EGRESS_PORT
[ -f $EGRESS/host-users ] || exit 0
while read -r u; do
  [ -n "\$u" ] || continue
  id -u "\$u" >/dev/null 2>&1 || { echo "egress: no account \$u, skipped" >&2; continue; }
  iptables -t nat -A OUTPUT -m owner --uid-owner "\$(id -u "\$u")" -j VALLIS_TG_EGRESS_HOST
done < $EGRESS/host-users
EOF
  chmod 0755 $EGRESS_RULES
  cat > /etc/systemd/system/$EGRESS_UNIT.service <<EOF
[Unit]
Description=Local Telegram Bot API: exit to Telegram through the server's proxy (redsocks)
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
ExecStartPre=$EGRESS_RULES up
ExecStart=/usr/sbin/redsocks -c $EGRESS/redsocks.conf
ExecStopPost=$EGRESS_RULES down
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable -q $EGRESS_UNIT
  systemctl restart $EGRESS_UNIT
  sleep 1
  systemctl is-active -q $EGRESS_UNIT || { echo "$EGRESS_UNIT did not start: journalctl -u $EGRESS_UNIT" >&2; exit 1; }
}

egress_remove() {
  systemctl disable -q --now $EGRESS_UNIT 2>/dev/null || true
  rm -f /etc/systemd/system/$EGRESS_UNIT.service; systemctl daemon-reload
  [ -x $EGRESS_RULES ] && $EGRESS_RULES down; rm -f $EGRESS_RULES
  rm -rf $EGRESS
}

egress() {
  if [ -n "${opt[off]+x}" ]; then
    egress_on || { echo "The server already goes to Telegram directly."; return; }
    egress_remove
    if running; then docker rm -f $NAME >/dev/null; run_server; fi
    docker network rm $NET >/dev/null 2>&1 || true
    echo "The local Telegram server goes to Telegram directly."
    return
  fi
  if [ -n "${opt[drop-host-user]:-}" ]; then
    egress_on || { echo "The server already goes to Telegram directly."; return; }
    sed -i "/^${opt[drop-host-user]}\$/d" $EGRESS/host-users 2>/dev/null || true
    $EGRESS_RULES up
    echo "${opt[drop-host-user]} goes to Telegram directly."
    return
  fi
  if [ -n "${opt[host-user]:-}" ]; then
    id -u "${opt[host-user]}" >/dev/null 2>&1 || { echo "no account ${opt[host-user]}" >&2; exit 2; }
    [ -n "${opt[proxy]:-}" ] || egress_on || { echo "missing --proxy: the server does not use a proxy yet" >&2; exit 2; }
    install -d -m 0700 -o root -g root $EGRESS
    grep -qx "${opt[host-user]}" $EGRESS/host-users 2>/dev/null || { umask 077; echo "${opt[host-user]}" >> $EGRESS/host-users; }
  fi
  egress_setup "${opt[proxy]:-$EGRESS/proxy.env}"
  if running && [ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' $NAME)" != $NET ]; then
    docker rm -f $NAME >/dev/null; run_server
  fi
  echo "The local Telegram server goes to Telegram through the proxy ($EGRESS_UNIT)."
  [ -z "${opt[host-user]:-}" ] || echo "${opt[host-user]} goes to Telegram through the same proxy."
}

running() { command -v docker >/dev/null && [ "$(docker inspect -f '{{.State.Running}}' $NAME 2>/dev/null)" = true ]; }

install_server() {
  if running; then
    echo "Local Telegram server already runs on this machine: $URL (reused)."
    return
  fi
  need credentials
  [ -f "${opt[credentials]}" ] || { echo "no credentials file" >&2; exit 2; }
  grep -q '^TELEGRAM_API_ID=' "${opt[credentials]}" && grep -q '^TELEGRAM_API_HASH=' "${opt[credentials]}" ||
    { echo "credentials file needs TELEGRAM_API_ID and TELEGRAM_API_HASH" >&2; exit 2; }
  if ! command -v docker >/dev/null; then
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io >/dev/null
    systemctl enable --now docker >/dev/null
  fi
  getent group $SERVICE_USER >/dev/null || groupadd --system $SERVICE_USER
  id $SERVICE_USER >/dev/null 2>&1 || useradd --system --gid $SERVICE_USER --home-dir $ROOT --shell /usr/sbin/nologin $SERVICE_USER
  install -d -m 0750 -o $SERVICE_USER -g $SERVICE_USER $ROOT $ROOT/data $ROOT/temp
  install -m 0600 -o root -g root "${opt[credentials]}" $ROOT/credentials.env
  [ -z "${opt[egress-proxy]:-}" ] || egress_setup "${opt[egress-proxy]}"
  docker rm -f $NAME >/dev/null 2>&1 || true
  # The server runs under its own account; each bot's BB reads its files through the group membership.
  run_server
  echo "Local Telegram server runs: $URL, data $ROOT/data."
}

run_server() {
  local network=()
  egress_on && network=(--network $NET)
  docker run -d --name $NAME --restart unless-stopped "${network[@]}" \
    --user "$(id -u $SERVICE_USER):$(id -g $SERVICE_USER)" \
    --env-file $ROOT/credentials.env \
    -p 127.0.0.1:$PORT:8081 -v $ROOT/data:$ROOT/data -v $ROOT/temp:$ROOT/temp \
    --memory 1g --cpus 1 --log-opt max-size=10m --log-opt max-file=2 \
    --entrypoint telegram-bot-api $IMAGE --local --dir=$ROOT/data --temp-dir=$ROOT/temp --http-port=8081 >/dev/null
  for _ in $(seq 1 30); do curl -s -o /dev/null "$URL" && break; sleep 1; done
  running || { echo "local Telegram server did not start" >&2; exit 1; }
}

bb_as() { cd / && sudo -u "${opt[bb-user]}" env HOME="$(getent passwd "${opt[bb-user]}" | cut -d: -f6)" \
  BB_DATA_DIR="${opt[bb-data]}" BB_SERVER_URL="${opt[bb-url]}" PATH="${opt[bb-path]:-$PATH}" bb "$@"; }
setting() { bb_as plugin config telegram-projects set "$1" "$2" >/dev/null || { echo "could not set $1" >&2; exit 1; }; }
current() { bb_as plugin config telegram-projects 2>/dev/null | sed -n "s/^$1 = \"\{0,1\}\([^\" ]*\)\"\{0,1\} .*/\1/p" | head -1; }

bots_talk() {
  need bb-data
  local api=${opt[api]:-$URL} token
  token=$(cat "${opt[bb-data]}/plugins/telegram-projects/secrets/botToken" 2>/dev/null || true)
  [ -n "$token" ] || { echo "bot token not found in the bridge secrets" >&2; exit 1; }
  if curl -s --max-time 30 -X POST "$api/bot$token/setMySettings" -H 'Content-Type: application/json' \
      -d '{"can_communicate_with_bots":true}' | grep -q '"ok":true'; then
    echo "Bot-to-bot communication is on."
  else
    echo "setMySettings refused: the Bot API server must be 10.5 or later (telegram-local.sh upgrade)" >&2; unset token; exit 1
  fi
  unset token
}

avatar() {
  need bb-data; need file
  [ -f "${opt[file]}" ] || { echo "no image file: ${opt[file]}" >&2; exit 2; }
  local api=${opt[api]:-$URL} token tmp id
  token=$(cat "${opt[bb-data]}/plugins/telegram-projects/secrets/botToken" 2>/dev/null || true)
  [ -n "$token" ] || { echo "bot token not found in the bridge secrets" >&2; exit 1; }
  tmp=$(mktemp --suffix=.jpg)
  if ! ffmpeg -loglevel error -y -i "${opt[file]}" -q:v 2 "$tmp"; then rm -f "$tmp"; unset token; echo "could not convert the picture" >&2; exit 1; fi
  if ! curl -s --max-time 60 -X POST "$api/bot$token/setMyProfilePhoto" \
      -F 'photo={"type":"static","photo":"attach://p"}' -F "p=@$tmp" | grep -q '"ok":true'; then
    rm -f "$tmp"; unset token; echo "setMyProfilePhoto refused (the Bot API server must know it: telegram-local.sh upgrade)" >&2; exit 1
  fi
  rm -f "$tmp"
  id=$(curl -s --max-time 30 "$api/bot$token/getMe" | sed -n 's/.*"id":\([0-9]*\).*/\1/p' | head -1)
  if curl -s --max-time 30 "$api/bot$token/getUserProfilePhotos?user_id=$id&limit=1" | grep -q '"total_count":[1-9]'; then
    echo "The bot's profile photo is set."
  else
    unset token; echo "the photo was sent, but the bot shows none" >&2; exit 1
  fi
  unset token
}

upgrade_server() {
  running || { echo "the server is not running: telegram-local.sh install" >&2; exit 1; }
  [ "$(docker inspect -f '{{.Config.Image}}' $NAME)" = "$IMAGE" ] && { echo "Already on the pinned image."; return; }
  docker pull -q "$IMAGE" >/dev/null
  docker rm -f $NAME-prev >/dev/null 2>&1 || true
  docker stop -t 20 $NAME >/dev/null && docker rename $NAME $NAME-prev
  run_server
  echo "Upgraded. Rollback: docker rm -f $NAME && docker rename $NAME-prev $NAME && docker start $NAME"
}

switch_bot() {
  need bb-user; need bb-url; need bb-data
  local to=${opt[to]:-local}
  # Global, not local: the EXIT trap runs after this function has returned.
  WAS_ENABLED=$(current enabled); WAS_CHAT=$(current chatEnabled)
  # Receivers stop while the bot changes servers; they come back as they were.
  setting enabled false; setting chatEnabled false
  trap 'setting enabled "$WAS_ENABLED"; setting chatEnabled "$WAS_CHAT"' EXIT
  if [ "$to" = local ]; then
    running || { echo "run: telegram-local.sh install first" >&2; exit 1; }
    usermod -aG $SERVICE_USER "${opt[bb-user]}"
    local username; username=$(bb_as telegram-projects status --json | sed -n 's/.*"bot": *"\([^"]*\)".*/\1/p' | head -1)
    [ -n "$username" ] || { echo "bot username unknown: is the bridge configured?" >&2; exit 1; }
    local input; input=$(mktemp); chmod 644 "$input"; printf '{"expectedUsername":"%s","confirm":true}' "$username" >"$input"
    for _ in $(seq 1 30); do
      out=$(bb_as plugin rpc call telegram-projects prepareLocalApi --input-file "$input" --json 2>&1) && break
      echo "$out" | grep -q wait_for_receivers_to_stop || { rm -f "$input"; echo "$out" >&2; exit 1; }
      sleep 2
    done
    rm -f "$input"
    setting telegramApiRoot "$URL"; setting telegramLocalRoot "$ROOT/data"
    # Received files land on this machine: the bridge hands them only to threads running here.
    local host; host=$(bb_as machine list 2>/dev/null | awk '$2=="server"{for(i=1;i<=NF;i++) if($i ~ /^host_/) print $i}' | head -1)
    [ -n "$host" ] && setting telegramFileHostId "$host"
    echo "Bot @$username uses the local Telegram server."
    bots_talk || echo "Bot-to-bot communication is not on yet: telegram-local.sh bots-talk after an upgrade." >&2
    if [ -n "${opt[restart-unit]:-}" ]; then
      trap - EXIT; setting enabled "$WAS_ENABLED"; setting chatEnabled "$WAS_CHAT"
      systemctl restart "${opt[restart-unit]}"   # the BB process picks up the new group membership
      echo "Restarted ${opt[restart-unit]}."
    else
      echo "Restart this user's BB so it can read the received files (group $SERVICE_USER)."
    fi
  else
    # Back to api.telegram.org: log out of the local server; Telegram lets the bot in again after 10 minutes.
    local token; token=$(cat "${opt[bb-data]}/plugins/telegram-projects/secrets/botToken" 2>/dev/null || true)
    [ -n "$token" ] || { echo "bot token not found in the bridge secrets" >&2; exit 1; }
    curl -s -o /dev/null --max-time 30 "$URL/bot$token/logOut" || true
    unset token
    setting telegramApiRoot https://api.telegram.org; setting telegramLocalRoot ""
    echo "Bot moved back to api.telegram.org; Telegram accepts it there about 10 minutes after the logout."
  fi
}

case "$cmd" in
  install) install_server ;;
  switch) switch_bot ;;
  upgrade) upgrade_server ;;
  bots-talk) bots_talk ;;
  avatar) avatar ;;
  egress) egress ;;
  *) sed -n '2,36p' "$0"; exit 2 ;;
esac
