# Vallis — self-hosted AI assistants and digital employees for Telegram

English · [Русский](README.ru.md)

Vallis is a platform on top of [BB](https://getbb.app): it gives you a personal assistant in Telegram, and your team digital employees with their own role, rules and access.

Ask your assistant on your phone to compare three options and sum them up. It can delegate the work to a Claude Code or Codex thread in the relevant BB project and send the answer back to the same Telegram chat. Open that conversation in BB to inspect the work or continue it at your desk.

This is an early release for owners of a self-hosted BB instance. Start with a private chat and a test project.

## What you can do

- Send a document with a question and get the result back in Telegram.
- Continue work in an existing project thread. Keep the project registry and personal instructions on your own machine.
- Give the assistant a one-off research task without creating another project.

## Install on your BB host

Allow 30–40 minutes: setup itself takes 5–15, the rest is signing the agent in and creating the bot. It needs up to 5 GB of disk. Tested on Ubuntu 24.04.

**What you get.** A Telegram bot that answers you alone, in your private chat. In a new installation groups, other people and other channels are closed; opening them comes in the next version.

1. **Install BB** 0.49 or later from [getbb.app](https://getbb.app) and sign in to Claude Code or Codex in **Settings → Providers**. If BB opens with a few welcome screens, you can go through them without turning anything on. You also need Node 24.15 or later (`node -v`), Git and Python 3 with two packages: `sudo apt install git python3-venv python3-yaml`.

   Run `bb machine list` in a terminal. If it says “command not found”, open **Settings → General → Command line** in BB, install **bb CLI** and open a new terminal. Take this machine's ID from the answer.

2. **Run setup.** Download the source archive of the latest version from [GitHub Releases](https://github.com/ainurminibaev/bb-personal-assistant/releases), extract it and open a terminal in that folder. Give the assistant a new working directory; keep it between releases.

   ```sh
   python3 setup.py --language en --machine <host-id> --workspace ~/my-assistant
   ```

   Setup asks a few questions about optional parts: if unsure, answer “no”, you can change it later. It then shows what will be downloaded and asks to confirm. At the end it asks for your numeric Telegram ID, which for example the bot @userinfobot shows: this is how your bot knows its owner. Some of setup's messages are in Russian.

   The last lines should say `ГОТОВ К ШАГУ 3` (ready for step 3). Exit code 3 is not an error here: the bot is not paired yet. The list above it, `Чего пока нет`, names what is not there; the bot answers without it.

3. **Create the bot and pair it.** In Telegram open @BotFather, send `/newbot` and copy the token. In the bot's settings there turn on **Threaded Mode** (topics in private chats): the bridge does not connect without it. In BB open **Telegram → Connection** and save the token. On the **General** tab turn on sync and chat and press **Save**. Then follow the owner pairing link.

4. **Write to the bot in your private chat.** The first message starts the conversation with the assistant; you do not create a thread by hand. Then run the command of step 2 again: it finds that conversation and connects the instructions to it. The end says `УСТАНОВКА ЗАКОНЧЕНА` (installation finished).

   Check: `bb personal-assistant doctor` answers “Coordinator and project verified”.

5. **Codex only: allow the conversation guard.** After the bot has answered once, in the folder of step 2:

   ```sh
   python3 setup.py guest-guard --workspace ~/my-assistant
   ```

   It keeps other people's conversations from managing BB. In a new installation the bridge keeps people out without it, so the bot works anyway. Allow it all the same: in the next version opening the bot to others will depend on this guard. If BB shows a “Codex hooks” card with `guest-thread-guard`, you can allow it there instead.

### What you can add later

The bot answers without any of this. Setup shows the same list at its end, with the commands for your machine; later run `python3 setup.py completeness --workspace ~/my-assistant`. After each item run the command of step 2 again.

| In the list | What it gives | How to add it |
|---|---|---|
| `web-reading-browsers`, `persistent-browser` (Linux) | the agent opens sites, signs in to accounts and reads pages | `sudo apt install python3-venv`, then once, as root: `sudo python3 setup.py tools prepare-browser-user --account <your account>`. The second command lets this account's services run while nobody is logged in |
| `context-mode` | large command output does not fill the conversation's memory | comes by itself when Node fits; otherwise setup names the reason and the command |
| `speech`, `pdf` | voice messages transcribed on your server, PDF documents | once, as root: `sudo python3 setup.py server-modules --account <your account>` |
| `decide` | the bot settles small things itself: which reaction to give, which icon a topic gets. Answers in the private chat do not need it | the same command with `--openai-key-from <file with the OpenAI key>`. The file must be readable by you only (`chmod 600`); setup copies the key into the service, and you can delete the file afterwards |
| `codex-cli` | Codex for the assistant, if you work on Claude Code and want it too | `npm install -g @openai/codex`, then sign in to it |
| `gh` | work with GitHub | `sudo apt install gh`, then `gh auth login` |
| `backup` | a backup copy | this version has no ready command: stop BB and save `~/.bb` and the assistant's folder. The copy holds keys and the bot's token: keep it like a password |
| `bb-isolation` | other accounts of the same server cannot open your BB. Not needed when the server is yours alone. It does not protect from people in Telegram | as root, [docs/install.md](docs/install.md#bb-port-isolation) |

### If something goes wrong

- `УСТАНОВКА НЕ НАЧАТА` (not started): nothing was installed; the same line says why and what to do.
- Setup was interrupted: run the same command, it goes on.
- The folder is not empty: setup asks whether the assistant is new or carried over from elsewhere. Without a terminal answer with `--first-install` or `--moved`. A move is accepted only if the earlier assistant's data is really there; its people then keep their access.
- `bb personal-assistant work`, the list of open work, answers only inside the assistant's conversation, not in a terminal.
- The original Telegram Projects plugin is already in BB: setup stops before any change, as both bridges use one plugin ID. See the [migration guide](BRIDGE-MIGRATION.md).

For versions before 0.2 use the [v0.1.9 instructions](https://github.com/ainurminibaev/bb-personal-assistant/blob/v0.1.9/README.md).

## Install a digital employee

A digital employee is the same platform with the `employee` setting: its own server user, bot, accounts and team rules. It answers every member of the groups it is added to and, after your approval, people in private chats.

1. On a fresh Ubuntu server, as root: `deploy/server-setup.sh <user> <port>`. It creates the system user with private folders, installs Node, BB and the agent CLI in the user's runtime and starts BB on localhost as a systemd service.
2. As that user, log the agent in (Codex or Claude Code).
3. Run setup with the employee settings. The workspace becomes a git copy of the employee's repository (role, team rules, connections), so changes it makes to itself are commits:

   ```sh
   python3 setup.py --kind employee --machine <host-id> --workspace ~/workspace/<name> \
     --workspace-repo <git-url> --provider codex --model <model-id> --inbox ~/telegram-inbox \
     --owner-telegram-id <id> --owner-name <name> --allow-guest-guard
   ```

   `--provider` and `--model` start one short check in the project; BB remembers them for new conversations. `--allow-guest-guard` turns on the conversation guard for the employee's whole account. The installer also turns off Codex's built-in ChatGPT apps for the account (`[features] apps = false`): their
   scheduled tasks run in ChatGPT's cloud, past the server and Telegram, and their mail, calendar and drive bypass the
   platform's guards; schedules go through `bb automation`. Back: `python3 setup.py codex-apps-off --remove`.

   Give other people access to the bot or add it to groups after the guard is on: `python3 setup.py acceptance --workspace ~/workspace/<name>` says so.
   If it does not, run `python3 setup.py guest-guard --workspace ~/workspace/<name> --account`, then restart the employee's BB.
4. Optional, for files up to 2 GB: one local Telegram server per machine, shared by every bot on it. As root:
   `deploy/telegram-local.sh install --credentials <file with TELEGRAM_API_ID and TELEGRAM_API_HASH>` (reuses a server
   that already runs), then for each bot `deploy/telegram-local.sh switch --bb-user <user> --bb-url http://127.0.0.1:<port>
   --bb-data <data dir> --bb-path <user's runtime PATH> --restart-unit <user>-bb`. Back to api.telegram.org: the same
   with `--to cloud` (Telegram accepts the bot there about 10 minutes later). Without it the bridge uses api.telegram.org
   with its usual file limits.
5. Create the bot, pair it and bind your private chat as in the steps above. The pairing code is good for the owner only, so the bridge gives none until it knows the owner's Telegram ID: with an organization it comes from `owner` in the passport and `people` in `organization.yml`, otherwise from `--owner-telegram-id <id> --owner-name <name>`. `--owner-first-to-send-by <person>` gives the bot to whoever sends the code first: an agent never chooses that itself, only at the explicit word of the person it names, and setup says in its report that this was chosen. For commits and PRs under the employee's own name, see [GitHub App](deploy/github-app.md).
6. Add the bot to a group and make it an administrator: otherwise Telegram shows it only replies and commands, not mentions. You receive a short message with what happens if nothing is changed and a three-step setup.

| Setting | Choices | When |
|---|---|---|
| Who may talk to it in a group | all members / only you and people with access | all members in a team group; only you with outsiders in the group |
| When it answers | on mention or reply / on anything addressed to it | mention by default; the second in a small group it runs |
| Group memory | shared / this group only | shared when only you are there; this group only when other people are |
| Private chats of people | off / on your approval | on when people need to work with it one to one |

## Organizations

Several employees of one organization are described in one private repository: `organization.yml`, shared rules and
skills in `shared/`, one folder per employee. See [docs/organization.md](docs/organization.md),
[docs/install.md](docs/install.md), [docs/migration.md](docs/migration.md) and the deployment schemes in
[docs/roadmap.md](docs/roadmap.md).

## If the bot stays silent

1. Open the coordinator in BB. Check whether it is waiting for an answer, reporting a provider limit, or already working on the message.
2. In BB's Telegram settings, check the bot username, owner pairing and both receiver switches. A private chat requires no project topics.
3. Run `bb personal-assistant doctor` on the BB host. Check the Telegram chat's selected thread against the coordinator, especially after a provider handoff.
4. Run `bb telegram-projects chat-status --json` locally. Check the pending queue and delivery errors. Keep the output private because it includes binding identifiers.
5. Check the provider's sign-in and quota on the execution host. When delivery is uncertain, check the original BB thread and the Telegram chat before repeating a task that changes data.

## Privacy and access

What is said of groups and participants is for a digital employee and for assistants installed before 0.4.76. In a new assistant groups are closed.

Every Telegram conversation is its own BB thread in the same project: your private chat, each group or topic, and (for a digital employee) each person you approved. All threads share the workspace, instructions, skills and connections. A conversation with anyone but you is a guest thread: `setup.py` installs a guard hook for Codex and Claude Code that keeps every tool there but blocks managing BB, reading other threads and opening the BB data directory. Codex runs a new or changed hook only after you allow it on the "Codex hooks" card in BB. The guard checks commands, not intentions; the agent instructions and acceptance scenarios cover the rest. [Hook details](hooks/README.md).

Connecting a personal Telegram account for old channel history is optional. Its session key grants account-wide access. Channel selection limits searches in the connector. The server operator controls the machine handling the session and the two-step verification password. For a shared Linux installation, give the coordinator access to the restricted search socket and keep the key under its own unprivileged account. [Private history service setup](telegram-account/PRIVATE-HISTORY.md).

## Several agents on one server

Agents run under their own Linux accounts in one agents BB, separate from the owner's BB: a wall (file rights and firewall), a scoped BB command tool, turns under the agent's account and a per-agent memory limit. Install order (Russian): [deploy/agents/README.md](deploy/agents/README.md).

## Updates

The installer also adds the **Knowledge Base** plugin from the `plugins/knowledge-base` folder of the same release. Its `root` setting is the base folder on the BB server, `~/knowledge-base` by default; an empty git base is created there on first use. Agents in any project search, read and add items with `kb_search`, `kb_read`, `kb_topics`, `kb_add`, and you can use `bb kb`.

Every installation (assistant, employee, agents BB) also gets the **Thread cleanup** plugin from `plugins/thread-cleanup`. Once a day, without a model turn, it archives finished sub-threads: last turn completed, result reached the parent or a person, no question, queue, schedule or live sub-threads, clean workspace, quiet for longer than 24 h. A task sub-thread leaves only when marked closed (`bb thread-cleanup task <id> closed`); an open task quiet for a week produces one line for the owner. The first run is a dry run. See and undo with `bb thread-cleanup status`, `log`, `restore <id>|--last-run`; the term and exemptions are in `bb plugin config thread-cleanup`.

All plugins track compatible Git release tags. For provider handoffs, use Personal Agent 0.2.3 or later with Telegram Bridge 0.9.21 or later. Update both components during the same maintenance window. Open **Settings → Updates** in BB or run `bb plugin outdated` to check. Apply the versions you want with the Update button. BB keeps the project directory separate from the plugin install.

For an existing v0.1.9 installation, first follow the [bridge migration procedure](BRIDGE-MIGRATION.md), then point the new installer at your existing working directory. Keep the original private chat and BB thread. Review any local overrides in your old project instructions.

The [Telegram bridge](https://github.com/ainurminibaev/bb-plugin-telegram-projects) has its own releases. It routes messages between Telegram and BB threads.

## How it is built

One platform, thin installations. A personal assistant and a digital employee are the same platform with different settings. An installation holds only a role, team rules, connections and settings; it has no code of its own.

A requirement raised by one installation is met in the platform: as a change for everyone or as a documented setting. Only what concerns one owner or one team stays in the installation. A manual fix on one host is not done until it is in the installer or the launch guide. A platform change reaches every installation with the same release.

## License

[MIT](LICENSE)

Setup creates local/agents-custom.md in the registered workspace only if missing. Keep local instructions there across updates and rollbacks. Before migrating an older installation, compare its files to the original release and preserve local changes. For OS-enforced read-only role files on Linux use an administrator-managed employee installation.
