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
    presentation/         how it introduces itself in a new group (see below)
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
groups: [-1001234567890]      # Telegram group chats the employee works in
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

The owner pauses an employee with words in his private chat with it («останови» → `bb personal-assistant pause`,
«включи» → `resume`), or in a terminal of the server. While paused every turn of its BB — groups, people's chats,
schedule runs — waits in BB's queue (`message.dispatch`, «wait») and runs after the start; the owner's private chat
passes. Nothing is dropped and no data is touched. `pause-status` tells the state.

## Introduction in a new group and «Что я умею»

When the employee is added to a group, the owner's card in its private chat asks for the chat's **data access** —
one setting, the same for every agent (С136):

| Value | Who gets what | Introduction |
|---|---|---|
| **Только свои** | an internal chat: full context and tools | full, with «Что я умею» |
| **Есть внешние: своим — всё** | people with access get everything (data, tasks, tools, other chats) in a turn where only they write; a turn with anyone else gets the general view | full, with «Что я умею» |
| **Есть внешние: только этот чат** | everyone, the owner too, gets only this chat's context; the chat's commitments, summary and deadlines still work | short, without the button |

The choice approves the group's settings; the bot then posts the introduction. The value is changed later in
«Поменять настройки» → «Доступ к данным»; it replaces the former «Рабочие инструменты» switch. Every group turn
names the value to the agent; with none chosen the agent judges by who is in the chat and, in doubt, brings no data.
The guest guard closes the tool catalog, the browser and the knowledge base for everyone in «только этот чат», and in
«своим — всё» for any turn of the group's conversation where someone without access writes (the bridge's
`check-data-access` tells). A subthread is the agent's own work: its result comes back through the group's
conversation, where the rule holds. The agent's own notes in files are closed by its rule, not by the guard: the same
files hold its skills. Chats whose introduction was chosen before (bridge 0.9.97–0.9.100) get the value once:
«Рабочий чат» — «Только свои», «Общий вид» — «только этот чат».

The texts and the PDF are the employee's, in `employees/<name>/presentation/`:

| File | What it is |
|---|---|
| `intro-work.md` | introduction for «Только свои» and «своим — всё» |
| `intro-general.md` | introduction for «только этот чат» |
| `what-i-can.pdf` | «Что я умею»: the PDF sent by the button under the introduction |

- Texts are Markdown as in the agent's Telegram replies (`**bold**`, `*italic*`, `[link](https://…)`, `` `code` ``,
  `> quote`, lines starting with `- `), no HTML, at most 3500 characters; the bridge sends the text as it is, in one
  message. Do not write how to address the bot: when people cannot just write in the group (the bot does not see all
  messages, or answers only on a mention) the bridge adds that line itself.
- The button «Что я умею» is under the full introduction only, when `what-i-can.pdf` is there (a PDF up to
  20 MB); «только этот чат» has no button — the list of skills is not shown there. Whoever taps it in the group gets the PDF
  there as a reply to the introduction; a repeat within a minute is told it is above.
- Removed from a group and added again, the bot asks the owner again and introduces itself again; the group's
  conversation and settings stay as they were. This is also how to repeat the introduction.
- Files are read when used: updating them needs no restart or reinstall. No text for the chosen mode — the agent
  introduces itself in its own words (short for «Общий вид»), without the button.
- Setup writes the folder into the bridge's setting `presentationDir` (only when it is empty); another folder can be
  set there by hand.

## How shared rules and skills reach an employee

- The installer makes a sparse git copy: root files, `shared/` and `employees/<name>/` only. The BB project folder is
  `employees/<name>`.
- Codex reads `AGENTS.md` from the repository root down to the project folder; Claude Code reads `CLAUDE.md` from the
  project folder up. The root `AGENTS.md` links to `shared/AGENTS.md`, so both agents get the shared rules together
  with the employee's own `AGENTS.md`.
- Skills of `shared/skills/` and `employees/<name>/skills/` are linked into `.claude/skills/` and `.agents/skills/` of
  the employee folder. An employee's own skill wins over a shared one with the same name. Links follow every update.
- Installation files (`local/`, `projects.md`, hooks and agent settings written by the installer, the skill links) are
  excluded in the copy's `.git/info/exclude`, so the employee's `git status` shows only real changes.

## Who sees what

- Other employees' folders are not checked out, and with a remote repository their contents are not downloaded
  (partial clone). An agent reading files does not find them.
- The organization repository is not an access boundary; closed documents belong in a separate repository with
  access by list.
- `shared/` is edited by the administrator. To enforce this, protect the default branch and add a `CODEOWNERS` entry
  for `shared/` and `organization.yml`.
