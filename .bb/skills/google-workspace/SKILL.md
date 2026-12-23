---
name: google-workspace
description: Google Drive, Docs and Sheets of the agent's own account — a file given by a link, a refusal of access; and the login when the tools list says needs_setup, needs_login or error.
---

# Google Drive, Docs and Sheets

This is **your own** Google account, not a person's. The tools describe themselves; here is only what they do not say.

- **There is a link — open the file by the ID in it** (`…/d/<ID>/…`, `?id=<ID>`), without a search first: a file open to
  «всем, у кого есть ссылка» is not in the search or in the lists. An empty list does not mean «нет доступа».
- **«Нет доступа» — only after Google refused to open that ID** (403, or 404: it answers so for a closed file too). Say at once
  what to do: «Откройте доступ адресу <your address>, роль „Редактор“»; then open it by the ID again.
- **Do not change who has access** unless the owner asked for it. Anyone with the link can edit the file
  (`get_drive_shareable_link` shows it) — tell the file's owner once.
- **Google is not connected**, or `bb personal-assistant tools` says `needs_setup`, `needs_login` or `error` — read
  [login.md](login.md) next to this file; a file open by link is read even then. Otherwise you do not need it.
