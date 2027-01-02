# Organization repository

One private repository describes an organization and each of its employees. It holds descriptions, rules and skills
only: no platform code and no secrets.

```
organization.yml          the organization
AGENTS.md -> shared/AGENTS.md
CLAUDE.md                 one line: @AGENTS.md
shared/
  AGENTS.md               rules for all employees of the organization
  skills/<skill>/SKILL.md skills for all employees
employees/
  <name>/
    employee.yml          this employee
    AGENTS.md             role and rules (CLAUDE.md: one line @AGENTS.md)
    skills/<skill>/       own skills
    capabilities.yml      its own abilities, for its introduction in groups (see below)
    presentation/         optional picture and texts of the introduction (see below)
    plans/, knowledge/    working documents of the team
RUN.md                    how employees are installed, updated and rolled back; where secrets live (names only)
```

## organization.yml

```yaml
name: Example Organization
timezone: Europe/Berlin       # IANA time zone, default for every employee
language: en
admin: github-login           # administrator: edits shared/ and this file
platform: "0.3"               # platform version the employees run ("0.3" matches any 0.3.x)
employees:                    # every folder in employees/ that is installed
  - support
  - sales
services:                     # shared services: addresses only, no keys
  tasks: https://tasks.example.com
connections:                  # shared connections: where they are, no values
  github: example-org
tools:                        # general platform tools: exclude or add lines of tools.yml (docs/tools.md)
  exclude: []
mcp:                          # MCP connections for named employees: url, token_env, employees (docs/tools.md)
  tasks: {url: https://tasks.example.com/mcp, token_env: TASKS_TOKEN, employees: [support]}
```

## employee.yml

```yaml
kind: employee                # installation kind: employee or assistant
description: Support agent of the team
machine: support-server       # BB machine name or ID
bot: example_support_bot      # Telegram bot username
provider: codex               # codex or claude-code
model: <model ID>
timezone: Europe/Berlin       # optional, overrides the organization's
groups: [-1001234567890]      # Telegram group chats the employee works in; what a group may read is its «Доступ к данным» in the bridge
quiet_hours: "21:00-09:00"    # reserved for task tracking
reminders: {}                 # reserved for task tracking
tools: {add: [], exclude: []} # general platform tools for this employee (docs/tools.md)
mcp: {}                       # this employee's MCP connections: url and token_env, no values (docs/tools.md)
```

