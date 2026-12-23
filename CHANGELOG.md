# Changelog

## Unreleased

- `case deliver` counts a duplicate within one term of the case's schedule: a daily report goes out every day without
  `--force`, a turn repeated within its term is still refused, after a restart too. The term is BB's own record of the run;
  a run by hand, a status of a long task and BB's quick repeat after a failure are not a new one. The refusals no longer advise `--force`, except when a sent message is known not to
  have arrived.

## 0.4.55

- `google-connect link --page`: a person signs the agent's Google account in and copies nothing. Google returns them to
  one public address of the platform, it passes the browser on to the agent's own server, and a one-time receiver there
  finishes the login. Off until the administrator sets it up — `deploy/google/return`.
- The google-workspace skill leads a sign-in through that page only: one link, nothing to copy, honest words about
  Google's warning, no second question to an owner who has said yes.
- The same skill: a file given by a link is opened by its ID — files open to «anyone with the link» are not in the search, and
  «no access» is said only after Google refused that ID, with what to do. Without a login such a file is read by its export.
- The same skill is split: the main file holds only what the tools do not say themselves (17 lines instead of 69); states and
  the login moved to `login.md` next to it, read only at `needs_setup`, `needs_login` or `error`. It gives the whole request in words:
  whose address gets which role, what the administrator turns on; a changed file that anyone with the link can edit is mentioned once.
- The owner's answer holds in all conversations of the agent: it is not asked again, and it goes word for word, with
  what the owner added later, to the conversation where the work is. A step that waits for a person is «Жду», not a failure
  (after a question with buttons — `ask-outcome --waiting`, needs the bridge that has it).
- `case close` cleans up by itself, also in a turn started by a subthread's outcome: it deletes the schedules recorded
  in the card and archives the status thread recorded there (`case set <id> --status-thread <thread>`), when this very
  conversation created them and they are named after the case (`<case id>: …`). Anything else is left alone and named
  with the reason, in the answer and in the card; closing again finishes what failed and changes nothing otherwise.
  A participant can have closed only a case they gave themselves, the owner any; the card says what was removed and at
  whose request. Needs the bridge with `turnPeople` (0.9.110): install the bridge first.
- Statuses of a long task are posted by a separate small thread: a schedule on a busy working subthread lost its due
  times until the end of the turn. Tasks under 30 minutes get neither the schedule nor the thread.
- A new installation gets Knowledge Base 0.3.x (the range was `^0.2.8`); installed ones are not touched.

## 0.4.54

- Schedules: the agent names the place once, right after creating a schedule, and the result of its runs goes there.
  Needs the Telegram bridge with places for schedules; with an older bridge naming a place is refused, and the agent
  removes the schedule and says so. How a run sends its result is described in one place: the bridge's skill and
  `bb telegram-projects send --help`. Schedules made before keep working as they did.
- Schedules whose place the owner named: the participant who asked for one can pause it; changing, deleting, resuming
  or running it stays with the owner, and the refusal says whom to ask. Needs the same bridge.
- Telegram account: a reply to a selected fragment carries that fragment in history, search and `watch read`
  (`reply_quote`), signed as the original message's words. Messages without a selection are unchanged.

## 0.4.53

- Agents ask for a platform connection the right way: the request goes to the platform's curator with the exact action
  from the tools list; «Yes / No» buttons are only for what the agent itself can do after «Yes». A module answered
  «no» or «later» now says who turns it on.
- Google: a login of a published application has no term — the outdated 7-day count is gone from the tools list and the
  skill (`max_age_days` stays available for an application in testing mode). `google-connect` answers `--help`, and
  the installer no longer reports a working copy as an error.
- `google-connect`: the returned address works once and only with the one-time key of its own link (PKCE); a login of
  another account or without all the permissions is refused and not saved; with the tool catalog on, both
  servers go there and Codex settings stay as they are. A cancelled consent keeps the link; no answer from Google is
  said in words.

## 0.4.52

