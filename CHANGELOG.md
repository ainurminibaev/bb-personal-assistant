# Changelog

## 0.4.79

- In a turn where only colleague agents speak, a call of a connected tool that deletes something or gives access waits for a person: the
  guard tells the agent to ask one question and to do it after the "yes". It is judged by the tool's name and the call's own fields, a tool
  not seen before too; a name that says neither stays as it was. Ordinary changes go on without questions, a turn with a person in it is as
  before. In such a turn connected tools are called one at a time. Needs bridge 0.9.134; with an older one nothing changes.
- The passports' `tasks_from` tells the bridge which colleague agents are senior to the employee and which are junior; setup writes the
  lists last, the acceptance compares them. Before a return to an earlier version empty them: docs/updates.md.

## 0.4.78

- The text given when a case is closed is the whole answer people read: the command and the task-tracking skill say so. When the bridge warns that
  the turn's last message will not go out by itself, `case close`, `case deliver` and `case result` show that warning as their last line, with the
  command that sends the rest. Needs bridge 0.9.134 for the warning; with an older one the commands answer as before.
- The acceptance tells BB's restart after the guard was put by the name of BB's start, not by its time alone.
- `python3 tests/run.py` runs the whole set of tests side by side.

## 0.4.77

- Setup puts the conversation guard of every employee on its whole account, whichever way the employee was installed, and the acceptance asks
  for that. An employee that stands already: before this update run `python3 setup.py guest-guard --workspace <folder> --account`, then restart its BB.
- When conversations with guests began before the guard, setup and the acceptance say so and ask to restart BB.
- `--allow-guest-guard` no longer stops a first installation when Codex has not met the folder yet: setup goes on, the acceptance names what is left.
- The README steps for an employee can be followed in one pass, in both languages.

## 0.4.76

Needs bridge 0.9.133, the bridge first, the platform right after it, and Tool Catalog 0.4.3.

- A new personal assistant can be installed by the README alone: what needs the server's administrator, a key or another account no longer
  stops setup. It is listed at the end with what it gives and the command that adds it. Employees are checked in full as before.
- A new personal assistant answers its owner only, in the private chat. Other people, groups and other channels are closed; opening them comes in
  the next version. Installations that stand already keep their people and groups as they were.
- Setup asks its questions at the terminal by itself, says what to do next in its last lines, and names Node that only the terminal sees.
- When the folder is not empty, setup asks whether the assistant is new or carried over (`--first-install`, `--moved`). See docs/install.md.
- The acceptance of a new assistant also reads the settings of its conversation guard, for Claude Code and for Codex.
- Setup can be repeated after `/new` in the owner's private chat: it follows the conversation that leads the chat now.
- The README names every package a clean machine needs, and the command that allows the conversation guard in Codex.
- A new assistant's setup speaks plain Russian with `--language ru`. What the bot needs and what may be added are told apart, in setup and in
  `setup.py completeness`; each item says what really puts it there. Programs of a person's own Node (nvm) are seen.
- A new assistant starts on the agent its owner is signed in to. With a login in Claude Code alone it used to begin on Codex and stay silent.
- The acceptance looks at the login of the agent the assistant works on, and knows a Codex login by an API key. An assistant without an
  organization is no longer told to fill in an organization, and a new one is not asked about groups it does not have. What a new one may still
  add is listed, not a fault; what stands and does not work is one.

## 0.4.75

Needs bridge 0.9.131, the bridge first, the platform right after it, and Tool Catalog 0.4.3.

- A subscription to a person's answer (`watch`) wakes the way the task needs: at once as before, in a batch at most once in N minutes (`--every`), or
  by a named time (`--at`); `watch mode <id>` changes a living one, also from a group conversation for its own subscription.
- Looking up a period or what followed a decision reads the chat with `search-history --short`: fewer calls and shorter answers.
- The common rules say where the result of a turn goes when another thread began it: to the chat, and `NO_REPLY` when people do not need it.
- A request to confirm work already begun says what was asked, what is done, what is missing and what follows, without inner reasons. A senior agent
  entrusts a junior one that knows the data and has access to enter them itself, then checks the result.
- Copies made before an update no longer pile up: `setup.py update-copy make` before it, `accept` after it. The previous copy is removed only
  when the acceptance has no new red line; after a rollback `undone` removes the copy of the failed attempt. See docs/updates.md.

## 0.4.74

Needs bridge 0.9.129, the bridge first, the platform right after it, and Tool Catalog 0.4.3.

- A person asked in a group who answers there later with an ordinary message is noticed: once a day after the date the platform asks the
  bridge whether they wrote in that place, without a model, and wakes the conversation only when there is something to read. For it the
  question goes with `send --ask --whom` and its number stands on the case, `case set --waiting-ask`; a wait written without it is answered
  with a reminder. Where it cannot be seen, nobody is told that there is no answer. A question asked before this version is not looked for,
  and in a group an ordinary answer is seen only when the question named the person with `--whom`.
