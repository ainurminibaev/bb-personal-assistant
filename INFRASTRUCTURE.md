# Platform infrastructure

## Deployed

This repository ships the platform; employee and assistant workspaces are separate BB installations.
Changes to this repository do not deploy to those installations directly.

## Deploy

[My Telegram host setup](docs/install.md#my-telegram-assistant-and-employee): one service/socket pair and Caddy
HTTPS origin per BB Linux account. Existing single-instance deployments keep the legacy pair and paths.

## Access

[BB port isolation](docs/install.md#bb-port-isolation): each installed BB runs under its own non-root Linux
account. Root-managed nftables rules restrict inbound TCP/UDP connections to that service cgroup (including
dynamic ports) to the owning UID and root on loopback. The unit installs the rules before launch. The
service may still call shared services; no other firewall tables are modified.

Each socket is owned by its BB user (`0600`) and the service verifies the peer UID. A different locked system
user owns each private state directory (`0700`); root-owned credentials are passed into that service with
systemd `LoadCredential`. Keep the key and state together for recovery; see the installation guide for paths.

## Tools

Vallis MCP uses the personal-assistant plugin's local-auth BB HTTP route and is contributed to native Codex and Claude Code on BB 0.52.0+. The per-installation signing secret is in the plugin database; never include request headers or the secret in logs. Recover with the normal plugin data backup. For native Codex guest sessions, the setup installer owns a per-tool policy block in the BB account’s effective `CODEX_HOME/config.toml`; back it up with the account settings, not the plugin source. See [the release stand gate](docs/live-tools-release-check.md).

The optional public-page fallback installed by default for assistants and employees runs
from the BB user's versioned bundle, in a transient systemd service. Non-root accounts
need a user manager; the installer does not start or enable one. See
[the browser install and rollback](docs/tools.md#reading-public-pages-that-need-a-browser).

## Updated

2026-12-14
