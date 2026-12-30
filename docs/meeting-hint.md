# A hint in new Bitrix24 meetings

An assistant helps with a meeting only when it is among the invited. This service writes one short message into the chat of
every new meeting with two or more people and without the assistant: who it is and why to invite it. Off by default; then a trial on the meetings of people named one by one; for everyone only when the
settings say so in a word.

## How it works

A local application of the portal tells the service the number of a new meeting. With it comes a key of the person who made the
meeting, for an hour. With that key the service reads this meeting and sends the message:

- the meeting has a chat — a system message in it; no chat — a notice to its host, which begins with the name of the meeting and
  its start as the portal writes it, so that the host knows which one it is. The name is cut to 100 signs, and links and marks of the
  portal in it do not work; there is no link to the meeting, the portal does not give one. Into the chat the name is not written;
- once for a meeting, its copies and a whole series; a sending that failed is not repeated;
- not sent: the assistant is invited already, one person, one day of a series, a meeting that is over.

## Whose meetings

`hints_for` in the settings is required:

| | |
|---|---|
| `[3, 5]` | a trial: only meetings which these people of the portal both made and host |
| `"everyone"` | every new meeting |
| nothing, an empty list, a wrong number, a broken file | refused: not installed, not enabled; a running service sends nothing and says so in its journal |

In a trial a meeting of anybody else gets no hint, no notice, no line in the journal and no record. The event names its person
(`auth[user_id]`); one who is not of the list — nothing is asked of the portal with that person's key.

The documentation of the portal does not promise this field. An event without it is refused as well, and the journal says so once
after each start of the service. If the trial shows that the portal never names the person, `"trial_reads_unnamed": true` in the
settings lets the service read such a meeting, once, with the key of whoever made it, to see whether it is of the trial; one that is
not is left there without a trace. That is a reading of other people's meetings: the owner decides. Only `true` allows it; with
`"everyone"` the field means nothing.

The hint is written into the chat of the meeting, so everybody invited to a trial meeting sees it.

## What it can and cannot do

The rights of the application are `calendar` and `im`. Within them the key can do all its person can, reading their messages
included, so the service is a program of its own:

| | |
|---|---|
| Methods at installation | `app.info`, `user.admin`, `event.get`, `event.bind` |
| Methods for a meeting | `calendar.event.getbyid`, `im.message.add`, `im.notify.system.add` |
| Where | only the portal named in the settings; redirects are not followed |
| The key | in the memory of one request; not on disk, not in the journal, not in errors |
| Kept | the mark by which the portal is recognised, the application's code, numbers of meetings already told; never a name of a meeting |
| Journal | time, number of the meeting, outcome |
| Account | its own, without a login; the agent does not see its files, and it does not see the agent's |
| Where it listens | a socket in a folder of root, open to Caddy alone; no port. Of this server it reaches only the name resolver |
| Limits | 60 events a minute, 8 at once, 8 KB a request, 128 MB of memory |

A request counts as the portal's when its `application_token`, `member_id` and domain are the ones known since installation.
Everything else gets a refusal (403) before anything is asked of the portal. An event of the portal itself is answered 200 even when
there is nothing to do: the portal counts other answers as failures.

## Installation

1. Settings, no secrets in them: portal, address, the assistant's number on the portal, the text. They come from the
   organization's repository. Everybody in the meeting reads the text, people from outside too: nothing internal in it.

   ```json
   {"portal": "example.bitrix24.com", "url": "https://agents.example.com/meeting-hint/<random letters>",
    "agent_id": 77, "text": "…", "hints_for": [3, 5]}
   ```

   Start with a trial: in `hints_for` the numbers of those who will make the trial meetings.
2. `deploy/meeting-hint/install.sh install <settings.json>` — the account and the service; the address is still closed. The settings
   and later the path in Caddy hold the address, so they are readable to the service, to Caddy and to root alone.
3. One line in the Caddy site of that address, before its other `handle` blocks: `import /etc/caddy/meeting-hint/*.caddy`.
4. Caddy is managed by root and by itself only. In the global block of the Caddyfile: `admin unix//run/caddy/admin.sock`; the folder
   by `systemctl edit caddy`: `[Service]`, `RuntimeDirectory=caddy`, `RuntimeDirectoryMode=0700`. Then `caddy validate` and
   `systemctl restart caddy` (a second without its sites; a reload is not enough this once). Going back: take both out, restart.
5. `install.sh open` — refuses while any other account of the server can manage Caddy. Then `install.sh hint open-install 15`: one request of installation is taken within 15 minutes.
6. An administrator of the portal makes a local application: "script only, no interface", rights `calendar` and `im`, the address
   of the settings both as the handler and as the path of the first installation.
7. `install.sh hint status` shows the code of the application and the mode; compare the code with the portal's form and see that the
   mode is `trial: only the meetings of …; events that name nobody: refused` with the right numbers. Then `install.sh hint enable <code>`; it answers with the mode too.
8. The first trial meeting, made by a person of the list, and at once `journalctl -u meeting-hint`: does the portal name the person in
   its events? "The event does not name the person" — stop here and ask the owner; `trial_reads_unnamed` is not switched on without
   their word. `told_in_chat` or `told_host` — it does, go on. No line at all — the number in the list is not that person's, or another
   person hosts the meeting.
   Then a series, a meeting with a guest from outside, and what a connected Google or Outlook calendar with many meetings ahead does:
   whether its owner gets a notice for each. One hint for each meeting and series, none for a meeting of somebody not on the list.
   Invite nobody who should not see the hint.
   Before the hint is switched on for everyone each of these has been seen: a meeting with a chat, one without, a series, a guest from
   outside, a connected outside calendar.
9. For everyone, a decision of its own: in the settings `"hints_for": "everyone"`, then `install.sh install <settings.json>` again and
   `install.sh hint status` — the mode is `for everyone`. The address and the application stay as they are. Back to a trial the same way.

## Switching off

`install.sh off` — one command: the service is stopped, hints are disabled, the path is taken out of Caddy. If Caddy did not
reload, the command says so and ends with an error; nothing answers behind the path by then. Run it again: it reloads Caddy every time. `install.sh remove` also erases the
program, its account and all it kept. The application on the portal is deleted by an administrator.

`off` keeps what is known of the application: to come back — `systemctl enable --now meeting-hint.socket`, `install.sh open`,
`install.sh hint enable <code>`. Meetings made in between get no hint: the portal does not send an event twice.