- Updates: an installation removed from the mailbox no longer keeps its components "outside the list" in the
  summary.
- Updates: a server module that is a choice and not recommended (the VPN way out) is no discrepancy on a server that
  does not have it.
- Updates: the PDF reading programs the installer links on the account's PATH belong to the `pdf` line.
- Updates: `components-local.yml` is read next to the employee's description too, so the team can keep it in git.
- Guest conversations: a schedule that followed its conversation to another project can be managed with `--project` of
  the place where it is stored. The schedule's own conversation decides; a foreign, a neighbouring or a moved-away
  schedule stays out of reach.

## Knowledge Base 0.3.0

- Optional hybrid semantic search (`mode: "hybrid"`) via an external `me-search` daemon and GGUF embedding model,
  configured with `semantic` (off by default), `searchBinary` and `searchModel`. Topic and tag filters run before
  semantic scoring; each item appears once with a snippet from its best-scoring chunk; an empty query stays a
  newest-first list.
- `bb kb index` embeds all missing chunks in batches of 4 and garbage-collects stale vectors; items added with `kb_add`
  are embedded on the next search. Vectors and the Unix socket live in the plugin's own BB data folder (`bb.storage`),
  separate from the knowledge base repository.
- Any daemon failure, timeout, busy daemon or missing binary/model falls back silently to word-based search.

## 0.4.51

- `vallis-commitments` on the PATH hands the guide and the help to the plugin too, as it already did every other
  command: the agent's command and the plugin run the plugin's own copy, so an older copy the installer once put on
  the PATH (a plugin update does not touch it) never shows older words. With no BB or plugin the guide and the help
  are answered by the copy itself. The copy on the PATH has to be renewed once more to carry this.
- The daily run of commitments says which part is read: the chats only; the list of commitments is the agent's to
  change. «read only» in its first line made an agent take the list's folder for read-only and stop.
- С141: the owner's conversation comes from the bridge (`ownerConversation`, bridge 0.9.106+): after /new in the owner's
  private chat the new thread is the owner's for the agent's settings, the subscriptions, cases, traces and the
  commands, without changing the plugin's `threadId`. An older bridge, an error, no answer within 2 s or no paired
  chat — the setting, as before. Asked when needed and kept for 15 s; a silent bridge does not hold a command.

## 0.4.50

- The vendored name library (`deploy/vendor/pytrovich`, used by `vallis-commitments`) is plain files again, not
  executables: 0.4.49 shipped them with the executable bit, and the release check (`python3 -m updates check`) took
  each of them for a program without a line in `tools.yml` and refused the release.
- С139: a rule for every agent: schedules and reminders only through `bb automation`; Drive, Sheets, Calendar, mail and
  GitHub only through its own connections (`bb personal-assistant tools`), never through ChatGPT's built-in apps or
  claude.ai connectors (another account, past the server, Telegram and the conversation guard); no connection of its
  own — it says so and asks the owner.

## 0.4.49

- С92: the commitments digest reads at a glance (owner, 21.12).
  - The Telegram text: the title «Поручения · 21 декабря», the day in two or three lines, then only 🔴 overdue and
    🟡 today and tomorrow (at most 10), each part with its count. Every item is a block: «**1. Обновить прайс**», then
    «Дина Котова · до 18.12 · **просрочено на 3 дня** · [→ сообщение](…)», an empty line between items; «сегодня до
    12:00» and «завтра» instead of dates. The rest is one line, «⚪ Ещё N открытых — в PDF»; without vallis-pdf the
    whole list goes as text in the same blocks. One person in the chat — no names.
  - «для Анны Лебедевой»: the name is declined by the petrovich rules (pytrovich 0.2.1, MIT, vendored in
    `deploy/vendor`) only when the gender is known for sure; otherwise «→ Анна Лебедева».
  - The PDF uses a compact A5 list grouped by urgency. Each numbered task links to its message, with the people
    and short chat name underneath and the deadline on the right. Today's deadlines, overdue tasks, and changes
    stand out. The list ends with items closed or agreed that day.
  - `render --png PATH`: the picture for a group — the same parts as a table: № · who · what · due or how late.
