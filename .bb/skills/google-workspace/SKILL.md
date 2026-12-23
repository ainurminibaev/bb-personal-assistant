---
name: google-workspace
description: Work with Google Drive, Docs and Sheets of the agent's own Google account through the google-workspace MCP, and get that account logged in when the tools list says needs_login — the login is a human step with the owner's yes.
---

# Google Drive, Docs and Sheets

The `google-workspace` MCP (workspace-mcp) gives you Drive, Docs and Sheets of **your own** Google account — not
a person's. Find files, read documents, read and edit sheets with its tools. Where things lie on the drive is
described in your spaces (`bb personal-assistant tools`, the space's description file).

## State

`bb personal-assistant tools` (or `python3 setup.py tools status`) shows the `google-workspace` line:

- `installed` — work.
- `needs_setup` — a program or the key of the organization's Google application is missing: ask the platform's curator
  (not named — the owner, for the curator) with the action the line gives; the administrator grants the key
  (`vallis-secret grant` / `receive`). A person's «yes» does not turn it on. Do not look for keys anywhere else.
- `needs_login` — your Google account is not logged in, or the login has expired: follow «Login» below.
  A login of a published application («In production») has no term. Only when the list itself names a term (the
  application is in testing mode, 7 days) ask to log in again before it stops.
- `error` — say the reason in one line; a revoked or expired login is logged in again the same way.

## Login (a human step)

Never log in on your own and never use a person's Google account. While the application is in testing mode,
your account must be on its list of test users (the owner adds it in the Google console, «Audience → Test users»);
otherwise Google refuses the login.

The person signs in through the return page: they open one link, log in **as you** and see «Готово». They copy nothing
and send nothing back; the answer of Google goes to your own server.

1. The owner's yes, once: «Нужен вход в мой Google-аккаунт <адрес>: доступ к его Диску, документам и таблицам, включая
   изменение и удаление. Разрешаете?» If the owner has already said yes — to you or in another conversation of
   yours — do not ask again.
2. Make the link in the owner's conversation (a guest conversation cannot: the login folder is closed there):
   `google-connect link --page --email <your address> --workspace <your project folder>`. It works once, for this
   account only, 24 hours. «no return page here» — ask the platform's curator to set it up; there is no other way for a person.
3. Send it to the person who holds your account's password — in a private chat, never in a group. Tell them: open
   it on a computer; log in as you, not as themselves; type the password only on accounts.google.com, you do not
   need it; tick all the boxes; the last page says «Готово», and if it opens slowly, refresh it.
   Be honest about Google's warning «Приложение не проверено»: the application belongs to the organization, Google has
   not checked it; who doubts asks the owner first. Do not talk anyone into it.
4. `google-connect status` (the owner's conversation) says what came of it: waiting, done, or why not. Refused or
   expired — a new link. Waiting for a person is «Жду <кого>», not a failure; do not remind.
5. Done — check with a list of files, and keep a copy of the login in your store: `vallis-secret import
   GOOGLE_WORKSPACE_LOGIN --file <the new file in ~/.secrets/google-workspace> --what "вход Google-аккаунта <адрес>"`.
   Do it after **every** login: where a login has a term, the tools list counts it from the date of this copy.

## Do not

- Do not show the login link in a group, and never show codes, keys or the login file's content.
- Do not share documents outside the organization or change sharing settings unless the owner asked for it.
- Do not log in a second account for the same purpose.