- The notice of a subscription, `watch`, begins with who wrote, how many new messages, when, and which notice of the day it is; `watch add
  --what` puts there what is awaited. The command and the number of the subscription are the last line; how long it lasts and how to end it
  only in the first notice. How often it comes has not changed.

## 0.4.73

Needs bridge 0.9.128, the bridge first, the platform right after it, and Tool Catalog 0.4.3. On edits of the rules after a rollback see
docs/install.md.

- «What are we waiting for?» about a case whose question has nothing to tell gets the same neutral sentence as «what is the status?», before the
  check and after it, also when a new check was asked for: the case keeps no words that say more, and `case set` and
  `case show` tell the agent what people may be told until an answer that may be passed on comes. The limit named in 0.4.72 is gone.
- An answer that came after «no answer yet» was reported goes out by `case deliver` without `--force`, once, when the card says that the wait is
  over.
- A subscription to a person's answer (`watch`) sees reactions: one notice for the series, named as a reaction, and `watch read` says who, which
  and under which message. One taken back, replaced or put before the subscription does not wake. For a
  reaction to a message the service has not seen yet the chat is read again, at most every 30 seconds; otherwise Telegram is asked nothing more.
- Looking up a decision in a long chat: the agent reads on after the message it found, asks for the replies to it, and says when a later message
  changed it.
- `case` and `trace` refuse a key they do not know instead of dropping it with its value; reading commands answer as before.
- With `assignmentEnds` off the rules no longer promise that the platform wakes a waiting case.
- The notice to the host of a meeting names the meeting and its start.
- The platform's repository may be called by either of two names: the installer and the updates take them for one source.
- README and CONTRIBUTING: the platform is called Vallis, and how to run the tests.

## 0.4.72

Needs bridge 0.9.127, the bridge first, the platform right after it, and Tool Catalog 0.4.3, as for 0.4.71. After an update of the plugin alone
run `setup.py tools install --only secrets-store`.

- At the term the agent knows what became of its question: answered, waiting, not delivered, or only a reaction; «no answer yet» is said when it
  is so, and a failure to look is named as such. Who asked not to pass the answer on, or not to say that they answered, is not given away:
  neither in the conversation that asked nor in the case, its journal and the traces.
- A reaction instead of an answer to a yes-or-no question: one short question to the same person, and where this conversation may not write to them, the one who gave the task is asked. A request that expects a result goes with `--ask` too, and the rule about it no longer depends on a connected Telegram account.
- The acceptance names a platform program (`vallis-secret` and others) whose file was left by another release; `setup.py tools install --only secrets-store` replaces it without the full setup, keys and stored values stay.
- Meeting hint: `hints_for` in its settings is required – a list of people for a trial, or "everyone"; `status` says which.
- No answer by the term is said once to whoever gave the task; the case stays open and waits in silence. A later answer is told to them, and the
  case is closed by whoever gave the task or by the daily review.
  A turn with no person's request in it, such as a check on a schedule, does not close a case that still waits for an answer.
  Known limit: in a chat where the agent answers only when mentioned, a late answer written as a plain message, neither a mention nor a reply to
  the agent, may be noticed only within a week.
  Known limit: when a person asked not to pass their answer on for now, the agent, asked directly about the case, may say that the answer is still
  awaited. It gives away neither the answer nor that it came.
- `case result` too is taken only in a turn begun after the platform asked for the result.
- With `assignmentEnds` off, closing a case does not wait for a question nobody asks.
- When many dates come at once, a date that has just come goes before those that have waited; the cap of wake-ups an hour stays.
- Two cases that wait for one person till one date in one conversation: the second check names the first, so that the agent compares the questions; one question gives one message, two questions are answered both.

## 0.4.71

Bridge 0.9.125 and Tool Catalog 0.4.3, as for 0.4.70.

- Cases kept from earlier versions: when the date of a wait comes, the check goes with the rights of those who led the case. The daily review
  writes the step and the wait of such a case anew, by what is known now; until then the check has no working tools.
- The daily review counts as the owner's turn in the record of who wrote a case.
- A check that has no tool for the source says so, does not report a failure of what it did not try, and does not ask for the assignment again.

## 0.4.70

Needs bridge 0.9.125, the bridge first, and Tool Catalog 0.4.3, as 0.4.69 does. Run the installer so that the guard is renewed. The setting
`assignmentEnds` turns the first item off.

- An assignment on a schedule does not end in silence. At its end (`bind-schedule … --ends`) the platform pauses it, and the conversation it
  was given in sends the result once: what was asked, what came of it, why it ended, what next. Several ends in one place
  make one message, once a day by the evening; not at night, and not more than six an hour in all.
- While a repeating assignment goes on, its own run does not close the case: a person does, the end date does, or the agent says why the work is
  done earlier (`--early`).
- `case close` sends the result itself (`--text`) and closes when the bridge has confirmed it, or takes the number of a message already sent.
- A wait in a case always has a date. When it comes and no schedule is left, the conversation is woken to look. The same for a request to a
  colleague agent: after an hour, at night in the morning.