- Numbers are short and every chat has its own: 1, 2, 3… in the order of the digest; a closed item gives its number
  back. «3 сделано» means number 3 of the last digest or list that chat got: `close 3 --in owner` (or a group's or a
  person's ID); `#12` names the record itself, which the daily run and `list` use. A person's `mine --done 3` reads
  the numbers of their own last list. `mine` and the reminders show the same blocks.
- `VALLIS_PDF` names the vallis-pdf command (tests, a non-standard install).

## 0.4.48

- One store per installation for commitments, case cards and traces. It is where the data already is: the coordinator
  project's folder of the settings for an installation that keeps them there, otherwise this plugin's own data folder,
  where a new installation starts. A store split between the two (the coordinator was bound by the installer after the
  first records went to the plugin's folder, so the later ones went to the coordinator's) is joined in the plugin's
  folder by itself, once: the missing cards and their index lines and the traces are moved there; of two lists of
  commitments the one with records stays; what was in the coordinator folder is kept beside it as
  `local/<name>.merged-<date>`. Before, the daily digest found no groups and `case show` did not find the earlier cases.

## 0.4.47

- С136: the installer collects what the agent can do for its introduction: `capabilities` of the tools.yml rows and the
  employee's `employees/<name>/capabilities.yml` (it may also say how the agent names itself) go into
  `presentation/capabilities.json` and `what-i-can-auto.pdf` in the employee's folder, both kept out of the
  organization's git. The bridge reads them from 0.9.103 on; an older bridge ignores them.
- С137: the guest guard lets a guest conversation post its outcome under the owner's answered question
  (`telegram-projects ask-outcome`, bridge 0.9.103).
- С140: «Мой Telegram» deletes the account's own messages in a named chat with its own tool `tg_account_delete`
  (`chat_id` + `message_ids`, for both sides). The service first checks that every id is in this very chat (in private
  chats and basic groups ids run across the whole account, so an id from another chat used to delete there) and is the
  account's own; otherwise nothing is deleted. Every answer names each id: `deleted_ids`, `not_found_ids`,
  `not_own_ids`, and `not_deleted_ids` when Telegram took fewer. `raw_call` `messages.DeleteMessages` without a chat
  now points to the tool.
- The completeness row of the VPN exit finds the installed exit by its xray (`/opt/vallis-vpn-egress/xray`): it read the
  node file (host:port) as the service's JSON state and showed a running exit as not installed.
- С139: the installer turns off Codex's built-in ChatGPT apps for the account (`[features] apps = false`, one marked
  line, also inside an existing `[features]` table) whatever the main provider: Codex signed in with ChatGPT offered the
  agent scheduled tasks in ChatGPT's cloud (past the server and Telegram) and the ChatGPT account's Gmail, Calendar,
  Drive, a terminal and a browser. Schedules go only through `bb automation`. A hand-set `apps` is left as it is;
  `setup.py codex-apps-off [--remove]` does it alone.

## 0.4.46

- С136: the chat's data access closes data in the guest guard. «Есть внешние: только этот чат» — the tool catalog,
  browser and knowledge base are closed in the group and its subthreads for everyone, the owner too; «Есть внешние:
  своим — всё» — in the group's conversation they open only when the bridge confirms that everyone writing in this
  turn has access. No value — as before. A guest conversation may send its own introduction (`telegram-projects intro`).
