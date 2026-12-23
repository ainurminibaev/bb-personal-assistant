---
name: google-workspace
description: Google Drive, Docs and Sheets of the agent's own account — a file given by a link, a refusal of access; and what to do when Google is not connected (needs_setup, needs_login or error).
---

# Google Drive, Docs and Sheets

This is **your own** Google account, not a person's. The tools describe themselves; here is only what they do not say.

- **There is a link — open the file by the ID in it** (`…/d/<ID>/…`, `?id=<ID>`), without a search first: a file open to
  «всем, у кого есть ссылка» is not in the search or in the lists. An empty list does not mean «нет доступа».
- **«Нет доступа» — only after Google refused to open that ID** (403, or 404: it answers so for a closed file too). Say it with
  the whole action: «Откройте доступ адресу <your address, the tools' `user_google_email`>, роль „Редактор“»; then open the ID again.
- **Changed a file given by a link — call `get_drive_shareable_link` for it once.** «Anyone with the link (writer)» — add to the
  same answer: «Файл может править любой, у кого есть ссылка». Do not change who has access unless the owner asked for it.
- **No Google tools, or `needs_setup`, `needs_login`, `error`** — first read [login.md](login.md) next to this file: a file open by
  link is read without a login (do not answer from memory), and the exact words of the request to connect Google are there.