- When a chat is gone, the owner is told that the result has nowhere to go; the text stays in the case.
- `case list --here --ended` shows what goes on here and how the former assignments ended.
- The acceptance names colleague agents the bridge does not know of.

## 0.4.69

Needs bridge 0.9.121 and Tool Catalog 0.4.3, as 0.4.68 does. The owner's ID is handed over with bridge 0.9.123; an older bridge pairs as
before. Run the installer so that the guard is renewed.

- The owner's Telegram ID is said once, in the description of the organization or to the installer, and the bridge knows it before the
  pairing code is given: a code from anyone else pairs nobody. A bot that is already paired stays with its owner.
- The acceptance compares the bot's owner with the description.
- Without an ID the first to send the code becomes the owner only when a named person says so. The installer's report says who did.
- An account whose agent has two working copies keeps one guard entry; it covers both copies.

## 0.4.68

Needs bridge 0.9.121 and Tool Catalog 0.4.3, as 0.4.67 does. No new settings; run the installer so that the guard is renewed.

- In a conversation with a guest the files an organization and its employee are set up by are changed only by the owner. Everyone the
  conversation is open to still reads them.
- The texts of skills are changed the way the common rules are: by the word of a person with access.
- A branch that has not been fetched yet is fetched first and brought in by its name; the refusal says how.
- Cleaning a common folder with git leaves the agent's own files in place.

## 0.4.67

Needs bridge 0.9.121 and Tool Catalog 0.4.3: the bridge first. Keep keys outside the role's folder; the acceptance names those left in it. After
the update renew the conversations going on with Codex (`bb personal-assistant refresh-conversation --thread <id> --apply`, when
nobody waits there): they began with the rules as they were. What a rollback means for conversations is in `docs/install.md`.

- The acceptance names key files that lie among the connection lists.
- The role reaches every conversation whole. Before, only the sections with four known headings came with a message; the rest was left out
  without a word, and an edit there did not reach a conversation that was going on.
- What a conversation starts with says that a later edit of the rules replaces them, and how a real edit is told from the same words in a
  message: before, a Codex conversation went on by the old copy.
- With several employees in one BB, a conversation outside their folders gets the platform's rules and no one's role.
- The acceptance looks for what is like a key or a password in the role, the notes and the shared rules (row `role_values`), and says the file and the line.
- The acceptance names a program made in a conversation with people when nobody is written down as the one who asked for it (row
  `program_authors`): the agent cannot run it again for that person until the owner says whose it is.
- For an employee the acceptance row `guest_guard` asks for the guard of the whole account in Claude Code and Codex, for folders made later too.
  A new employee is installed that way.
- The tests run in a home folder of their own, and the installer refuses to write to the real one from a test.
- How to write to people: one instruction of ten lines for every conversation and channel. It replaces the rules on the form of a
  message that asked for opposite things. A message shows what was done, what the conclusion stands on and what was not checked; a request
  for a right names everything needed to decide and goes to the person who can give it.
- A question to the owner has buttons named by the action (`send --ask --yes … --no …`). Needs Telegram Bridge 0.9.121.
- A person or a group can ask to be written to differently. A conversation with a folder of its own keeps the request in its notes; in a
  shared folder it holds while the conversation goes on, and the agent says so.
- A conversation with a folder of its own reads its notes also where the installation is not inside an organization's copy.
- The rules and the notes of a conversation's own folder change when a person with access asks, as the shared rules do. In a person's own chat
  the notes are that person's.
- A hint in new Bitrix24 meetings, off by default (`deploy/meeting-hint`, `docs/meeting-hint.md`): a service of its own with a local application of
  the portal writes «add the assistant to the invited» into the chat of a meeting with two or more people, once. The key the portal sends with an
  event stays in the memory of one request, and only seven methods named in the code are ever called. The service listens on a socket. One command switches it off.

## 0.4.66

Needs bridge 0.9.120 and Tool Catalog 0.4.3: install the bridge first, then the catalog, then this, then move the key files; going back, the other
way round. Without that bridge a program gets no browser, as in 0.4.63 and 0.4.64; the acceptance says so in its first row. 0.4.65 was not released
by itself: what it brought is here.

- The keys of the connections are for the connections. The guard reads by itself which files the lists of connections name and keeps them, the
  account's SSH folder and its stores of credentials closed in every conversation but the owner's private one. A list that cannot be read is closed
  together with what it names. A connection of the tool catalog works as before.
- A program in the agent's folder that reads a key itself needs a name among the working commands (`guest-tools.json`) or a connection of its own.
- An archive or a patch goes into a folder of its own in such conversations, not over the folder where the lists of connections lie.
- `python3 setup.py connection-keys --root <the agent's folder>` moves the key files of the catalog's sources into `~/.config/vallis/keys` and names
  the new place in the list; `--back` undoes it.
