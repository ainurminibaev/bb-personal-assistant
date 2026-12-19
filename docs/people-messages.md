# Messages to people and subscriptions to their answers (С109, С29)

A thread that knows the task writes the message itself; the assistant that knows how the owner writes gives the
style and the owner's rules and checks the draft with remarks, not with its own text. The answer comes back by a
subscription: one message to the thread per batch of answers, with no model turn per check.

- **Skill** `people-messages` — handed to every conversation of the installation. The line «Как связаться с
  владельцем» (`owner-contact.ts`) names the assistant's Telegram and the skill to every thread; the `tg_account_*`
  descriptions and the `telegram-integration` skill carry the same basics for «Мой Telegram».
- **Style card** — the chat style fields and the owner's rules, never samples or quotes of the chat: the asking
  thread has no right to read it.
- **Command** `bb personal-assistant watch add|list|cancel|read` (`watch.ts`, `watch-command.ts`): a subscription
  is made by a conversation allowed to read the chat and goes to that conversation, its subthread, or — from the
  owner's side — any thread. The plugin's background service `people-watch` reads each live subscription every
  30 s with the creator's rights; a batch closes after 25 s of silence (at most 3 minutes) and the thread gets one
  message (`queue-if-active`). Messages written from the connected account itself never wake it. The deadline is
  required (≤ 14 days); an archived thread, a closed chat or a revoked binding ends the subscription.

## Reading the chats

- **«Мой Telegram»** (default): `read_history` and `download_media` of the account service with the creator
  conversation's caller, resolved by the bridge on every read; per-chat `read`/`download` permissions apply.
  `read_history` marks each message `own` when it was written from the connected account.
- **The installation's own command** — plugin setting `watchReader`, an absolute path, for an installation that
  reads the owner's Telegram with its own tools. Only the owner's conversation and its subthreads may subscribe then.
  Contract (JSON on stdout, exit 0):

  ```text
  <watchReader> read --chat <id> [--topic <id>] --limit <n>
    → {"title": "...", "messages": [{"id": 1, "date": "ISO", "sender": "...", "text": "...", "own": false,
                                      "file": {"name": "...", "size": 1}}]}        newest first
    → {"error": {"code": "chat_access_denied", "message": "..."}}                  refusal
  <watchReader> download --chat <id> --message <id>
    → {"path": "/absolute/path"}  or  {"error": {"message": "..."}}
  ```

Design and acceptance: ai_agents `docs/tasks/people-messages.md`.