Every field is optional. The installer compares the fields it can read from BB with the installation and prints one
line per difference: kind, machine, bot, provider and model (of the latest thread in the employee's project), time zone,
platform version, groups (when the bridge reports chat IDs). Missing role files, a missing `employees` entry and unknown
fields are reported the same way. Fields marked "reserved" are listed as not compared.

## Passport and pause

Every employee has a passport: who does what, who gives it tasks, who curates its work, who owns it, its state. The
fields live in `employee.yml` or in `employees/<name>/passport.yml` (the passport file wins):

```yaml
name: Developer
position: AI developer of the project
state: active                 # active | paused | retired
owner: Owner                  # rights, accesses, people, money, disputes
curator: Curator              # how to do it and whether it is done well; a name or a list
tasks_from: [Owner, Manager]  # what to do and when
tasks_to: []
duties: [code by the board's tasks, checks on test data]
not_allowed: [merging into main branches]
chats: developers' chat
```

`bb personal-assistant team` prints the registry of the organization from the passports (a guest conversation —
`--guest`, without accounts and connections); agents use it to know whom to call. The bridge learns the curators from
`people` in `organization.yml` (`people: {Curator: {telegram: <id>}}`): setup writes their Telegram IDs into the
bridge's `curators`; a curator without an ID is named in the setup output.

`tasks_from` also makes ranks among the agents: a colleague named there (by its folder or its passport's `name`) is senior to this employee,
and this employee is junior to it. Setup writes their bot IDs into the bridge's `seniorAgents` and `juniorAgents` (bridge 0.9.134). Both lists
stay empty until every copy of the conversation guard is of this version. There is no rank when the name belongs to a person as well or to two
agents, is not found, has no bot ID, or the agents set each other tasks in a circle; setup and the acceptance say why. A rank gives no access.

The owner pauses an employee with words in his private chat with it («останови» → `bb personal-assistant pause`,
«включи» → `resume`), or in a terminal of the server. While paused every turn of its BB — groups, people's chats,
schedule runs — waits in BB's queue (`message.dispatch`, «wait») and runs after the start; the owner's private chat
passes. Nothing is dropped and no data is touched. `pause-status` tells the state.

## Introduction in a new group and «Что я умею»

When the employee is added to a group, the owner's card in its private chat asks for the chat's **data access** —
one setting, the same for every agent (С136):

| Value | Who gets what | Introduction |
|---|---|---|
| **Только свои** | an internal chat: full context; tools for people with access and colleague agents | full, with «Что я умею» |
| **Есть внешние: своим — всё** | people with access get everything (data, tasks, tools, other chats) in a turn where only they write; a turn with anyone else gets the general view | full, with «Что я умею» |
| **Есть внешние: только этот чат** | everyone, the owner too, gets only this chat's context; the chat's commitments, summary and deadlines still work | short, without the button |

The choice approves the group's settings; the bot then posts the introduction. The value is changed later in
«Поменять настройки» → «Доступ к данным»; it replaces the former «Рабочие инструменты» switch. Every group turn
names the value to the agent; with none chosen the agent judges by who is in the chat and, in doubt, brings no data.
The guest guard closes the working tools (connections, the tool catalog, the browser, the knowledge base, the organisation's
commands) for everyone in «только этот чат». In any other group they serve people with access: the bridge's
`check-data-access` tells who asked for the turn — the author of a message, whoever set a schedule, or, for a subthread,
whoever asked in the turn that gave it the task. In «Только свои» colleague agents count too. The agent's own notes in files are closed by its rule, not by the guard: the same
files hold its skills. Chats whose introduction was chosen before (bridge 0.9.97–0.9.100) get the value once:
«Рабочий чат» — «Только свои», «Общий вид» — «только этот чат».

The introduction is assembled by the platform from the chat's value and what the agent can do (С136) — no texts are
written for each agent:

- *Abilities of the platform* are described at the module that gives them, in `tools.yml` (`capabilities`): a module
  installed here — its abilities are in the list. *The employee's own abilities* (its tracker, its analytics) are in
  `employees/<name>/capabilities.yml`:

  ```yaml
  name: Ника                        # how it names itself; absent — the passport's name
  about: ИИ-помощница отдела        # the words after the name; absent — the passport's position
  capabilities:
    - id: tracker
      title: Задачи в трекере
      text: заведу задачу и пришлю ссылку
      example: «заведи задачу на Олега»
      chats: [internal, insiders]   # internal «Только свои», insiders «своим — всё», chat «только этот чат»; absent — all
      on_request: false             # true: «включается по просьбе»
    - id: pictures                  # an id of a module's ability: this line replaces it
      hidden: true                  # removes it from the list
  ```
- Setup writes them together into the presentation folder: `capabilities.json` for the bridge and the «Что я умею» PDF
  `what-i-can-auto.pdf` (made by `vallis-pdf`; no `vallis-pdf` — no PDF, the rest works). Both are installation files,
  kept out of git; run setup again after changing `capabilities.yml`. The name and the words after it come from
  `name` and `about` of `capabilities.yml`, else from the passport (`name`, `position`).
- In «только этот чат» the bridge shows only the abilities offered there, each with a few words, without a button. In
  the other two — the list of titles and the button «Основные возможности», which sends the full list with examples
  and the PDF. The line how to address the agent is added by the bridge from its own settings: a bot that sees all
  messages — «отметьте меня @bot или ответьте на моё сообщение», with privacy on — «ответьте на моё сообщение или
  напишите /ask@bot».
- «Что ты умеешь» or «представься» in a group: the agent runs `bb telegram-projects intro`, which posts the same
  introduction for this chat's value.

Optional files in `employees/<name>/presentation/` replace parts of the assembled introduction:

| File | What it replaces |
|---|---|
| `intro-card.png` | a picture: the introduction goes as one photo with the text as its caption |
| `intro-short.md` | the short text of the card in «Только свои» and «своим — всё» |
| `intro-work.md` | the full text sent by «Основные возможности» |
| `intro-general.md` | the introduction in «только этот чат» |
| `what-i-can.pdf` | the PDF sent by «Основные возможности» |

- Texts are Markdown as in the agent's Telegram replies (`**bold**`, `*italic*`, `[link](https://…)`, `` `code` ``,
  `> quote`, lines starting with `- `), no HTML, at most 3500 characters. Do not write how to address the bot: the
  bridge adds that line itself.
- By the button: the full text as the PDF's caption; longer than a caption allows — the text first, as a reply to the
  card, and the PDF as a reply to the text. Whoever taps it gets it in the group; a repeat within a minute is told it
  is above.
- Removed from a group and added again, the bot asks the owner again and introduces itself again; the group's
  conversation and settings stay as they were.
- Files are read when used: updating them needs no restart. No abilities and no texts — the agent introduces itself in
  its own words, without the button.
- Setup writes the folder into the bridge's setting `presentationDir` (only when it is empty); another folder can be
  set there by hand.

## How shared rules and skills reach an employee

- The installer makes a sparse git copy: root files, `shared/` and `employees/<name>/` only. The BB project folder is
  `employees/<name>`. The choice of folders is made once: in an existing copy with other folders the installer stops,
  because a new choice makes git delete ignored files there.
- Codex reads `AGENTS.md` from the repository root down to the project folder; Claude Code reads `CLAUDE.md` from the
  project folder up. The root `AGENTS.md` links to `shared/AGENTS.md`, so both agents get the shared rules together
  with the employee's own `AGENTS.md`.
- Both read those files once, when a session starts. So the platform also brings the text itself: the shared rules and the
  employee's `AGENTS.md`, whole, to every conversation, also one in a folder of its own, and again with the next message
  after an edit. A BB with several employees brings no role to a conversation outside their folders.
- What is in `AGENTS.md` and `shared/AGENTS.md` can be told to anyone who talks to the employee. Names of accounts may
  stand there, values of keys may not: the acceptance row `role_values` names the file and the line of what looks like one
  (a value of letters only it does not tell from a word). What only the owner
  may hear stands in neither, nor in the notes (`local/agents-custom.md`): those reach every conversation that works in
  the employee's own folder, though not one with a folder of its own.
- Skills of `shared/skills/` and `employees/<name>/skills/` are linked into `.claude/skills/` and `.agents/skills/` of
  the employee folder. An employee's own skill wins over a shared one with the same name. Links follow every update.
- Installation files (`local/`, `projects.md`, hooks and agent settings written by the installer, the skill links) are
  excluded in the copy's `.git/info/exclude`, so the employee's `git status` shows only real changes.

### Updating the rules by schedule

Off by default. A script schedule (no model) checks main every few minutes and puts a new version into every listed
copy. The agent reads the rules when BB opens its session: a new conversation has them at once, a running one from the first
turn after a pause (BB closes a session that is idle for `idleProviderSessionTimeoutMinutes`, checked every five minutes).
Until such a pause, or `bb thread stop <thread>`, a conversation goes on by the rules it began with.

- Switch on, from the server's shell, only when nobody can push to main around a review:
  `python3 rules_update.py --state <plugin data>/rules-update enable --employee <name> --copy <folder>… --main-protected "<who and when>"`.
  Then a BB schedule with the script `bb personal-assistant rules-update run`.
- Before a version is put in, it is checked aside: the passport is readable, rule files are there and are text, no
  conflict marks or secrets, skills have headers, links lead somewhere, Codex can read the rules whole. Only what is worse
  than in the present version stops it.
- Git puts it in (`merge --ff-only`). It writes a file anew, so for about 0.4 ms per update a rule file is not there.
- It never overwrites: an edited file, a foreign file in the way or own commits stop that copy, the others go on. Foreign
  files are looked for by the command itself: in a sparse copy git 2.43 overwrites them without a word, `git pull` too.
- Cut off in the middle, a copy is not touched any more; the message names the folder and the command that mends it.
- One message per reason, as the output of the schedule's run and as a numbered event in `rules-update.json`; no news,
  no output.
- `rules-update status | pause | resume | rollback`: by the owner in his conversation or from the server.
  `rollback` returns the previous version and pauses.
- The installer updates an existing copy in the same way and with the same checks; a paused copy it leaves as it is.

## Who sees what

- Other employees' folders are not checked out, and with a remote repository their contents are not downloaded
  (partial clone). An agent reading files does not find them.
- The organization repository is not an access boundary; closed documents belong in a separate repository with
  access by list.
- `shared/` is edited by the administrator. To enforce this, protect the default branch and add a `CODEOWNERS` entry
  for `shared/` and `organization.yml`.
