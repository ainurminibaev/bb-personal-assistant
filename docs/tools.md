# Tools

`tools.yml` is the list of general platform tools: what every installation gets. The installer sets each line up on
the first run, skips nothing silently and prints the state of every line at the end. The same state is one command
later, in a stable machine-readable form for a future interface.

## Levels

| Level | Where it is described | Who gets it |
|---|---|---|
| `platform` | `tools.yml` of the platform | every installation of the kinds in `installs`, unless excluded |
| `organization` | `organization.yml` of the organization repository | named employees |
| `employee` | `employees/<name>/employee.yml` | one employee |

The owner's personal tools (the owner's Telegram account, browser, computer, private MCP, long recordings) are not part of
the platform and are not in this list.

## tools.yml

```yaml
tools:
  image-gen:
    what: Picture generation and editing at any agent model
    kind: plugin                      # plugin | npm | skill | hook | service
    source: git:https://github.com/<owner>/bb-config.git@^0.1.0
    subdirectory: plugins/image-gen   # plugin in a folder of a shared repository
    tag_prefix: image-gen/            # with tags <id>/vX.Y.Z
    installs: [assistant, employee, agents]
    login: Codex login of the account that runs BB
    login_check: ~/.codex/auth.json
```

A plugin in this repository's `plugins/<id>` folder (knowledge-base, thread-cleanup, …) is released with its own tags `<id>/vX.Y.Z` (the version from its `package.json`) and listed with `tag_prefix: <id>/`. Never point it at the shared release tags `vX.Y.Z`: BB would offer every assistant release as an update of that plugin. A new plugin version is a `version` bump plus a `<id>/vX.Y.Z` tag. A plugin that only carries skills then reaches every installation by itself; a plugin with code is updated by a person ([updates.md](updates.md)).

`release_of: <line>` is for a plugin that has no tags of its own and goes out with another one, like a channel with the bridge: `tools status`, the acceptance and the report compare the commits of the two and name both versions when they differ.

- `core: true` — the base of the installation (the bridge, the platform plugin); it cannot be excluded.
- `default` — `true` (omitted) or the list of kinds that get the line without `tools.add`.
- `plugin` — `bb plugin install <source>`, updated by BB itself; `builtin:<id>` for BB's own catalog.
- `npm` — `npm install -g <package>@<version>`, then the package's own `setup` for the agents found (Codex, Claude Code).
- `skill` — a skill folder from a git tag into `~/.agents/skills` and `~/.claude/skills` of the agent's account;
  `plugin: <id>` — the skill comes with that plugin.
- `hook` — a hook script from a git tag, installed by its own `--apply` into the account's agent settings.
- `service` — a service of the server, one per server outside any BB (speech, the local Telegram server). The services
  installer puts it; the list only shows its state (`check_commands`, `check_units`, the service's own `state_file`).
- `cli` — a command from the platform package (`path`) into the account's program folder (on the PATH of its BB),
  with the programs it needs: `requires` from system packages, `download` — a pinned release checked by `sha256`
  per architecture. The credentials store (`secrets-store`: `vallis-secret`, sops, age) is such a line.
- `mcp` — an MCP process (`command`) written into `.mcp.json` and `.codex/config.toml` of the installation next to the
  described MCP connections; its keys (`secrets`) come from the credentials store when it starts
  (`vallis-secret run … --`), its login lives in a closed folder (`login.dir`) the MCP keeps itself. States:
  `needs_setup` (a program or a key is missing), `needs_login` (no login yet), `installed`. Google Drive, Docs and
  Sheets (`google-workspace`, off by default; skill `google-workspace` for the login) is such a line.
  A line with `check` is a plain command of the package: it is copied and must answer `<command> <check>`
  (`commitments`: `vallis-commitments guide`, see `docs/commitments.md`). `work_check` — one real action after the
  check (`persistent-browser`: `--work-check` opens a fixed page in a service tab, outside any conversation); it fails → `needs_setup`.
- `setting` — what has to be configured after installation (`env` variable or `file` in the installation's closed
  folder); without it the line is `needs_setup`. `probe_url` — one harmless call of the service with the key
  (`Authorization: Bearer`): refused (401/403) → `needs_setup`, budget exhausted (429) or no answer → `error`.
  `how` — the action shown when the key is missing. `own: true` — the key is the installation's own (agent-mail:
  its own organization, registered by the agent): the installation report carries a mark of it (sha256, 16 hex,
  never the key) and the summary of the update center shows one key at two installations.

