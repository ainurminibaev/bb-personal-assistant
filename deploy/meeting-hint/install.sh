#!/bin/bash
# Hint in new Bitrix24 meetings: "add the assistant to the invited" (meeting_hint.py). Off until every step is done.
#
#   install.sh install <settings.json>   account, program, service behind a socket; the address stays closed
#   install.sh open                      open the one path of the address in Caddy; refused while other accounts can manage Caddy
#   install.sh hint <command>            open-install [minutes] | enable <code> | disable | status
#   install.sh off                       one command: the path is closed, the service is stopped, no hints
#   install.sh remove                    off, then the program, its account and all it kept
#
# settings.json: {"portal":"example.bitrix24.com","url":"https://agents.example.com/meeting-hint/<random>",
#                 "agent_id":77,"text":"…","hints_for":[3,5]} — no secrets in it. hints_for: a trial, the meetings of these
#                 people only; for all meetings the word "everyone". Without it nothing is installed.
# Caddy: put this line once into the site of the url, before its other `handle` blocks, and reload:
#   import /etc/caddy/meeting-hint/*.caddy
# and in its global block `admin unix//run/caddy/admin.sock`, the folder for caddy and root alone (docs/meeting-hint.md).
# No file there — no path. The access log of that site, if there is one, does not keep bodies; do not add them.
set -euo pipefail
export LC_ALL=C.UTF-8
here=$(cd "$(dirname "$0")" && pwd)
root=${MEETING_HINT_ROOT:-}   # tests only
user=meeting-hint; opt=$root/opt/meeting-hint; conf=$root/etc/meeting-hint.json; state=$root/var/lib/meeting-hint
units=$root/etc/systemd/system; caddy=$root/etc/caddy; snippet=$caddy/meeting-hint/path.caddy
[ -n "$root" ] || [ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 77; }

hint() {
  if [ -n "$root" ]; then MEETING_HINT_CONFIG=$conf STATE_DIRECTORY=$state python3 -I "$opt/meeting_hint.py" "$@"
  else runuser -u $user -- python3 -I "$opt/meeting_hint.py" "$@"; fi
}
reload() { caddy validate --config "$caddy/Caddyfile" --adapter caddyfile >/dev/null 2>&1 && systemctl reload caddy; }
# Who can manage Caddy can turn the path to themselves. Only a socket will do: says why not, or nothing when all is right.
# First the setting, then that the trial itself works here, then every account that runs something tries for real.
not_closed() {
  local listen socket who
  listen=$(caddy adapt --config "$caddy/Caddyfile" --adapter caddyfile 2>/dev/null |
    python3 -I -c 'import json,sys; print((json.load(sys.stdin).get("admin") or {}).get("listen") or "localhost:2019")') || { echo "the settings of Caddy are not read"; return; }
  [[ $listen =~ ^unix/(/[A-Za-z0-9._/-]+)$ ]] || { echo "Caddy is managed by $listen, not by a socket"; return; }
  socket=${BASH_REMATCH[1]}
  curl -s -o /dev/null --max-time 5 --unix-socket "$socket" http://localhost/config/ || { echo "Caddy does not answer on $socket: it still runs with other settings"; return; }
  runuser -u nobody -- curl --version >/dev/null 2>&1 || { echo "no way to try it as another account"; return; }
  for who in $( (echo nobody; ps -eo user:64=) | sort -u | grep -vxE 'root|caddy'); do
    if runuser -u "$who" -- curl -s -o /dev/null --max-time 2 --unix-socket "$socket" http://localhost/config/ ||
       runuser -u "$who" -- curl -s -o /dev/null --max-time 2 http://localhost:2019/config/; then echo "Caddy can be managed by $who"; return; fi
  done
}
off() {
  local bad=0
  # The service first: whatever happens to Caddy, nothing answers behind the path any more.
  if [ -e "$units/meeting-hint.socket" ]; then
    systemctl disable -q --now meeting-hint.socket || bad=1
    systemctl stop meeting-hint.service || bad=1
  fi
  if [ -e "$opt/meeting_hint.py" ] && [ -e "$conf" ]; then hint disable || bad=1; fi
  rm -f "$snippet"
  # Every time, not only when the file was there: an earlier try may have taken the file away and not reached Caddy.
  if systemctl is-active -q caddy; then
    reload || { echo "Caddy was not reloaded: the path is still known to it, nothing answers behind it; run off again" >&2; bad=1; }
  fi
  [ $bad = 0 ] && echo "off: the path is closed, the service is stopped" || { echo "off: not everything went through, see above" >&2; return 1; }
}

case "${1:-}" in
  install)
    [ -f "${2:-}" ] || { echo "usage: install.sh install <settings.json>" >&2; exit 64; }
    MEETING_HINT_CONFIG=$2 python3 -I "$here/meeting_hint.py" check
    [ -n "$root" ] || id $user >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin $user
    install -d -m 755 "$opt" "$units"
    install -m 644 "$here/meeting_hint.py" "$opt/meeting_hint.py"
    # The settings and the path hold the address: for the service, Caddy and root alone.
    if [ -n "$root" ]; then install -m 640 "$2" "$conf"; else install -m 640 -g $user "$2" "$conf"; fi
    install -m 644 "$here/meeting-hint.service" "$here/meeting-hint.socket" "$units/"
    if [ -n "$root" ]; then install -d -m 700 "$state"; else install -d -m 700 -o $user -g $user "$state"; fi
    systemctl daemon-reload
    systemctl stop meeting-hint.socket meeting-hint.service
    systemctl enable -q --now meeting-hint.socket
    if [ -e "$snippet" ]; then echo "installed; the address was open before and stays open"; else echo "installed; the address is closed"; fi;;
  open)
    [ -e "$conf" ] || { echo "install first" >&2; exit 1; }
    grep -Eq '^[[:space:]]*import /etc/caddy/meeting-hint/\*\.caddy[[:space:]]*$' "$caddy/Caddyfile" || { echo "the import line is not in the Caddyfile, see the head of this file" >&2; exit 1; }
    why=$(not_closed)
    [ -z "$why" ] || { echo "not opened: $why; see docs/meeting-hint.md" >&2; exit 1; }
    if [ -n "$root" ]; then install -d -m 750 "$(dirname "$snippet")"; else install -d -m 750 -g caddy "$(dirname "$snippet")"; fi
    (umask 027; MEETING_HINT_CONFIG=$conf python3 -I "$opt/meeting_hint.py" caddy > "$snippet")
    [ -n "$root" ] || chgrp caddy "$snippet"
    chmod 640 "$snippet"
    reload || { rm -f "$snippet"; echo "Caddy did not take the path; the file is taken back, run off to be sure Caddy forgot it" >&2; exit 1; }
    echo "the path is open";;
  hint) shift; hint "$@";;
  off) off;;
  remove)
    off
    rm -rf "$opt" "$conf" "$units"/meeting-hint.{service,socket} "$state" "$caddy/meeting-hint"
    systemctl daemon-reload
    [ -n "$root" ] || ! id $user >/dev/null 2>&1 || userdel $user
    echo "removed; take the import line out of the Caddyfile and delete the application on the portal";;
  *) sed -n '2,15p' "$0"; exit 64;;
esac