- The acceptance names each connection and whether its key is where it should be.
- `gitRemotes` in `guest-tools.json` — repositories git may reach over SSH in guest conversations. Put the new version in before the new field.
- A case is opened and changed only when the bridge says whose conversation this is (С160). An error of the bridge, its restart or a plugin that
  is still loading used to read as «a conversation without a chat», and the case went to a place of its own, out of sight of the chat that gave it.
  Now nothing is written, the command says that the bridge does not answer and asks to repeat it; the same for a trace and for the case of a new
  schedule, which waits for the bridge. A sub-thread of the thread that led the conversation before `/new` hears that another one leads it now. The owner still reads every case, with a line that the place is not known.
- The test set fails on a build older than the sources (С165).
- A plugin of ours that only carries skills follows its tag by itself (С171): one installation takes a new version first, the others when it works
  there or 12 hours later, while no turn is running. What «only skills» means is decided by the files of both versions, not by a name; a plugin
  with code, dependencies, settings or records waits for a person, as the bridge, the platform and the guard do. A skill that does not open brings
  the previous version back. The profile's `skills`: `first`, `next` (the default) or `off`; the mode `auto` stays about context-mode only.
- The Bitrix24 channel of the bridge is a line of the list (С170): installed where the organization chooses it, `bitrix-channel: yes` in modules. A
  channel and a bridge from different releases are named with both versions by `tools status`, the acceptance and the report, also where the channel
  was put by hand.
- The agent changes the creator of a Bitrix24 task by itself (С167): the skill `bitrix-change-creator` comes with a connection to Bitrix24. No rights of
  a portal administrator are needed. Every other field is read again and compared, and after a failure halfway the assignee is put back.
- The observation looks at the copy of a program the agent really runs, the first on its PATH; a copy of an earlier release left in another folder is
  named and no longer reported as the installation being behind.
- The daily backup (С169, first part): a copy that already stands is taken as it is, by the mark of its last good run, and the module needs no «later» any
  more; a last copy older than 26 hours is a failed line of the acceptance. The owner may refuse a backup: `setup.py answer backup no --by owner --why …`; the
  installation is complete then, the acceptance says «копии нет, решение владельца» and the report no longer asks for one. No other required module can be refused.
- `setup.py` brings the source of such a plugin to the list. Any other plugin with a source that is not the list's is named by `tools status`, the
  acceptance and the report: it works, but the next version would not reach it.
- A program on a schedule opens the agent's browser again (С166). Since 0.4.63 `vallis-browser` worked only under an agent's command, and programs
  that had used it before failed at every run. Now such a program works for the conversation that made its schedule, by its rights at that very run,
  in a tab of its own. BB itself is asked: the program must be running right now, started by BB, and the program names no conversation. Access taken
  away, a conversation that is gone or no record of who made the schedule — a refusal that says what to do; no answer — nothing is opened.
- The acceptance compares programs before and after the update by the journal of BB (С166): one that worked and fails now is named, so is one that
  failed before and fails now for another cause; one that has not run since is named as not checked. And by deed: a program opens a page in the browser.

## 0.4.64

Needs bridge 0.9.119 — install it first. With an older one a turn begun by a schedule's failure has no rights, and a turn carried on after the limit is not delivered.

- An agent answers for the programs it put on a schedule (С162). BB writes a failed run into its journal and tells nobody; now a minute's look without a
  model turn sends the thread that made the schedule one message per cause: after BB's two quick repeats, a reminder in an hour, then once a day, and one line
  when it works again. At most three messages about one schedule a day and three an hour in all. The error line is cleaned, what looks like a key is masked, and
  only the conversation that made the schedule gets it; with that conversation gone the message goes to the one that answers in the same chat and topic, then to
  the owner. The model's limit is used up: nothing is sent, after half an hour the person hears a line no model wrote. The daily check of cases names a schedule
  whose last run failed. Setting `ownRuns` (on). The rights of such a turn need bridge 0.9.119; with an older one it has no working tools.
- «The run succeeded» is no longer taken for «the work is done» (С162). A case keeps what its program must bring and where it is seen (`case open|set --expect`).
  Runs that had work are counted without a model turn, and `case check --all` names them with the expected result, so the agent opens the results themselves.
- One daily check for an installation, set by the installer (`setup.py daily-cases`) as a program, `case check --daily`: it wakes the owner's conversation only when a case
  needs a step or a program had work; on another day there is no turn. An agent's schedule that did it with a turn every day is named by the installation's check, to be paused.
- The first line of the updates summary names counts as counts: «совпадают с выпуском: 1», not «на выпуске 1», which read as the number of a release.
- Skill task-tracking: a new program is a file from the start, and «Is the result there». «A program that failed»; the installation's check makes sure that the agent sees the rule.
- A run moves its own one-off schedule within the limit a person recorded (С143, bridge 0.9.119): the skill and the rules name the two commands, `update --at` and
  `resume` — BB switches a one-off schedule off when it starts — and ask for consent before going past the term. The check of cases names a cron for one day of the
  year, which comes again in a year, and a one-off schedule left switched off with its time ahead.