- С135: an employee whose folder lies inside the organization's copy works only in it. Its rules say to make a subthread or a schedule with `--environment <its folder>` (BB 0.52 opens one made without it in a copy of the repository's root, where the employee's rules and skills are not seen), and the installer turns on the bridge's `newThreadsInCheckout` (telegram-projects 0.9.101+) so that `/new` and a new group open there too.
- The installer started by the BB server also gets the server's address (`BB_SERVER_URL` from `BB_SERVER_PORT`): the server names only its port, and bb went to the default one — on a server shared by several installations that is another installation (refused by its isolation), so the list of tools was not checked again after an update there.
- The agent's own browser presses what a script makes clickable: the snapshot lists such blocks (a div or span
  with onclick, tabindex or the pointer cursor, short text) as `clickable` with a `[ref]`, and `vallis-browser click
  --text '<visible text>'` presses the visible thing with that text (a part of it, any case; `--exact` — the whole
  text), in any frame; several matches — the first, with a note.
- Server exit through a VPN subscription (`deploy/vpn-egress/install.sh`, row `vpn-egress`, precondition
  `vpn-subscription`): xray on the proxy port with the proxy's login, a live server of the subscription chosen every
  30 minutes (current one kept while it answers, countries in order of preference), the previous proxy as a reserve
  when the VPN server dies; the link only in the credentials store.

## 0.4.45

- Acceptance checks the bot's group privacy (row `bot_privacy`, from `bb telegram-projects check-rights --json`, one call shared with `group_rights`): privacy on fails loudly with the BotFather path (Group Privacy → Turn off, then re-add the bot to its groups); not known yet is «не проверено», not passed.
- The mailbox line no longer tells an unconfirmed organization that it needs confirmation: when the mailbox has mail received from someone else it says «работает; организация не подтверждена, письма снаружи приходят (последнее <дата>)» (`setting.received_url`), otherwise «организация не подтверждена; приём внешних писем не проверялся».
- `bb personal-assistant tools`, `accounts` and `acceptance` run the installer with the BB CLI folder the server names (`BB_CLI_DIR`, `BB_CLI`) on PATH: the BB server has no `bb` on its PATH, so after a plugin update the check failed silently and the list showed the report of the last manual run.

## 0.4.44

- The owner's own forum of topics (only he and bots in it, checked with his account and remembered for 10 minutes) reads his personal Telegram like his private chat: a topic there can read and subscribe to his personal chats (it was refused with `personal_dm_only`); later looks of such a subscription go with the rights of his own conversation. Groups with anybody else stay refused; sending from the personal account stays in his private chat.
- Subscriptions: the «Мой Telegram» service hands a message over at once — it holds the plugin's `watch_poll` (`wait_seconds`, up to 10 s) and answers on the Telegram event (was a look every 30 s). The thread is woken when the person has been quiet for a minute, and no later than two minutes from the first message of the series: one notice for the whole series (owner, 21.12). Further messages wait until the thread reads (`watch read`). The skill and the rule: the subscription is the main channel, a login code comes up to two minutes late (keep the entry page alive), a safety check, if any, is one and rare.

## 0.4.43

- `bb personal-assistant tools` shows the agent's own mailbox to the owner: «Своя почта: <address> — работает» (the address comes from the mail service when the key is accepted, `setting.address_from`); an organization not confirmed by a person says «принимает письма только от привязанного человека, нужно подтверждение организации» (`setting.verified_url`); or what is missing. A guest conversation does not see it.
- Speech service: a recording without speech (the microphone recorded silence) is reported as such. The router
  logs why every engine returned an empty text and the recording's level, does not start the local models for a
  silent recording after an empty Codex answer (~1 s instead of up to 30 s), and exits with code 3 and a message
  for the person; the BB speech service shows it («В записи тишина — микрофон не записал голос…») instead of
  `speech_service_failed`.

## 0.4.42

