---
name: agent-mail
description: Read the agent's own mail (`vallis-browser mail`), use a code or a link from a letter, or get the agent its own mailbox to register in an external system. Use when asked what came to your mail and when a task needs an address of the agent itself, not a person's.
---

# The agent's own mail

Use a mailbox of your own only when the task needs one: a registration in an external system, a confirmation code,
a service that writes to the agent. Do not create mailboxes in advance or "just in case", and do not use a person's
address for this.

**What is in your mail: `vallis-browser mail`** — no key, no API call, in every conversation where your working tools are on.
The rest of this page is about getting a mailbox. No mailbox yet (the command says so) — in a guest conversation tell the
owner, in the owner's conversation set one up as below.

## The key of the mail service

The platform works with AgentMail (API documentation: https://docs.agentmail.to). The key belongs to this
installation (see «Your own organization» below), never a value in a repository or in a chat:

- the credentials store, when `vallis-secret` is installed: `vallis-secret list` shows `AGENTMAIL_API_KEY`;
  call the API through `vallis-secret run AGENTMAIL_API_KEY -- <command>` (secrets-store skill), or
- the `AGENTMAIL_API_KEY` variable of the environment you run in, or
- the file `~/.secrets/agentmail.key` of your installation (a closed folder, mode 700, file 600).

## Your own organization

Every installation has its own organization of the mail service, with its own key — never a key of another
installation, of another agent or of the organization's administrator (the owner's decision, 21.12). No key yet —
register your own organization yourself, without a person:

1. Sign up once: `POST https://api.agentmail.to/v0/agent/sign-up` with `{"username": "<your name>-<purpose>",
   "source": "vallis-platform"}` (no key needed). The answer has `organization_id`, `inbox_id` and `api_key`; the key is
   shown only once.
2. Put the key straight into the store, never on the screen: pipe it to
   `vallis-secret put AGENTMAIL_API_KEY --stdin --source agent --what "AgentMail: key of my own organization (inbox <address>)"`.
   Without the store — `~/.secrets/agentmail.key` (folder 700, file 600).
3. Write the address, `inbox_id` and `organization_id` (not the key) into `~/.secrets/accounts/agentmail.json`.
4. Check: `vallis-secret run AGENTMAIL_API_KEY -- <a call of GET /v0/inboxes>` lists your inbox.

The address is taken (the answer says so) — add a short suffix to `username`. Without a person's address the inbox
receives mail (codes, links) but sends only after a person is attached (`POST /v0/agent/human`) — ask the owner
before giving any person's address. One organization and one mailbox are enough; do not sign up again: a new
sign-up without a person's address makes another organization, and a lost key cannot be recovered.

## Create a mailbox and read mail

**Reading, codes and links — `vallis-browser mail`** where the browser is installed (persistent-browser skill): it lists and
says who wrote, about what and the sites of the links (the text is not shown), and the browser itself types the code
(`fill REF --mail-code <id> --site <host>`) or opens the link (`open --mail <id> --link N`). In a group or another
person's chat this is the only way to the mailbox. A code is never said in a chat; the owner gets one as below.

Work with the service API directly by its documentation: create an inbox with a clear username (the agent's name
and the purpose), then list the inbox messages and read the one you wait for. Poll calmly (every 10–20 seconds,
a few minutes at most) and stop when the letter has come. Take only what the task needs from it: the code or the link.

The owner asks for a confirmation code from your mailbox (he is registering you somewhere): run
`bb personal-assistant code-to-owner --from <service>` — the code goes only to his private chat, you never see it.
The code is not read unambiguously → do not ask him to request a new code: ask him with one button whether to send
him the whole letter, and on his yes run the same command with `--whole`.

## Where the new login goes

- With the credentials store: every password you create is made and kept by
  `vallis-secret put <SERVICE>_PASSWORD --generate --what "<service>: login <address>, for <purpose>"`; the mailbox
  address and login go into `--what`, they are not secrets.
- Without it: the address and every password go to `~/.secrets/accounts/<service>.json` (folder 700, file 600):
  service, address, login, password, date, purpose.
- In your working notes write only that the account exists and where its login is stored — no values.

## Do not

- Do not show the key, passwords or codes in a chat, a thread title, a commit or a document; a code is used, not quoted.
- Do not create a second mailbox for the same purpose: check `vallis-secret list` (or `~/.secrets/accounts/`) first.
- Do not subscribe the mailbox to newsletters and do not use it to write to people on your own.