- What the model's limit broke goes on when it opens (С158): a person's message, begun work, a subthread, a schedule. BB's own Provider retry keeps the repeats; for an
  employee the installer takes its six-hour limit off (`setup.py limit-wait`, `maximumWait` = No limit; only with bridge 0.9.119, an older one would not deliver the answer; `limit-wait --off` before the bridge goes back) and the installation's check names the bridge first. The plugin lets the repeats
  go one by one, people before schedules, also when the account was changed before the reset; stops when the limit closes again; at night (21:00–09:00) answers only the owner
  and who wrote within the last hour; takes off a schedule's repeat that lost its meaning, with a line in the case. The carried-on turn first looks at what has gone out and
  what is written. A schedule's run whose repeat another turn dropped is told to its conversation once, so that the result still comes. Setting `limitReturn` (on); it acts only with «No limit», so an assistant's BB works as before.
- The update executor can update one line by itself, context-mode, where the profile of the installation says `"mode": "auto"` (off by default):
  only to the version and the exact files of the signed release, when no turn runs, with new turns held meanwhile, a snapshot, a check, and the
  previous version back with its records if anything is wrong. A restart in the middle ends with one whole version. See `docs/updates.md`.
- The report shows the hooks of context-mode, their last record and turns that go on without records; `--alert` of the profile names the command
  that tells the owner, once per reason.
- A repeated run of the installer no longer returns a newer context-mode to the version of the list, nor the mode of the executor to `observe`.
- `setup.py` takes a lock of its account while it changes an installation (`/run/lock/vallis-installation-<uid>.lock`): the executor waits for it, and it
  for the executor. The commands that only look do not take it.
- In a group of another messenger the agent may read what was said there before it was called: `bb telegram-projects earlier` (bridge 0.9.118),
  that chat only.
- Programs that schedules run, and the files named as programs beside them, are changed only when everyone who asked in the turn has access to the
  agent; other files are open as before.