**«Installed» means it works (С134).** `setup.py completeness`, the installer's last pass and the acceptance take the
state of every line from `tools status` and count a line as standing only when it is `installed`: a skill whose key
is missing or refused stands, but does not work — the report shows the columns «стоит» and «работает» and the
installation is incomplete. When `tools status` cannot be read the report says that only the presence was checked.

**Everything the platform puts on a server has a line (С134).** Lines of the kinds `bb`, `agent-cli`, `runtime`,
`container`, `backup`, `apt`, `description` and `config` are only described: BB, the server setup or a script of
`deploy/` installs them, the installer above never sees them (`tools.load()` leaves them out;
`tools.load(described=True)` gives the whole list). Every line also says how it is updated — `scope`, `latest`,
`probe`, `update`, `rollback`, `approval` (and `pinned: false` for system packages); the meaning of each field is at
the top of `tools.yml`. `python3 -m updates check` is the release check: a line without these fields, a plugin folder,
an install script, an executable of `deploy/`, a service unit or a program put into `/usr/local/bin` or `/opt` that no
line names — the release is refused, with the reason. A platform plugin from a folder (`path:`) or pinned to an exact
tag is refused too: BB does not update either. The update center that reads these fields — `docs/updates.md`.

**Every line says whether it must be there (С134).** `class: required` — installed for every kind in `installs`,
never answered «no»; `class: choice` — asked once when an installation is created (`question`, `recommended`);
`class: dependency` — no question of its own, it follows the lines in `needed_by`. `preconditions` names what a line
needs before it is installed and who provides it, from the catalog `preconditions.yml` (a key, a server property,
root, the version of another line, and where a default value already lies). `node_min` is the lowest Node a line runs
on (for an npm line — the `engines` of its pinned version). The release check refuses a line without a class, a choice
without its question, an unknown or unused precondition, and a Node pin (`version` of the line `node` and
`NODE_VERSION` of `deploy/server-setup.sh`, which must agree) lower than any `node_min`.

`tools.py check-config [--workspace DIR] [--json]` reads the installation's settings with this version and says what
it would refuse, changing nothing; a field this version does not know is a warning, not a refusal (the installer goes
on). `tools.py check-form --form FILE` does the same from the settings form of an update report (names only).

## Organization and employee

```yaml
# organization.yml
tools:
  exclude: [image-gen]                # general lines this organization does not want
  add: []
mcp:                                  # MCP connections: address and the name of the key variable, no values
  tasks:
    url: https://tasks.example.com/mcp
    token_env: TASKS_TOKEN            # set in the environment of the employee's BB service
    employees: [support]              # or: all
secrets:                              # the credentials store (С37): names and purpose only, never values
  admin: [age1…]                      # administrators' age public keys: they can decrypt what agents keep
  keys:
    TASKS_TOKEN: {what: ключ трекера задач, to: [support]}    # or to: all
    AGENTMAIL_API_KEY: {what: ключ почтового сервиса, to: all}

modules:                              # answers of the questionnaire for the whole organization (С134)
  agent-mail: no

# employees/<name>/employee.yml — the same sections, for this employee only
tools:
  add: [image-gen]                    # an employee's line wins over the organization's exclusion
modules:                              # an employee's answer wins over the organization's
  agent-mail: {answer: yes}
  google-workspace: {answer: later, until: 2027-01-15, why: аккаунт агента заведут после праздников}
  telegram-bot-api: {answer: later, at: 2026-12-20, until: 2026-12-27, why: ждём ключи приложения Telegram}
mcp:
  crm: {url: https://crm.example.com/mcp, token_env: CRM_TOKEN}
secrets:
  keys:
    CRM_TOKEN: {what: ключ CRM}
```

**Answers.** `modules:` holds `yes`, `no` or `later` per line of the list (the short form `name: yes` is the same as
`{answer: yes}`). `later` needs `until` (a date) and `why`; it leaves the line out until that date, then the line is
asked again. A required line cannot be `no`, except the backup, and that by the owner alone: `{answer: no, at: 2026-12-28, by: owner, why: …}`, then the
acceptance says so and the installation is complete. A required line may wait `later` at most 7 days after `at`, the date of the answer. A
dependency needs no answer. An old `tools.exclude` of a required line is still honoured, with a note to write it as
`later`. Unknown names refuse, as in `tools.add`.

