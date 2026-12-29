# A hint in new Bitrix24 meetings

An assistant helps with a meeting only when it is among the invited. This service writes one short message into the chat of
every new meeting with two or more people and without the assistant: who it is and why to invite it. Off by default.

## How it works

A local application of the portal tells the service the number of a new meeting. With it comes a key of the person who made the
meeting, for an hour. With that key the service reads this meeting and sends the message:

- the meeting has a chat — a system message in it; no chat — a notice to its host;
- once for a meeting, its copies and a whole series; a sending that failed is not repeated;
- not sent: the assistant is invited already, one person, one day of a series, a meeting that is over.

## What it can and cannot do

The rights of the application are `calendar` and `im`. Within them the key can do all its person can, reading their messages
included, so the service is a program of its own:

| | |
|---|---|
| Methods at installation | `app.info`, `user.admin`, `event.get`, `event.bind` |
| Methods for a meeting | `calendar.event.getbyid`, `im.message.add`, `im.notify.system.add` |
| Where | only the portal named in the settings; redirects are not followed |
| The key | in the memory of one request; not on disk, not in the journal, not in errors |
| Kept | the mark by which the portal is recognised, the application's code, numbers of meetings already told |
| Journal | time, number of the meeting, outcome |
| Account | its own, without a login; the agent does not see its files, and it does not see the agent's |
| Where it listens | a socket in a folder of root, open to Caddy alone; no port. Of this server it reaches only the name resolver |
| Limits | 60 events a minute, 8 at once, 8 KB a request, 128 MB of memory |

A request counts as the portal's when its `application_token`, `member_id` and domain are the ones known since installation.
Everything else gets a refusal before anything is asked of the portal.

## Installation

1. Settings, no secrets in them: portal, address, the assistant's number on the portal, the text. They come from the
   organization's repository. Everybody in the meeting reads the text, people from outside too: nothing internal in it.

   ```json
   {"portal": "example.bitrix24.com", "url": "https://agents.example.com/meeting-hint/<random letters>",
    "agent_id": 77, "text": "…"}
   ```
2. `deploy/meeting-hint/install.sh install <settings.json>` — the account and the service; the address is still closed.
3. One line in the Caddy site of that address, before its other `handle` blocks: `import /etc/caddy/meeting-hint/*.caddy`.
4. Caddy is managed by root and by itself only. In the global block of the Caddyfile: `admin unix//run/caddy/admin.sock`; the folder
   by `systemctl edit caddy`: `[Service]`, `RuntimeDirectory=caddy`, `RuntimeDirectoryMode=0700`. Then `caddy validate` and
   `systemctl restart caddy` (a second without its sites; a reload is not enough this once). Going back: take both out, restart.
5. `install.sh open` — refuses while any other account of the server can manage Caddy. Then `install.sh hint open-install 15`: one request of installation is taken within 15 minutes.
6. An administrator of the portal makes a local application: "script only, no interface", rights `calendar` and `im`, the address
   of the settings both as the handler and as the path of the first installation.
7. `install.sh hint status` shows the code of the application; compare it with the portal's form, then `install.sh hint enable <code>`.
8. Try it on two meetings of your own: a single one and a series. Then one with a guest from outside, and see what a connected
   Google or Outlook calendar with many meetings ahead does: whether its owner gets a notice for each.

## Switching off

`install.sh off` — one command: the service is stopped, hints are disabled, the path is taken out of Caddy. If Caddy did not
reload, the command says so and ends with an error; nothing answers behind the path by then. Run it again: it reloads Caddy every time. `install.sh remove` also erases the
program, its account and all it kept. The application on the portal is deleted by an administrator.

`off` keeps what is known of the application: to come back — `systemctl enable --now meeting-hint.socket`, `install.sh open`,
`install.sh hint enable <code>`. Meetings made in between get no hint: the portal does not send an event twice.