- When a program of a schedule fails, the conversation it belongs to may look after that schedule itself: read its runs, pause it, resume it, run it
  again, and mend the file the schedule names, with the file editing tool. The new text is held to the rules of the conversation, the previous version
  is kept (`program-versions` and `program-changes.jsonl` in the plugin's data). Its modules and other programs are changed by the owner's
  conversation. The command, the term and the addressee stay as they are. Needs bridge 0.9.119.
- Whoever set a schedule and has access to the agent may also run it now, in a turn where nobody else asked: the same right as pausing and resuming it.
  The result comes the usual way, to the schedule's own place.
- A run of a schedule may move that schedule itself to another time, when the person who set it allowed that until a date: `bb automation update <its id>
  --project … --at <time with its offset>`, nothing else in the command, then `bb automation resume` by a separate call. The bridge is asked about that very time; a refusal says what to do. Needs bridge 0.9.119.
- An update of a working installation neither opens nor closes access: the installer approves the organization's people only for a new employee, before its
  private chat is bound; later it names in one line whom organization.yml describes without access and who has access without being described. Acceptance shows
  that as the owner's decision, and no longer asks for rights in groups the bot has left or that became a supergroup.

## 0.4.63

- `watch add` asks the bridge's record who sent the message the answer is awaited after, and takes only a message of the owner's own dialogue. The number of a message sent by
  the bot, taken for it, made the whole old dialogue «new»; now it is refused, with the way that works: `send --ask` returns the answer itself. Needs bridge 0.9.117.
- A subscription to an answer (`watch`) no longer ends because the bridge did not answer: a restart, a busy server or a plugin loaded later was taken
  for «not bound to Telegram». Reading is repeated with growing pauses, what was written meanwhile comes once; a trouble longer than 10 minutes is told
  once. A conversation really unbound still ends it, after the bridge has repeated that for 5 minutes. A late result of `recall` waits for the bridge too.
- The common rules and skills reach the main branch through git (push, merge, a pull request, a branch or files brought into the common folder)
  at the word of the same people who may change them by hand, with the same record of who asked. A branch is judged by what it brings itself:
  the usual code, also after it took the main branch in, passes as before. A pull request is judged by its files, asked from `gh`; when they
  cannot be found out, as a change of the rules.
- `bb personal-assistant rule-change <file> --from <new text>`: a common rule or skill changed from a conversation whose sandbox does not let the
  agent write it. The rights and the record are those of the guard; nothing but a common rule is written this way.
- In a group a conversation leaves itself work for later as a schedule (`bb automation create --in` or `--at`), not as a message in its own queue: the
  schedule keeps who asked, and runs with their rights. A message that waits in such a queue since before the update runs without working tools.
- `guestThreads` can also name a direct connection: `"thr_…": ["command", "connection:tracker"]`. It must be recorded with the organisation's tools.
- `bb personal-assistant recall`: a topic is read again across the places the conversation may search, by a separate turn, and comes back as a
  summary with links to the messages (skill `recall-topic`). In guest conversations too. The reading turn only searches: no commands beside
  the search, no writing, sending or other tools, and its log is closed to the conversation. Needs bridge 0.9.117.
- All commands of the knowledge layer are closed in guest conversations: it is asked through the tool catalog, as before.
- Schedules: before any repeating one the agent estimates what it costs, how many turns a day and how heavy each is. A costly one it names and
  offers a cheaper way: less often, remembering what was already looked at, or a program for a part of the work that wakes it only for something
  new. The result asked for does not get worse; if it would, the agent says how, and the person chooses. A small schedule is set without
  questions. `setup.py acceptance` checks that the rule and its skill reach the agent.
- Whoever asked for a schedule manages it also when a script runs it: recorded as theirs (`bb telegram-projects allow-schedule … --by`), it is
  stopped, started, deleted and rescheduled from their own chat; the script's code is changed from the owner's conversation. They see its
  settings and runs too; settings with variables, where keys may be, are not shown. An agent instead of the script — in their own conversation only.
  The agent runs such a change at once, without asking the owner first; output sent to `/dev/null` in the command does not hinder it.
- `case deliver`: the agent does not answer a refusal with `--force`; it names the reason, and sends once more only when a person asks.
- persistent-browser: the check of the installer and of the tool list works outside a conversation (`vallis-browser --work-check`), so a working
  browser is no longer listed as «нужна настройка». In a sandboxed command the refusal names the sandbox and the permission mode.

## 0.4.62

- In a group the working tools serve the people who have access to the agent, and whoever asks decides: the author of a message, the one who
  set a schedule (their access is checked at every run), or, for a subthread, whoever asked in the turn that gave it the task. In «Только
  свои» colleague agents count too. The bridge tells who asked: install bridge 0.9.114 first.
- Direct connections (MCP: tracker, documents, mail and any other) follow the same rule in Codex and Claude Code; a newly connected one too.
  An agent started on the server by hand, outside BB, in a folder with the guard works without direct connections.
- At the request of a person without access a message to a subthread and a new subthread go out at once, by a plain command; for people with
  access nothing changes. Only a command that sends right away knows whose request it is.
- A refusal says what is closed, who can change it and what to tell the person. A scheduled run without rights is not
  silent: the chat or the owner is told.
- Waiting for an answer in the same chat works with the working tools switched off, at the request of people with access.
  The turn that brings the answer goes on with the rights of whoever asked to wait.
- A schedule of the conversation itself can be made with its project written as `$BB_PROJECT_ID`.
- The common rules and skills of a project folder (`AGENTS.md`, `.claude/skills`, `.agents/skills`) change also when a person with access
  asks for it, in a group whose working tools are on or in their private chat. Who asked, when and which file is kept in
  `<BB data>/plugins/personal-assistant/rule-changes.jsonl`. Hooks, connections and settings change at the owner's word.
- «Только этот чат»: the search in this chat's own correspondence works, also through the knowledge layer (`knowledge-group-<chat>`).
- An answer that comes back to the owner's conversation says to the agent which private chat or group the work was passed to and that the
  words are that person's, not the owner's.
- A conversation people write to from another program (a window of the organisation's own service) can be named in the installation's list
  as `"guestThreads": {"thr_…": ["command"]}`: it is a guest conversation, and of the working tools it has the named commands only.
- `vallis-secret run` in a conversation leaves the values of its keys out of the command's output and errors (`***`), also when a value comes in
  pieces, in an address or in a base64 login header. It keeps from showing a key by accident; a command that recodes the value on purpose is not
  recognised. A program the command leaves in the background needs an output of its own (`> file`): the shared one closes a second after the
  command. Connections, services and a person's terminal get the output as it is.
- «Мой Telegram»: editing an own message can replace its attachment; a caption keeps the mention of a person; a refusal says why.
- `case check` goes on when a project of this BB does not answer: its schedules are «не удалось проверить», not missing.
- The organisation's working tools are written down with names people understand (`tools` in `guest-tools.json`: a command, a local
  service, a connection). The agent, the guard and the question about a chat's data access read the same list, and
  `setup.py acceptance` fails and names whatever is found on the server and written nowhere.
- `workingTools` (for the bridge's question about a chat's data access): what this agent has connected, in people's words — Google Drive, the tracker,
  the browser, the organisation's programs. A connection without a known name is «другие подключения», no internal names.
- Skills BB gives to all, plugins, the scripts of schedules and the account's own skills, programs and git settings (`git config
  --global`) are for reading in a guest conversation.
- Files that set how the agent works in a folder (`AGENTS.md`, `CLAUDE.md` and what they include, `.agents`, `.claude`, `.codex`, `.mcp.json`, git's
  hooks and settings) are for reading in a guest conversation, apart from the rules and skills named above. The refusal says to whom the wording
  goes. A conversation's own folder, results in `outputs/` and other projects' checkouts stay as they were.
- An organisation names its own commands and local sockets with work data (`setup.py server-modules --guest-tools FILE`): in a guest conversation they follow
  the chat's "working tools" setting, like the browser and the tool catalog. Files with keys it names stay with the commands that read them.
  The list is checked before it is written; if it cannot be read later, commands stop in guest conversations and the owner gets one line about it.
- A work result written on a case from the server's terminal has a place of its own, as a trace written there has: a chat sees it by its data access.
- Of two records of a case written in one millisecond the later one is the last word.
- `case check` looks for a case's schedule in every project of this BB, so one that lives in another project is no longer called missing.
- The guard replaces its mark file as a whole, so a check of the installation reads it at any moment.
- A guest conversation asks the knowledge layer through the tool catalog, which shows what its chat may see.

## 0.4.60

Versions 0.4.56–0.4.59 were not released: their changes are here.

Works with bridge 0.9.110 and later. **Order with the bridge that has other channels (0.9.112): this release first, then that bridge; to go back — the bridge
first, then this.** It is the other way round than usual: that bridge serves no other channel until this guard stands.

- The guest thread guard knows conversations of the bridge's other channels (Bitrix24, MAX). Such a conversation is always
  a guest one, the owner's private chat there too, until a channel has an owner's conversation. Its data access («only this chat», «insiders») and its bound schedules are read from the channel's
  own records.
- What the guard does not recognise is a guest: a binding of an unknown form, a thread BB does not know, a chain of
  threads without an end. A deep subthread keeps its conversation's kind. The owner's threads are decided as before, a
  thread of a deleted Telegram topic too.
- `guest-thread-guard.py --channels` answers that this guard knows other channels: the bridge (0.9.112) serves none
  without that answer.
- In a guest conversation the agent's own records and the files of other conversations are closed. A guest conversation reads BB's skills and what
  was made for it. A conversation of another channel works in its own folder with the files of its own chat, skills and tools.
- Before each turn of a guest conversation the platform checks the agent settings of its folder: only those the
  installation put there apply, others are set aside next to them. A shared folder is not changed: if its settings do not
  suit guest conversations, the turn waits and the owner is told once.
- Keys in guest conversations: none by default. An installation names the ones it needs in `/etc/vallis-guest-guard/<uid>.json`
  (docs/install.md), and they open only in chats whose data access opens the working tools. **Before updating** an employee
  that uses a key of the store in its groups, write this file, or that work stops there.
  Such a key goes to a program that works with it (`python3`, `python`, `node`, `curl`), not to a shell.
- A guest conversation answers the conversation that wrote to it: `bb thread tell <thread> '<text>'` goes there when BB's own record says that conversation
  wrote here within 7 days, up to 10 answers to its last message. Text only. The answer begins with a line saying that it comes from a guest conversation and is no
  word of the owner; in Codex the guard adds the line, in Claude Code the refusal gives it. Other conversations stay closed.
- The refusal of a key says whom to ask.
- The guard works in the folders where setup put its hook, and Codex runs a hook only after it was approved. This update
  installs and approves nothing.
- A check that fails or is late refuses the call of a guest conversation, and a turn whose folder could not be checked
  waits (the owner is told after the third failure); the owner's own conversations go on. The guard answers within 12
  seconds, the agents wait 30. Its file is replaced as a whole.
- In guest conversations a subthread runs on Codex or Claude Code.
- Telegram account: the account's own messages (`from_me`) in a private chat and in a topic are found when the other person
  wrote last; before, a short request came back empty. The answer says `complete: false` when older messages were not looked
  through. After the update run `setup.py telegram-integration` on each installation: it restarts the account's service.
- `setup.py channel-folders --workspace <project folder>`: a folder for another channel's conversations and the guard for
  the whole account; the bridge's own folder setting is not written, so conversations in Telegram stay where they are.
  Run it only where a channel is being connected. The guard then covers
  agents started under this account outside BB as well: they count as guests, with no BB control and no keys. So for now
  only an employee gets it; for a personal assistant the command refuses and changes nothing.
- «My Telegram» and subscriptions to answers are refused in another channel's conversation. Cases there are its own: the
  title of such a chat never opens the cases of a Telegram chat.
- С152: the tools of a chat follow the chat's setting. Where the working tools are on, a guest conversation uses the
  agent's own browser (its own tabs) and waits for an answer in this very chat
  (`bb personal-assistant watch add --chat <this chat> --mode shared --until <when>`). Where they are off, both stay closed.
- The agent's own browser: every connection goes through its local router, which lets it reach public addresses only.
  A store entry is typed only into a password field on the https page of the site it is kept for; the first use of an
  entry put into the store by hand says so with `--bind`. New: `fill REF --new-password NAME --site HOST`. No screenshot
  while a password is shown on the page; pasting is not available, and `type` does not fill a password field. `--tab NAME`
  is one more tab of the same conversation. The fallback exit gets the address checked here, not a name; a picture goes
  only into a `.png` file. The browser works under the agent's conversation; from a terminal only `--check`.
- In guest conversations key files of the installation (`~/.secrets`) are not read, and BB is asked by its command only.
- The agent reads its own mail with `vallis-browser mail`: who a letter is from, its
  subject (not one that may carry a code) and the sites of its links. The text of a letter is not shown; the browser types the code (`fill REF --mail-code ID --site HOST`) or opens the link (`open --mail ID --link N`) itself.
- Everyday commands of a guest conversation on Codex take the form of that conversation by themselves: `bb automation
  list` lists its own schedules, `case list --all` the cases of its chat, `personal-assistant tools` what works there.
  On Claude Code the refusal names the form. A script schedule that the conversation made itself can be looked at.
- `vallis-browser drag REF REF` takes a thing on the page and drops it on another. In guest conversations pages are opened with
  `vallis-browser`; `bb browser-automation` only ends what was open there. Not available with it: own scripts on a page and
  the width of the window.
- Everyday lines are no longer refused for their spelling: the own folder followed by `;`, a way up and down inside it written out,
  an ID named once in front (`A=auto_…; bb automation show "$A"`), output sent to a file.
- `setup.py acceptance` also checks the guest guard: in the project folder and in the folders of conversations with guests.
- `setup.py guest-guard --workspace <folder>` puts and allows the guard of an installed agent without a full setup;
  `--account` covers the employee's whole account, `--account-off` takes that back.
- In a guest conversation context-mode works with this conversation's own records: search with `scope:"session"`, resume,
  execute, batch and index. The owner's conversations are as before.
- The organization's rules reach the employee's working folders by themselves (`rules_update.py`, `bb personal-assistant
  rules-update`): a schedule fetches main every few minutes, checks the version aside and lets git put it in
  (`merge --ff-only`). An edited file, a foreign file in the way, own commits or a broken version stop it, with one message
  for the coordinator; `rollback` returns the previous version. Off until it is switched on, and that needs a protected
  main.
- The installer updates an existing copy of the organization by the same update instead of its own `git pull`: only main,
  with the check of the version; uncommitted edits stop it when main has moved.
  The choice of folders of an existing copy is never changed: another one stops the installer with the reason.
- A wait whose date has passed does not get stuck (С151). `case set` counts reminders on the card (`--reminded`, three at
  most, each with a new date), records the question put to the giver (`--raised`) and a date somebody named (`--later`); a
  note without a step on such a case is refused, the schedules and threads given with it are kept. `case check` lists these
  waits by giver, for one message a day to each, and says when it is night or the weekend and people are not to be
  reminded; a raised case comes back after a week. `--waiting-back` now takes only an ISO date.
- Off until the setting `overdueWaits` is on: `case check` then says what it said before (a date without an hour lasts through its day), and `case check --all --waits`
  prints the list for the coordinator. A new installation without old cases starts with it on. The acceptance asks for a
  daily schedule of the owner's conversation with `case check --all`.
- `setup.py server-modules` (and `deploy/server-setup.sh`, which ends with it) adds `[features] hooks = true` to the
  server's `/etc/codex/requirements.toml`: Codex hooks stay on for every account of an employee's server. Other lines of
  the file are kept; a file that says otherwise is left as it is and named. Acceptance of an employee checks it: on a working
  server run `sudo python3 setup.py server-modules --account <user>` once before it.
- A trace has a field for the work result: `trace add --outcome "<subject: what was decided>" [--with …] [--due …]`, the same
  flags at `case set` and `case close`. Other work places read this field, and only it: a case of a group gets the result
  agreed in a private chat instead of «есть в личке», `trace find` finds it by its words with no case. A trace without the
  field tells the agent where to ask.
- Which group reads work results comes from its «Доступ к данным» in the Telegram bridge, not from a second list: only for
  our people — yes; with outsiders, everything for ours — while everyone writing in the turn has access; only this chat, or
  not chosen — no. With outsiders in the group, its subthreads and scheduled runs read none.
- `case check` names a work result received elsewhere while the case still awaits it, for an open case too.
- A line of the case list whose card is gone or cannot be read no longer fails `case check`: the check names the line, goes on
  with the other cases and makes up no card. A torn line is named too and stays as it is. Binding a schedule to a lost
  case no longer stops the binding of the others and is done if the card is back within a day; the id of a lost case is not
  given to a new one.
- Closing a case no longer removes a schedule that another open case records: it is only let go, and the last case that
  shares it removes it.
- What a case removes at its close is written to its card by id; the name is added only when it belongs to a case of the
  same chat.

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
- `case deliver` counts a duplicate within one term of the case's schedule: a daily report goes out every day without
  `--force`, a turn repeated within its term is still refused, after a restart too. The term is BB's own record of the run;
  a run by hand, a status of a long task and BB's quick repeat after a failure are not a new one. The refusals no longer advise `--force`, except when a sent message is known not to
  have arrived.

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