**Completeness (С134).** The expected set of an installation is its required lines, the chosen ones and their
dependencies, minus those that wait «later». `setup.py questions [--workspace DIR] [--json]` lists the choice lines
nobody answered (an agent asks them with BB's question options); `setup.py answer NAME yes|no|later [--until DATE
--why TEXT] --workspace DIR` writes one answer into `modules:` (employee.yml of the organization copy — commit it to
the organization's repository; an assistant keeps them in `local/modules.yml`, which may be written before the first
installation). `setup.py --ask …` asks them in the terminal. A new installation does not start with open questions or
with a precondition of an expected line unmet (a service of the server that is not there, Node below `node_min`, no
user manager, no network, no read key of the catalog): the installer prints `УСТАНОВКА НЕ НАЧАТА` with the line, the
precondition, what is wrong and who fixes it. An existing installation gets the same list as a warning and goes on. At
the end every expected line is checked with its probe (the same the update executor uses); `УСТАНОВКА НЕПОЛНАЯ` lists
what did not come up and the installer exits with code 3. `setup.py completeness [--workspace DIR] [--json]` repeats
the check later; acceptance (`setup.py acceptance`) has the row «состав». The services of the server are put by root:
`deploy/server-setup.sh` ends with `setup.py server-modules --account <user>` (PDF, speech, quick decisions with the
key from `OPENAI_KEY_FROM`, the local Bot API with `TELEGRAM_APP`, the user manager), and lists what a missing key
left out. It also adds `[features] hooks = true` to `/etc/codex/requirements.toml`, so that Codex hooks stay on for every account of the
server; other lines of that file are kept, and a file that sets another value is left to the administrator and named. To
undo it, remove that line (or the file, when nothing else is in it).

**Keys.** A described key's value lives in the account's store (`vallis-secret`, see `deploy/secrets-store.md`).
An organization key is made by the administrator for the named employees' public keys
(`vallis-secret grant NAME --to <recipients> --out <file>`), the file is brought to the employee's server and taken
with `vallis-secret receive <file>`; an employee's own key is asked with `vallis-secret ask NAME`. When `token_env` of an
MCP connection names a described key, Claude Code takes it from the store (`headersHelper`), Codex still reads the
variable of the BB service. The installer puts the administrators' keys into `~/.config/vallis/admin.recipients`
and a pre-commit check of the workspace's git copy that refuses a commit with a stored value
(`vallis-secret leaks --git-staged`).

An extra connection on the owner's request is a line in `employee.yml` and a new run of the installer. The installer
writes the employee's MCP servers into `.mcp.json` (Claude Code) and `.codex/config.toml` (Codex) of the employee folder;
a file kept in git is not changed and the line says so.

## Spaces

Tools are what the agent uses; spaces are where it works (tracker, knowledge, drive, chats, repositories, mail).
A space only refers to what is described elsewhere — no addresses, keys or values here:

```yaml
# organization.yml
spaces:
  tasks:
    what: задачник команды
    kind: tracker                       # tracker | knowledge | drive | chats | repositories | mail | other
    via: mcp:tracker                    # mcp:<server> | tool:<tools.yml line> | connections:<name> | folder:<path> | groups
    to: all                             # or [employees]
    access: write                       # read | write: what was agreed; the check never writes to the system
    map: shared/knowledge/where.md#задачник   # where "what lies where" is described
    keys: [TST]                         # tracker only: prefixes of task keys («TST-7»); a case takes them from its text
    links: [https://tracker.example/task/]   # tracker only: how a task's address begins
# employees/<name>/employee.yml
spaces:
  exclude: [drive]                      # an organization space this employee does not get
  chats: {what: чаты и группы, kind: chats, via: groups, access: write}
```

A space is `ready` when what `via` refers to is installed (groups: the employee has groups) and its `map` file is
there; otherwise it takes the state of that line (`needs_login`, `needs_setup`, `error`) or `needs_setup` with
the reason. An excluded space is not listed. `what` and `reason` are words without paths or addresses.

## State

```
python3 setup.py tools status [--json] [--workspace <BB project folder>]        assistant or employee
python3 tools.py status [--json] --kind agents --account <agent> \
    --bb-user <account of the agents' BB> --bb-cli <bb> --bb-url <url>           an agent of the agents' BB (root)
```

`--json` prints (format 1; new fields may be added, existing ones keep their meaning):

```json
{
  "format": 1,
  "kind": "employee",
  "for": "support",
  "tools": [
    {"id": "image-gen", "what": "…", "kind": "plugin", "level": "platform",
     "state": "needs_login", "reason": "no login: …", "action": "log in the account that runs BB"},
    {"id": "mcp:tasks", "what": "https://tasks.example.com/mcp", "kind": "mcp", "level": "organization",
     "state": "needs_login", "reason": "the key is read from TASKS_TOKEN", "action": "set TASKS_TOKEN …"}
  ],
  "problems": ["organization.yml tools.exclude: telegram-projects is the base of the installation and stays"]
}
```

`"accesses"` lists the agent's own credentials from its store (`vallis-secret list`): `name`, `what`, `level`,
`source`, `state` — never values. It is what the agent answers «what accesses do you have» with (С43).

`"spaces"` lists the spaces of the installation (`id`, `what`, `kind`, `level`, `via`, `access`, `map`, `state`,
`reason`, `action`); empty for an installation without a description.

Every line of `tools.yml` is listed, then every MCP connection of the description, then every described key
(`secret:<NAME>`: `installed` — in the store and decryptable, `needs_setup` — not there yet, `error` — does not open). `state` is one of:

| state | meaning |
|---|---|
| `installed` | set up and working as far as the installer can check |
| `excluded` | not for this kind of installation, not added, or excluded by the organization or the employee |
| `needs_login` | installed, a login or a key is missing |
| `needs_setup` | not installed yet or needs a setting; `action` says what to do |
| `error` | the last installation attempt failed or a check found a fault; `reason` says why |

`problems` are mistakes in the description (unknown names, values instead of variable names). The installer prints the
same list as text at the end of every run.

### Reading public pages that need a browser

`web-reading-browsers` is a default tool for assistants and employees. It does not
use Chrome's signed-in sessions or change BB's interactive browser. Existing
installations can update only this tool as their BB Linux user:

```sh
python3 setup.py tools install --only web-reading-browsers --workspace /path/to/installation
python3 setup.py tools status --json --workspace /path/to/installation
```

The companion `web-reading` skill is shared by Codex and Claude Code. The CLI
wraps the official engines: `vallis-web scrapling URL`, `vallis-web obscura URL`,
`vallis-web obscura-stealth URL`. It reads one public page and emits bounded text;
no login, profiles, proxy configuration or server process. Scrapling leaves time
for client-rendered content to appear. Ordinary Obscura waits 20 seconds after
navigation and repeats the initial system DNS lookup once if the name does not
resolve. It does not retry the page or change DNS settings. A challenge page or
sign-in prompt is not a successful read.

- **BB:** Browser Automation is still the primary interactive browser, but its
  Chromium was denied by some of the public sites in the comparison.
- **Agent:** ordinary search/reading tools remain the first step; they do not
  reliably return pages whose content is client-rendered or unavailable to them.
- **Open source:** reuse Scrapling/Patchright and both Obscura builds. A stateless
  CLI works in both agents without introducing a persistent MCP process.
- **Platform glue only:** provide versioned installation, the skill and a single
  systemd unit name per account. A second page cannot start while that unit is
  running. The cgroup limits the whole browser tree to 1536 MiB, with no swap and
  a 110-second runtime limit. The wrapper will not launch without the limit.

Linux x86-64, Python with `venv`, and systemd with cgroup v2 are required. A
non-root service account needs a systemd user manager; if there is none, ask the
administrator to approve and enable lingering for that account before running
the installer. The installer does not change it. A root installation uses a
transient DynamicUser with the bundle mounted read-only and the owner's home
hidden. Chromium libraries missing from the host are downloaded from the OS
package repositories and extracted into the bundle, not installed into the OS.

The bundle is stored under `~/.local/share/vallis/web-reading/`; `current` points
at a revision. The installer switches only after an offline Chromium startup and
both Obscura version checks. For an update, back up the old `current` target, the
launcher and the skill; restore them together if validation fails. Keep only the
previous verified revision for rollback after acceptance. Update the version,
lock file and checksums with a platform release, not with a floating package upgrade.

### The agent's own browser with sign-ins (С133)

`persistent-browser` gives every assistant and employee its own browser, `vallis-browser`, with a profile on disk:
a sign-in made once stays for later conversations, a BB restart and a platform update. It needs the bundle of
`web-reading-browsers` (Patchright and its Chromium, no second download) and, for passwords, `vallis-secret`.

```sh
python3 setup.py tools install --only persistent-browser --workspace /path/to/installation
```

`--only commitments` installs `vallis-commitments` and `--only secrets-store` the credentials program the same way into
an existing assistant or employee. After an update of the plugin alone run them too: the plugin does not replace the
programs, and the acceptance names a program whose file is not of the release. Keys and stored values are not touched. With
`--workspace` pointing at an employee's folder of the organization copy, a remark such as an unknown field of the
description or nobody leading shared chats, is printed as a note and does not stop the line, as in the full setup;
a problem of the tools lists (a line that is not in tools.yml) still does.

- **Memory.** One browser per installation account: a transient systemd service `vallis-browser-<uid>` with the
  same 1536 MiB ceiling as `vallis-web`, no swap. It starts on the first command and stops after 120 seconds
  without commands (at most 30 minutes in a row); between tasks there is no browser process. Each conversation
  gets its own tab (up to 4).
- **Profile.** A user account: `~/.local/share/vallis/browser/profile` (folder 0700). A root installation: the
  browser runs as a systemd DynamicUser with the home hidden, the profile is its state directory
  `/var/lib/private/vallis-browser` (0700). Browser-session cookies are saved on stop and put back on start, as
  a person's browser restores the last session. The installer only copies the command: an update never touches
  the profile. `vallis-browser forget --site HOST` logs out of one site, `reset --yes` erases the profile — on a
  person's request.
- **Passwords.** `fill REF --secret NAME --site HOST` and `login` take values from the credentials store through
  `vallis-secret run`: the value goes from the store into the page and never into arguments, output or the
  model. The field must be a password field on the https page of exactly HOST (a frame on another host or `www.` is
  refused); values typed this way are cut from every reply, and there is no screenshot while a password is shown on the
  page. A store entry is typed only on the site it is kept for: a remembered sign-in says which, otherwise the first
  use says so with `--bind` (`secret-sites.json` next to the sign-ins, names only). `fill REF --new-password NAME
  --site HOST` makes the password of a new account and keeps it for that site. `login` remembers the site (store entry names, no values) in
  `~/.local/share/vallis/browser/logins.json` (0600); when the site has logged the agent out, `open` signs in
  again by itself. A captcha or a code is reported; the agent asks a person for what it cannot pass.
- **The agent's mail.** `vallis-browser mail` lists and prints the letters of the agent's own mailbox (`AGENTMAIL_API_KEY` in
  the store, or `~/.secrets/agentmail.key`). Told are the sender, the subject
  (not one that may carry a code) and the sites of the links; the text of a letter is not shown. The owner can have the whole
  of it in their own conversation. `fill REF --mail-code ID --site
  HOST` types the one clear code of a letter, only on the sender's own site; `open --mail ID --link N` opens its link. What
  a page opened by such a link says is not shown, only its elements by usual words; the next `open` starts a new page.
  The key goes to the mail service only.
- **What it does not do.** Own scripts on a page and the width of the window; to carry a card over there is `drag REF REF`.
- **Who uses it.** The profile is the installation account's; other accounts cannot read it, and nobody reads the
  profile folder directly. A guest conversation (a group, another person) uses the browser where the chat's working
  tools are on (С152). A tab belongs to its conversation, `--tab NAME` is one more tab of the same one. `--bind`,
  `--open-field`, `--user-secret`, `remember`, `forget`, `reset` and `status` work in the owner's conversation only: the program
  asks the platform whose conversation it is (`bb personal-assistant conversation`), and no answer is not the owner. The
  conversation is that of the agent the command runs under; from a terminal only `--check` works. Everybody the agent answers in such a chat can ask
  it to work on the sites it is signed in to.
- Public sites only. The browser always works behind its own local router: every connection of a page, also after a
  redirect or from a frame or a script, is resolved and checked there and goes to a public address or nowhere. A test stand may allow its own local site by a `host:port` line in
  `~/.config/vallis/browser-allow-hosts`.
