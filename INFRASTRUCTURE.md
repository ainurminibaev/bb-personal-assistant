# Platform infrastructure

## Deployed

This repository ships the platform; employee and assistant workspaces are separate BB installations.
This change prepares the My Telegram installer only; it does not deploy to any of them.

## Deploy

[My Telegram host setup](docs/install.md#my-telegram-assistant-and-employee): one service/socket pair and Caddy
HTTPS origin per BB Linux account. Existing single-instance deployments keep the legacy pair and paths.

## Access

Each socket is owned by its BB user (`0600`) and the service verifies the peer UID. A different locked system
user owns each private state directory (`0700`); root-owned credentials are passed into that service with
systemd `LoadCredential`. Keep the key and state together for recovery; see the installation guide for paths.

## Updated

2026-12-08