- Completeness (С134): «installed» now means «works». `setup.py completeness` and the acceptance take `tools status` like the installer's last pass, so a line that is there but fails its check (no key, a key the service refuses, a program that does not answer, a plugin not running) counts as missing; the report has the columns «стоит» and «работает» and shows the reason with the action. Without `tools status` it says only the presence was checked.
- agent-mail: every installation has its own organization of the mail service (the owner's decision, 21.12). The agent registers it itself (skill agent-mail, «Your own organization»: `POST /v0/agent/sign-up`, the key straight into its store); a key of another installation is never taken. The key is tried with one call of the service (`setting.probe_url`): refused → `needs_setup`, 429 → `error`; no key → the action says how the agent registers. The installation report carries a 16-hex mark of the own key (`setting.own`, never the key), and the summary shows two installations with one key as «не готовы: agent-mail: общий ключ с …».
- persistent-browser: `work_check` opens a page in its own tab `status-check`; the misleading note «браузер не запускается» (printed on success) is replaced.
- updates-executor: the line finds `/usr/local/bin/vallis-updates` (`check_commands`); `tools status` said «the service of the server is not installed» everywhere before.

## 0.4.41

- Subscriptions: the example moment in the `--until` refusal is built from the current time (a few hours ahead, in UTC) instead of a fixed date that had already passed; the usage line and the people-messages skill show the format instead.
- Tool catalog: the repository is public since 21.12 — the line installs it over https from `^0.4.1`, no read key; the `catalog-key` precondition is gone.
- My Telegram on a server where Telegram is closed: `deploy/telegram-local.sh egress --host-user vallis-tg-<instance>` sends the service account's TCP to public addresses through the same redsocks and proxy as the local Bot API (nat OUTPUT by process owner; loopback and private addresses stay direct); `--drop-host-user` undoes it.

## 0.4.40

- How an employee introduces itself in a new group (С113, Telegram Bridge 0.9.97 or later): setup writes `employees/<name>/presentation` into the bridge's `presentationDir` (only when it is empty). There the employee keeps `intro-work.md` («Рабочий чат», full), `intro-general.md` («Общий вид», short, without skills) and `what-i-can.pdf` (the «Что я умею» button under the working-chat introduction). The owner picks the mode in the card that approves the group; without a text the agent introduces itself in its own words. Format and limits — docs/organization.md, «Introduction in a new group».

## 0.4.39

- Completeness of an installation (С134), step 1: every line of `tools.yml` is `required`, `choice` (with the question an installation is asked once) or a `dependency`, and names its `preconditions` from the new catalog `preconditions.yml` (what, how to check, who provides it, where a default value lies). The release check refuses a line without a class, a choice without its question, an unknown or unused precondition and a Node pin below a line's `node_min`. Answers `yes / no / later` live in `modules:` of `organization.yml` and `employee.yml`; a required line cannot be «no» and waits «later» 7 days at most. The pinned Node is 24.22.3: context-mode 2.2.1 needs 24.15 or newer, so a new server got it without context-mode.
- Completeness of an installation (С134), step 2: the installer asks the open questions of the modules (`--ask`, or `setup.py questions` / `setup.py answer`), checks the preconditions of every expected line before any change (a new installation does not start: `УСТАНОВКА НЕ НАЧАТА` with the line, the reason and who fixes it) and every expected line at the end (`УСТАНОВКА НЕПОЛНАЯ`, exit code 3). `setup.py completeness` repeats the check; acceptance has the row «состав». `deploy/server-setup.sh` ends with `setup.py server-modules`: the shared services of the server for the new account, a loud list when a key is missing.

## 0.4.38

- «Мой Telegram»: `raw_call` (tool `tg_account_raw_call`) runs any Telegram method by name over the owner's own connection, for what the ordinary actions don't cover; the session stays inside the service. Owner's personal connection open to every chat (the installation's own session), from the owner's own conversation only (the installation's scripts included): a method may answer about chats it does not name, so per-chat rights cannot be kept for it. Reading methods go freely unless some chat is closed for reading; a method that changes something needs write in every chat it names, must name one, and is journaled. Sign-in/out, sessions and authorizations, account deletion, password/phone/e-mail changes, key and token export, takeout, push devices and money are refused. Chats are named by numeric id or "me", never as ready-made input peers. The answer is JSON (binary fields as their length, 512 KB at most); FLOOD_WAIT as for every action.
- Subscriptions to an answer last at most 24 hours (was 14 days). At the end the subscribed thread gets one message: the subscription ended, whether an answer came, and the ready command to subscribe again after the messages already seen (a thread not bound to Telegram is told to ask the conversation that subscribed it); the thread decides itself.
- «Мой Telegram»: when Telegram's own servers fail for a while (RPC_CALL_FAIL and other server errors, or Telethon giving up after its retries), an action answers `telegram_unavailable` — try again in a few minutes — instead of an internal error of the service.
- Tests no longer see what the host has installed: the «Мой Telegram» binding folder is read from `VALLIS_TG_CLIENT_DIR` (default `/etc/vallis-integrations-clients`), and every JS test file first points it at an empty folder and drops the installed `vallis-secret`/`vallis-commitments` from its PATH; on a server with a connected account the suite passes as root.

