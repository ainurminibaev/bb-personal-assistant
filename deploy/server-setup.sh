#!/bin/bash
# Prepare a Linux server (Ubuntu 24.04) for one digital employee: its own system user, private folders,
# Node, BB and the agent CLI in the user's runtime, and a systemd service for BB on localhost.
# Run as root. Re-running is safe: existing users, folders and runtimes are kept.
#
#   deploy/server-setup.sh <user> <port> [bb-version] [agent-package]
#   deploy/server-setup.sh helper 38886 0.50.1 @openai/codex
#   OPENAI_KEY_FROM=<file|-> TELEGRAM_APP=<file> deploy/server-setup.sh ...   with the keys of the shared services (С134)
# A second employee on the same server: its own user and a free port pair (<port> for the server, <port>+1 for BB's
# host daemon — the default 38887 belongs to the first BB). System packages are installed only when missing.
#
# Then, as <user>: run setup.py from the assistant release with --kind employee (see README).
set -euo pipefail
(( EUID == 0 )) || { echo "Run as root." >&2; exit 1; }
USER_NAME=${1:?user}; PORT=${2:?port}; BB_VERSION=${3:-latest}; AGENT=${4:-@openai/codex}
[[ $USER_NAME =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] || { echo "Invalid BB user." >&2; exit 1; }
[[ $PORT =~ ^[1-9][0-9]{3,4}$ ]] && (( PORT >= 1024 && PORT <= 65534 )) || {
  echo "BB server port must be in 1024..65534 (host daemon uses port + 1)." >&2; exit 1;
}
DEPLOY_DIR=$(dirname -- "${BASH_SOURCE[0]}")
BB_ISOLATION=$DEPLOY_DIR/bb-isolation.sh
NODE_VERSION=${NODE_VERSION:-24.22.3}
HOME_DIR=/var/lib/$USER_NAME
RUNTIME=$HOME_DIR/runtime
DATA=$HOME_DIR/.bb-$USER_NAME

id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$HOME_DIR" --create-home --shell /usr/sbin/nologin "$USER_NAME"
BB_UID=$(id -u "$USER_NAME")
(( BB_UID != 0 )) || { echo "Use a dedicated non-root BB user." >&2; exit 1; }
install -d -m 0750 -o "$USER_NAME" -g "$USER_NAME" "$HOME_DIR" "$HOME_DIR/workspace"
install -d -m 0700 -o "$USER_NAME" -g "$USER_NAME" "$DATA" "$HOME_DIR/.secrets" "$HOME_DIR/telegram-inbox"
install -d -m 0755 -o "$USER_NAME" -g "$USER_NAME" "$RUNTIME" "$RUNTIME/tools"
# С114: fingerprints of the employees' model logins (8 hex of a hash of the account ID, never a token), one file per
# employee written by its own account. Sticky folder: nobody removes or replaces another's file; a reader trusts a file
# only when its owner is the account of the same name.
install -d -m 1777 -o root -g root /var/lib/vallis-agents /var/lib/vallis-agents/login-prints
chmod 0755 /var/lib/vallis-agents
# Only what is missing; age comes with the credentials store from its pinned release (tools.yml), not from the system.
need=(); for pkg in git python3 python3-venv python3-yaml bubblewrap curl xz-utils sudo ca-certificates nftables; do
  dpkg -s "$pkg" >/dev/null 2>&1 || need+=("$pkg"); done
if [ ${#need[@]} -gt 0 ]; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-upgrade "${need[@]}" >/dev/null
fi

bash "$BB_ISOLATION" install "$USER_NAME" "$PORT"

if [ ! -x "$RUNTIME/node/bin/node" ]; then
  tmp=$(mktemp -d)
  curl -fsSL "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz" -o "$tmp/node.tar.xz"
  install -d -o "$USER_NAME" -g "$USER_NAME" "$RUNTIME/node"
  tar -xJf "$tmp/node.tar.xz" -C "$RUNTIME/node" --strip-components=1
  chown -R "$USER_NAME:$USER_NAME" "$RUNTIME/node"; rm -rf "$tmp"
fi
sudo -u "$USER_NAME" env HOME="$HOME_DIR" PATH="$RUNTIME/node/bin:/usr/bin:/bin" \
  npm install --prefix "$RUNTIME/tools" --no-audit --no-fund "bb-app@$BB_VERSION" "$AGENT" >/dev/null

BB_UNIT=/etc/systemd/system/$USER_NAME-bb.service
cat > "$BB_UNIT" <<UNIT
[Unit]
Description=BB of the digital employee $USER_NAME
After=network-online.target nftables.service
Wants=network-online.target

[Service]
User=$USER_NAME
Group=$USER_NAME
WorkingDirectory=$HOME_DIR
Environment=HOME=$HOME_DIR
Environment=BB_SERVER_URL=http://127.0.0.1:$PORT
Environment=BB_HOST_DAEMON_PORT=$((PORT + 1))
Environment=PATH=$RUNTIME/node/bin:$RUNTIME/tools/node_modules/.bin:/usr/local/bin:/usr/bin:/bin
ExecStartPre=+/etc/vallis-bb-isolation/$BB_UID-activate activate $BB_UID
ExecStart=$RUNTIME/tools/node_modules/.bin/bb-app --bundled --no-in-app-updates --data-dir $DATA --server-bind-host 127.0.0.1 --server-port $PORT --host-daemon-port $((PORT + 1))
UMask=0077
NoNewPrivileges=yes
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
# BB 0.52+ probes the shell from this service environment; keep the account nologin.
mkdir -p -m 0755 -- "$BB_UNIT.d"
install -o root -g root -m 0644 -- "$DEPLOY_DIR/bb-service-shell.conf" "$BB_UNIT.d/95-vallis-bb-service-shell.conf"
systemctl daemon-reload
systemctl enable --now "$USER_NAME-bb.service"
echo "BB of $USER_NAME runs on 127.0.0.1:$PORT. Data: $DATA. Received files: $HOME_DIR/telegram-inbox."
# С134: the services every installation of the server must have (PDF, speech, quick decisions, the local Bot API, the
# user manager for the browsers), put now; a missing key is a loud list at the end, not a silent skip. The keys come
# from the organization's server where they already are: OPENAI_KEY_FROM=<file|->, TELEGRAM_APP=<file> (never printed).
modules=0
python3 "$DEPLOY_DIR/../setup.py" server-modules --account "$USER_NAME" \
  ${OPENAI_KEY_FROM:+--openai-key-from "$OPENAI_KEY_FROM"} ${TELEGRAM_APP:+--telegram-app "$TELEGRAM_APP"} || modules=$?
echo "Next, as $USER_NAME: log the agent in, then run setup.py --kind employee --workspace $HOME_DIR/workspace/<name> --inbox $HOME_DIR/telegram-inbox"
exit "$modules"
