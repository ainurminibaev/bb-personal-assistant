# Changelog

## 0.4.25

- Refresh an expired Telegram login QR code in the same wizard so the user can scan a new code without reopening the link.
- Record Telegram login wizard steps with a per-attempt identifier and fixed outcomes, without logging credentials or account details.

## 0.4.24

- Deliver live Vallis tools through BB's session MCP channel on supported Codex and Claude Code sessions, with the existing BB tool route as a fallback. Tool access is checked against the current conversation and its working-tools setting on each call.
- Keep native Codex guest tool approvals scoped to the guest platform tool namespace. Existing approval rules for other tools remain in effect.
- Set the shell for the employee BB service without enabling login for its service account.
- Let authorized loopback connections finish TCP teardown without granting other service users access to protected BB listeners.