## 0.4.37

- A server where Telegram and OpenAI are closed (it reaches them only through the organization's HTTP proxy): the local Telegram Bot API gets `telegram-local.sh install --egress-proxy FILE` and `egress --proxy FILE | --off`. telegram-bot-api has no proxy setting for MTProto, so its container runs in a docker network of its own and its TCP to public addresses goes through redsocks (Ubuntu package) and the proxy (unit `vallis-telegram-api-egress`); the proxy file stays root-only and is never printed. The quick decision service gets `deploy/decide/install.sh --proxy-env FILE|none` (a drop-in with HTTPS_PROXY).
- PDF installs on Ubuntu 26.04 too: the installer accepts CPython 3.14 alongside 3.12, with pinned cp314 wheels for brotli, cffi, fonttools and Pillow.

## 0.4.36

- Speech service: long voice notes from the BB microphone (up to 25 MB, ~26 min) within BB's 70-second limit. The router
  sends a recording longer than 10 minutes to the Codex cloud in ~5-minute pieces in parallel (the cloud refuses
  ~30 minutes as a whole): 29 minutes in ~20 s. An expired Codex access key is not used. The Russian model decodes
  once into 16-bit samples, language ID reads only the first 20 s, 3 threads on 4+ cores, memory limit 1.2 GB
  (25 min peaked at 0.6 GB; before, the 1 GB limit was hit and decoding slowed down tenfold): 8 min locally in ~40 s
  instead of ~90 s. The same audio sent again joins the running recognition or gets the finished text from memory
  (15 min), so a retry after a BB timeout never starts over.

## 0.4.35

- «Мой Telegram» under Telegram's limits (an account with hundreds of chats): a FLOOD_WAIT stops only the kind of request Telegram limited; a wait up to 60 s is waited out once and the request goes again (as Telethon itself did), a longer one is refused at once. One dialog list per account (10 minutes) serves chat search, chats known only by id and the reactions pass; while Telegram asks to wait, the previous list is given. The reactions pass paces its requests, stops after 10 minutes and says so, and does not load the list a second time.
- BB isolation: a loopback RST the kernel sends for a closed client socket (no socket owner) now reaches the BB service; before, the service kept a stale flow and a later connect from the same client port hung until its timeout.

## 0.4.34

- «Мой Telegram»: forum topics (list_topics, the reactions clean-up) work on the pinned Telethon 1.46, where the requests moved from channels.* to messages.*; an internal error names its place in the service journal.
- My Telegram for an installation that already has a Telegram session: `setup.py telegram-integration --no-sign-in --import-session <file> [--all-chats] [--allow-root-bb]` moves the session in on the same server (the file is renamed aside with mode 000; refused while any process holds it open) and `--give-back-session` returns it without logging out. The installation's own scripts call the service as the owner with `/usr/local/bin/vallis-tg-call` (`installation_owner` tells them whose session it is). An all-chats connection lists the account's dialogs, resolves a public @username not in the dialogs, and runs `reactions_cleanup` (unread reactions and mentions, moved from the assistant's script). Reading takes `after_id`, `before_id` and `from_me`; messages carry reply ids, buttons, reactions, album ids and attachment kind/duration; writing adds photo albums (`attachments`), `no_preview` for text, preview-only edits and `delete_messages` of the account's own messages. A chat known only by id loads the dialog list once (at most every 10 minutes) after a restart. An idle connection stays open 120 s (`VALLIS_TG_LINGER`) so call after call shares it.

## 0.4.33

- Network exit by country (С132), off by default: an installation may name its country and a fallback exit with an address of another country (`tools.py egress`, or `egress:` in organization.yml / employee.yml). `vallis-web` and `vallis-browser` open a site directly; when the site does not let the server in — a refusing HTTP status, a short block, captcha or VPN page, a dropped connection — they retry through the exit and say so on the page. Without an exit they say plainly that the site did not let them in. Other sites stay direct; `vallis-browser` sends only the refusing site through the exit (a small local proxy in front of its Chromium; the headless browser ignores proxy auto-config) and remembers it for a week. Without the setting nothing changes. How to reach an exit: docs/egress.md.

## 0.4.32

- Messages to people from any thread (С109): the `people-messages` skill for every conversation; the owner-contact line names the assistant's Telegram and how to use it; the assistant gives a style card without samples of the chat and remarks on another thread's draft instead of rewriting it. `tg_account_*` and `telegram-integration` carry the same basics.
- Subscriptions to an answer (С29): `bb personal-assistant watch add|list|cancel|read` and the background service `people-watch` — one message to the thread per batch of a person's answers, read with the creator's rights, a required deadline, no model turn per check. `read_history` of «Мой Telegram» marks messages written from the connected account (`own`). The «Мой Telegram» service keeps one connection per account for all operations, delivers new messages of watched chats by events (`watch_poll` answers from memory; Telegram is asked only to fill a gap and to reconcile every 5 minutes per chat) and waits out every FLOOD_WAIT, logged once, without repeating requests; a chat's entity is asked of Telegram once an hour instead of on every read. The subscription rule and the assistant's promise to subscribe appear only where «Мой Telegram» is connected ([docs/people-messages.md](docs/people-messages.md)).

## 0.4.31

- `deploy/agents/install-agent.sh update` brings a server's shared agents parts to the package version — the wrapper programs, the login units and the firewall — without touching agent accounts or their tools.
- The login units are written from `login.env` on every run. The file watch unit is written only when a login file is named; an earlier unit without `PathChanged` (systemd's `bad-setting`) is rewritten or removed. Without `LOGIN_REFRESH` the mode of the service already in place is kept.
- `setup.py tools install --only commitments` installs `vallis-commitments` into an existing installation.
- `tools install --only` into an employee's folder prints remarks about the organization's description (an unknown field, nobody leading shared chats) as notes instead of refusing, as the full setup does; problems of the tools lists still refuse. The passport's `avatar` is a known field.

## 0.4.30

- Add Design Studio to the general list: every assistant, employee and agent installation gets the `design-studio` plugin (one `design-studio` skill that routes design tasks over 15 pinned third-party design skills), tracking its own `design-studio/vX.Y.Z` tags in its public repository from `^0.1.0`. An installation that already has the plugin keeps it as is.

## 0.4.29

- Give every assistant and employee its own browser that keeps sign-ins, the `vallis-browser` command with the `persistent-browser` skill. A sign-in made once stays in the installation's profile on disk across conversations, BB restarts and platform updates; browser-session cookies are kept too.
- The browser starts for a task and stops after 120 seconds without commands, under the same memory ceiling as `vallis-web` and one browser per installation, so it uses no memory between tasks. Each conversation gets its own tab.
- Passwords go from the credentials store into the page without passing through the agent, only on the exact site, and are removed from the output. When a site signs the agent out, it signs in again from the store by itself; for a captcha or a second factor it asks a person.
- Guest conversations do not use the browser. Install into an existing installation with `setup.py tools install --only persistent-browser` after `web-reading-browsers`.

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
