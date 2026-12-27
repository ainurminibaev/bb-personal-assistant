#!/bin/bash
# The update executor (observation mode, сдача 2) and, with --mailbox, the organization's mailbox. Run as root.
#
#   deploy/updates/install.sh                  the code in /opt/vallis-updates, the command vallis-updates, the units;
#                                              the timer is NOT started (Р-Д: observation is switched on per installation)
#   deploy/updates/install.sh --enable         also start the executor's timer (after the coordinator's word)
#   deploy/updates/install.sh --mailbox        also the mailbox service on 127.0.0.1:38700 (the center's server)
#   deploy/updates/install.sh --remove         stop and remove units, code and command; state and profiles stay
#
# Profiles of installations and the server file are written by `vallis-updates profile` / `vallis-updates server`.
# The executor reads and reports. It changes one line, context-mode, and only where the profile says "mode": "auto".
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")/../.." && pwd)
OPT=/opt/vallis-updates
BIN=/usr/local/bin/vallis-updates
UNITS=/etc/systemd/system
ENABLE=0; MAILBOX=0; REMOVE=0
for arg in "$@"; do
  case "$arg" in
    --enable) ENABLE=1 ;; --mailbox) MAILBOX=1 ;; --remove) REMOVE=1 ;;
    *) echo "unknown argument $arg" >&2; exit 2 ;;
  esac
done

if [ $REMOVE = 1 ]; then
  for unit in vallis-updates.timer vallis-updates.service vallis-updates-mailbox.service \
              vallis-updates-daily.timer vallis-updates-daily.service vallis-updates-recover.service; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    rm -f "$UNITS/$unit"
  done
  systemctl daemon-reload
  rm -rf "$OPT" "$BIN"
  echo "removed: units, $OPT, $BIN (state in /var/lib/vallis-updates* and /etc/vallis/updates kept)"
  exit 0
fi

python3 -c 'import yaml' 2>/dev/null || { echo "python3-yaml is needed" >&2; exit 1; }
command -v ssh-keygen >/dev/null || { echo "ssh-keygen (openssh-client) is needed" >&2; exit 1; }
new=$(mktemp -d "$OPT.new.XXXXXX")
cp -r "$HERE/updates" "$new/updates"
cp "$HERE/tools.py" "$HERE/tools.yml" "$HERE/organization.py" "$HERE/web_reading.py" "$new/"
mkdir -p "$new/deploy" && cp -r "$HERE/deploy/." "$new/deploy/"
find "$new" -name __pycache__ -prune -exec rm -rf {} +
git -C "$HERE" rev-parse --short=12 HEAD > "$new/REVISION" 2>/dev/null || cp "$HERE/REVISION" "$new/REVISION" 2>/dev/null \
  || echo unknown > "$new/REVISION"   # from an archive: the sender writes REVISION next to the code
chmod -R go-w "$new"; chmod 755 "$new"
rm -rf "$OPT.old"; [ -d "$OPT" ] && mv "$OPT" "$OPT.old"
mv "$new" "$OPT"; rm -rf "$OPT.old"
cat > "$BIN" <<'EOF'
#!/bin/sh
cd /opt/vallis-updates && exec env PYTHONPATH=/opt/vallis-updates PYTHONDONTWRITEBYTECODE=1 python3 -m updates "$@"
EOF
chmod 755 "$BIN"
install -d -m 750 /etc/vallis/updates /var/lib/vallis-updates

cat > "$UNITS/vallis-updates.service" <<'EOF'
[Unit]
Description=Vallis update executor (reads and reports; updates context-mode where switched on)
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/vallis-updates observe
ExecStopPost=/bin/systemctl start --no-block vallis-updates-recover.service
Nice=15
IOSchedulingClass=idle
CPUQuota=25%
MemoryMax=700M
TimeoutStartSec=20min
EOF
cat > "$UNITS/vallis-updates-recover.service" <<'EOF'
[Unit]
Description=Vallis update executor: finish or undo a change the server's restart broke off
After=network-online.target
ConditionPathExistsGlob=/var/lib/vallis-updates/context-mode-*.json

[Service]
Type=oneshot
ExecStart=/usr/local/bin/vallis-updates recover
TimeoutStartSec=10min
Restart=on-failure
RestartSec=60

[Install]
WantedBy=multi-user.target
EOF
cat > "$UNITS/vallis-updates.timer" <<'EOF'
[Unit]
Description=Vallis update executor every 3 hours

[Timer]
OnCalendar=*-*-* 00/3:20:00
RandomizedDelaySec=20min
Persistent=true

[Install]
WantedBy=timers.target
EOF
if [ $MAILBOX = 1 ]; then
  cat > "$UNITS/vallis-updates-mailbox.service" <<'EOF'
[Unit]
Description=Vallis updates: the organization's mailbox (reports, list of installations, policy)
After=network.target

[Service]
DynamicUser=yes
StateDirectory=vallis-updates-mailbox
StateDirectoryMode=0700
ExecStart=/usr/local/bin/vallis-updates mailbox serve --db /var/lib/vallis-updates-mailbox/mailbox.db --listen 127.0.0.1:38700
Restart=on-failure
Nice=10
MemoryMax=200M
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF
  # The daily line to the administrator: the command that delivers it is the administrator's (one line, no values).
  cat > "$UNITS/vallis-updates-daily.service" <<'EOF'
[Unit]
Description=Vallis updates: the daily line of the summary to the administrator
ConditionPathExists=/etc/vallis/updates/daily.command

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'exec /usr/local/bin/vallis-updates daily --db /var/lib/vallis-updates-mailbox/mailbox.db -- $(cat /etc/vallis/updates/daily.command)'
Nice=15
EOF
  cat > "$UNITS/vallis-updates-daily.timer" <<'EOF'
[Unit]
Description=Vallis updates: daily line at 06:00 UTC

[Timer]
OnCalendar=*-*-* 06:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
fi
systemctl daemon-reload
systemctl enable vallis-updates-recover.service >/dev/null 2>&1
if [ $MAILBOX = 1 ]; then
  systemctl enable --now vallis-updates-mailbox.service >/dev/null
  systemctl enable vallis-updates-daily.timer >/dev/null
  systemctl start vallis-updates-daily.timer
fi
if [ $ENABLE = 1 ]; then
  systemctl enable --now vallis-updates.timer >/dev/null
fi
echo "vallis-updates $(cat $OPT/REVISION) installed; executor timer: $(systemctl is-enabled vallis-updates.timer 2>/dev/null || echo disabled)"
