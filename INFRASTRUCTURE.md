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

## Updated

2026-12-08
