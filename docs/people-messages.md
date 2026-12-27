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
  owner's side — any thread. The plugin's background service `people-watch` looks at each live subscription every
  30 s; a batch closes after 25 s of silence (at most 3 minutes) and the thread gets one message
  (`queue-if-active`). Messages written from the connected account itself never wake it. The deadline is required
  (≤ 24 hours, owner 20.12). At the end the thread gets one message — the subscription ended, with or
  without an answer, and the ready command to subscribe again after what it already saw (a thread not bound to
  Telegram is told to ask the conversation that subscribed it); the thread decides. An archived thread, a closed chat or a revoked binding ends the subscription.

- **Which dialogue** (`notHere`): Telegram numbers private messages for each account by itself, so where message
  `--after` was sent is asked from the bridge's record (`sentByBot`: only «the bot sent it», whether its answer comes to this conversation and until when it is awaited, no text), and
  a number that is not the bot's must be in the owner's dialogue; otherwise the subscription is refused with the reason. The bot's private chats are not
  read (the bridge does not give them to other conversations): a question the bot sends takes `send --ask`, and the answer starts a turn of the asking conversation. Needs bridge 0.9.117.

## One connection per account, events instead of polling Telegram

Reading the owner's account every 30 s with a new connection each time would push it towards Telegram's limits.
So the «Мой Telegram» service (`telegram-account/service`) works like this:

- **One connection per account for the whole service** (`shared_clients.py`): every operation — reading, sending,
  subscriptions — leases the account's one client; it connects only when nobody holds it and disconnects when
  the last lease ends and no subscription pins it. New logins (the setup wizard) stay separate.
- **Subscriptions by events** (`watch_hub.py`, action `watch_poll`): while a chat is watched, the account's
  connection stays open and Telegram pushes new messages to it (Telethon `NewMessage`). `watch_poll` answers from
  memory — the plugin's look every 30 s sends nothing to Telegram. Requests go out only to fill the gap when a chat
  starts being watched or the connection opened again (last 50 messages), and once per 5 minutes per chat to
  reconcile (last 20). A chat nobody looked at for 10 minutes stops being watched; an account with no watched chats
  gives its connection back.
- **FLOOD_WAIT** (`FloodGuard` in `client_adapter.py`): Telethon never sleeps and retries on its own
  (`flood_sleep_threshold=0`). Each wait is written to the audit log once (`outcome: flood_wait`, `reason: <n>s`);
  until it passes no request of that account goes to Telegram — operations answer `flood_wait` with
  `retry_after`, the hub answers from memory and does not reconnect, subscriptions keep waiting without counting
  it as a failure.
- **A failed look is not the end.** No answer from the bridge or the service (a restart, a busy server, a plugin not
  loaded yet) says nothing about the conversation: nothing is read without the bridge's caller, the look is repeated
  after 5, 10, 20… up to 60 seconds, and a message written meanwhile comes after it. Longer than 10 minutes — one message
  to the subscribed thread and to the conversation that subscribed it. A subscription ends on a clear refusal (the chat
  closed, the account disconnected), on the term, or when the bridge keeps answering for 5 minutes that the conversation
  is not bound to Telegram; the end is repeated until it is told. The reason of every trouble is in the plugin's log.
- **What it costs** (stand, 19.12, real account, two subscriptions for an hour): one connection for the whole
  hour, about 80 requests — a reconcile is one or two history requests in Telethon plus the chat's entity, and a
  few update requests Telethon makes itself. The chat's entity is now kept for an hour (`ENTITY_TTL`): after that,
  20 minutes with the same two subscriptions took 30 requests including the start, about 55 an hour.

`read_history` and `watch_poll` mark each message `own` when it was written from the connected account.

The owner's assistant that reads Telegram with its own scripts gets subscriptions once the owner's account is connected to
«Мой Telegram»: a script started per read would open a new connection every time — exactly what is avoided here.

Design and acceptance: ai_agents `docs/tasks/people-messages.md`.
