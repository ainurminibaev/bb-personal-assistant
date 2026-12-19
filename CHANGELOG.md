# Changelog

## 0.4.28

- Install pinned public-page browsers for assistants and employees: Scrapling as the main fallback and Obscura (plain and stealth) as the second one, run through the `vallis-web` command with one page at a time, a memory ceiling and a time limit.
- Add the `web-reading` skill: try normal page reading first, then Scrapling, then Obscura, and say plainly when no reader got the page.
- Add an explicit installer step that prepares a user manager for a Linux service account, refuses to run when the account has its own user units, and documents the rollback.

## 0.4.27

- Keep BB voice transcription Codex-first. With both local profiles and automatic language, identify bot audio first and use the multilingual model for Tatar and related matches.
- Log the caller mode and bot language-ID timing in the speech router.

## 0.4.26

- Save Telegram chat permission changes as they are made, without overwriting untouched chats or flags.
- Keep an active permissions page open beyond 15 minutes, with a one-hour limit from link issuance. If the page expires, confirm what was saved and explain how to open a new link.

## 0.4.25

- Refresh an expired Telegram login QR code in the same wizard so the user can scan a new code without reopening the link.
- Record Telegram login wizard steps with a per-attempt identifier and fixed outcomes, without logging credentials or account details.

## 0.4.24

- Deliver live Vallis tools through BB's session MCP channel on supported Codex and Claude Code sessions, with the existing BB tool route as a fallback. Tool access is checked against the current conversation and its working-tools setting on each call.
- Keep native Codex guest tool approvals scoped to the guest platform tool namespace. Existing approval rules for other tools remain in effect.
- Set the shell for the employee BB service without enabling login for its service account.
- Let authorized loopback connections finish TCP teardown without granting other service users access to protected BB listeners.
