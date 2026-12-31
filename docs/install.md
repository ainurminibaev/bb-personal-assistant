# Installing an assistant or an employee

Run the installer from the extracted platform release, on the BB host, with the BB CLI on `PATH`. A clean server is
prepared first with `deploy/server-setup.sh`.

## Personal assistant

```
python3 setup.py --machine <BB machine ID> --workspace <private folder> --language en
```

Then pair the owner with the bot as described in [README.md](../README.md).

## Employee from an organization repository

```
python3 setup.py --machine <BB machine ID> --organization <git URL> --employee <name> \
  --workspace <folder for the copy> --provider codex
```

- The copy contains the root files, `shared/` and `employees/<name>/` only; the BB project is created in
  `employees/<name>` and named after the employee (or `--name`).
- The installer prints one line per difference between `employee.yml` / `organization.yml` and the installation.
- Adding the next employee: a folder in `employees/`, its name in `organization.yml`, push, and the same command with
  the new name and its own `--workspace`.

## Employee with its own repository

```
python3 setup.py --machine <BB machine ID> --kind employee --workspace-repo <git URL> --workspace <empty folder>
```

This is the single-employee case and keeps working.

## Update

Run the same command again. With `--organization`, the copy gets the newest main by the same update the schedule makes
([organization.md](organization.md#updating-the-rules-by-schedule)), skill links are refreshed and the differences are
printed again; a change in `shared/` reaches the employee this way. With a new version in main, an edited file, a foreign
file in the way, own commits or a broken version stop the installer, and it names them. If updates of this copy are
paused (after a `rollback`) or the copy has the mark `.bb/hands-off`, the installer leaves its rules as they are and goes on.

When the platform plugin alone is updated (`bb plugin update personal-assistant`) and the release brings a new skill,
run `bb plugin reload personal-assistant` afterwards and check `bb plugin list`: until the reload BB may not know the
new skill, and the plugin shows `agent configure failed: … unknown skill id …` — conversations then get no skills of
the platform at all (seen with voice-breakdown in 0.4.5 and my-commitments in 0.4.7). The installer does this check
itself and reloads once; it prints the error if the reload did not help.

## Release candidates and mirrors

The installer expects the platform and the bridge from their release sources. To install from an already installed
release candidate or a local mirror, add `--keep-installed-sources`: the installed sources are kept as they are and only
their enabled state is checked.

## Rollback

Platform: reinstall the previous release through BB Settings → Updates. Organization copy:
`git -C <copy> reset --hard <previous commit>` and the same setup command. Memory, conversations and sign-ins are not in
the copy and are not touched by either.

A conversation knows a real edit of the rules by a mark made from a secret in the plugin's state (table `plugin_kv` of
BB's `bb.db`). After a rollback to a platform without the mark (0.4.66 and older) a conversation begun with it takes no
later edits, and restarting its agent does not help. It takes them again as soon as the platform is newer than 0.4.66;
until then leave the rules as they are, or go on in a new topic: that one takes them at once. If the secret itself is
lost, only new conversations take edits, so `bb.db` belongs to the backup and to a move to another server.

## Tools

On the first run the installer sets up every line of `tools.yml` that this installation gets (pictures, context-mode,
the rules-compatibility skill and hook, the browser, the agent's own mail skill) and prints the state of each line:
installed, excluded, needs_login, needs_setup or error, with what to do. Nothing is skipped silently. The same later:
`python3 setup.py tools status [--json] --workspace <BB project folder>`. A plugin that this server cannot read from
its source can be installed from a copy: `--tool-source <id>=<path or git source>`. Format and levels:
[tools.md](tools.md).

An assistant gets the knowledge base plugin; an employee does not. An assistant's BB also tells every thread how to
reach the owner through the active assistant conversation (`ownerContact` setting of the platform plugin).

To add or update just the public-page readers without reconfiguring an existing
installation, use [the targeted browser install](tools.md#reading-public-pages-that-need-a-browser). For a Linux
service account without a user manager, first check its user units and run the
explicit installer step from an administrator-owned copy of the release (it
refuses to proceed if it finds user units):

```sh
sudo python3 setup.py tools prepare-browser-user --account <bb-user>
```

If this step newly enabled lingering, roll it back with
`sudo loginctl disable-linger <bb-user>` after rolling back the browser tool.
Do not disable a manager that was already enabled before this installation.

## A new assistant and one carried over

A new assistant (`--kind assistant`) works with its owner only, in the private chat with the bot. Setup writes that it is new into
`local/installation.json` of the workspace before it installs anything, and gives no way on to pairing until the platform and the
bridge (0.9.133 or later) have both confirmed: `bb telegram-projects people-gate` answers `"required": true`. This version does not
open such an assistant to other people; the next one will.

An assistant installed before this record has none and works as it did; an update does not close anybody. Keep the file with the
workspace: it goes with its backup and its move. When it is lost or changed later, acceptance says so and it is put back from the copy.

Setup asks when the folder is not empty and has no record. `--first-install` is a new assistant, `--moved` an earlier one carried over
from another machine or folder: its cases, its list of projects or its bot must be there already, and its people keep their access.

A new assistant is held only by what it cannot answer without: a ready agent in BB, the bridge, the platform. The rest is listed at the
end with the command that adds it. Exit code 3 — the bot is not paired yet, 0 — it is. An employee, the agents' accounts and an assistant
carried over are measured in full before setup starts, as before; `setup.py completeness` measures every installation in full.

## Server services

Speech, the quick decision service and PDF are one per server and are set up by their own installers in `deploy/`
(as root, once per server); the assistant's or employee's setup uses them.

- **Voice of the bridge.** When the speech service is installed (`/usr/local/bin/voice-to-text`), setup points the
  bridge at it (`voiceRouterPath`); a working custom router is kept.
- **Speech router update.** A new release's router (formats, retries) without touching models, ports or units:
  `sudo deploy/speech/install.sh router`.
- **Quick decision key from another server.** The key goes from that server's service straight into this one, with no
  copy on disk: `ssh <server> 'sudo cat /var/lib/bb-decide/openai.key' | sudo deploy/decide/install.sh
  --openai-key-from - --openai-consumers <accounts>`. See [decide.md](decide.md).
- **PDF for one account.** `deploy/pdf/install.sh --prefix <home>/vallis-pdf` installs into that account's folder
  without root (a stand account, a second employee on the same server); put `<prefix>/bin` on that agent's PATH. The
  server-wide default is `/opt/vallis-pdf` with commands in `/usr/local/bin`.
- **A server where Telegram and OpenAI are closed** (it reaches them only through the organization's proxy):
  the quick decision service takes the proxy file through a drop-in — `sudo deploy/decide/install.sh --proxy-env
  <file with HTTPS_PROXY=…>` (`--proxy-env none` removes it). The local Telegram Bot API talks to Telegram's data
  centres over MTProto and has no proxy setting of its own: `sudo deploy/telegram-local.sh install --credentials
  <app file> --egress-proxy <file with PROXY_URL=http://[user:password@]host:port>` (or `egress --proxy <file>` for a
  running server) puts it into a docker network of its own whose TCP to public addresses goes through redsocks and
  the proxy; `egress --off` returns it to direct. Check: `getMe` through `http://127.0.0.1:8083` and
  `journalctl -u vallis-telegram-api-egress` showing connections to Telegram's addresses. My Telegram's service talks
  MTProto itself too: after its host step, `sudo deploy/telegram-local.sh egress --host-user vallis-tg-<instance>`
  sends that account's connections through the same redsocks (`--drop-host-user` returns it to direct). PDF installs on both
  Ubuntu 24.04 (Python 3.12) and 26.04 (Python 3.14).
- **Server exit through a VPN subscription** (row `vpn-egress`, a choice). Where the proxy path is unreliable, the
  server can go out through the organization's VPN subscription (VLESS Reality servers): `sudo deploy/vpn-egress/install.sh
  --subscription secret:<account>:VPN_SUBSCRIPTION_URL --auth-from-proxy-env /etc/vallis-proxy/<name>.env --fallback
  http://127.0.0.1:<reserve port> [--countries "England,Netherlands"] [--exclude "<country>"]`. The link lives only in
  that account's credentials store. The exit (xray, official release with its checksum) takes the proxy's port and its
  login, so BB, decide, the local Bot API and My Telegram keep their proxy file; move the previous proxy (a tunnel) to
  the reserve port first — the exit sends traffic there while the VPN server is dead (checked every 30 s). Every 30
  minutes the refresh keeps the current server while it answers, otherwise takes the first live one in the order of
  `--countries`. `--dry-run` only probes the subscription; `status`, `refresh`, `remove`. git on that server is set to
  send proxy credentials at once (`http.proxyAuthMethod basic`): xray closes the connection after 407.
- **Credentials store.** `vallis-secret` with `age` and `sops` comes with setup from their pinned releases; no system
  package is needed.
- **After a plugin update.** `bb personal-assistant tools` checks the tools again when its saved check is older than the
  loaded plugin; no BB restart is needed for the platform plugin's background work.

## My Telegram (assistant and employee)

My Telegram uses a separate Linux systemd service. BB must run under a dedicated **non-root** Linux
account. On a shared host, use one named instance per BB account and one HTTPS hostname per instance.
A pre-existing single installation can continue without `--instance`, even alongside new named instances.
A BB UID cannot use two instances; do not rename a live instance or reuse its name for another employee.

1. Prepare the host with `deploy/server-setup.sh`. An already prepared Ubuntu host needs `python3-venv` for
   this step. Choose a dedicated public HTTPS hostname for each wizard (no path or custom port).
2. An administrator runs the host step from a **verified platform checkout not writable by the employee**.
   For example, to prepare two employees on the same host:

   ```sh
   sudo /usr/bin/python3 setup.py telegram-integration \
     --instance employee-one --bb-user employee-one --public-origin https://telegram-employee-one.example.org
   sudo /usr/bin/python3 setup.py telegram-integration \
     --instance employee-two --bb-user employee-two --public-origin https://telegram-employee-two.example.org
   ```

   On the first run, each command prepares private files and exits nonzero if the Telegram **application**
   credentials are not yet valid. It does not activate that socket. Use approved secret delivery to put
   `TELEGRAM_API_ID=<integer>` and `TELEGRAM_API_HASH=<32 hex characters>` on separate lines in each
   `/etc/vallis-integrations/telegram-instances/<instance>/telegram-app.env` (`root:root`, `0600`).
   A single approved credential source can be copied into both separate files. Never copy `telegram.key`
   from one instance to another. Then rerun the same commands to activate both sockets.

3. Run normal `setup.py` for each employee **as the account that runs their BB**. The plugin, guest hook and
   status command all use the root-owned `/etc/vallis-integrations-clients/<UID>.json`; no shared environment
   variables or manual plugin socket setting are needed. For a trusted BB user that **already has** admin
   privileges the steps may be combined with `--telegram-public-origin <origin> --telegram-instance <name>`
   on the normal setup command. Only the host step then runs under sudo.
4. Add each printed site block to **existing Caddy**, validate and reload that configuration separately. Use the
   exact loopback port printed for each hostname; do not guess the ports or reuse one backend for both names.
   Named instances are allocated free ports in `18342–19341`, saved on disk and kept on rerun. The legacy layout
   uses `127.0.0.1:18341`. Setup does not install or configure a web server, obtain TLS certificates or open ports.
5. Check each local service and its public HTTPS route without logging in to Telegram:

   ```sh
   sudo -u employee-one /usr/local/bin/vallis-tg-status
   sudo -u employee-two /usr/local/bin/vallis-tg-status
   curl --fail --silent --show-error https://telegram-employee-one.example.org/connect -o /dev/null
   curl --fail --silent --show-error https://telegram-employee-two.example.org/connect -o /dev/null
   ```

   `python3 setup.py tools status --json --workspace <workspace>` as the respective BB account also checks its
   own socket (`state: installed`, reason starting with `ok`). `/connect` without a setup token does not start a
   sign-in. Agent tool calls additionally require the platform and bridge releases that support the trusted-caller RPC.

Named units are `vallis-tg@<instance>.socket` and `vallis-tg@<instance>.service`, running the service as the locked
`vallis-tg-<instance>` user. The socket at `/run/vallis-integrations/telegram-<instance>.sock` has mode `0600`
with the BB user as owner; the service checks the peer UID as well. State is private to the service at
`/var/lib/vallis-integrations/telegram-instances/<instance>` (`0700`). systemd passes the two credential files via
`LoadCredential`. Only the read-only, root-owned code and hash-pinned Python environment under
`/opt/vallis-integrations/telegram-releases/` are shared. Back up the UID binding, configuration, original key and
encrypted state securely for that instance. Rerunning does not rotate the key, erase state or restart an unchanged
instance. Changes to the release, origin or credentials can interrupt an in-progress wizard session.

For the old installation, omit `--instance` and use the same BB user and HTTPS origin as before. Its `vallis-tg`
user and units, `/run/vallis-integrations/telegram.sock`, `/var/lib/vallis-integrations/telegram` and
`/etc/vallis-integrations/telegram-app.env` stay in place; no migration is required. Add `--instance` only for a
new BB account, not to switch an existing legacy account.

### An installation that already has a Telegram session (move it in)

An assistant whose own scripts already use a Telethon session file can move that session into My Telegram
instead of signing in again: no new device, no QR, nobody at the phone. The session then has one client — the
service — and the scripts call it with `/usr/local/bin/vallis-tg-call <action> < params.json`, acting as the owner.

```sh
# 1. Stop everything that opens the session file (scripts, schedules); nothing may hold it open.
# 2. Move it in (on the same server; the file is renamed aside with mode 000, not copied):
sudo /usr/bin/python3 setup.py telegram-integration --instance pa --bb-user <bb-user> --no-sign-in \
  --import-session /path/to/owner.session --app-credentials-from /path/to/.env --all-chats
# 3. Switch the scripts to vallis-tg-call and start the schedules again.
```

- `--no-sign-in`: no sign-in page, no public origin, no Caddy site; the client binding has `publicOrigin: null`.
- `--app-credentials-from`: the application id and hash the session was created with (`TG_API_ID`/`TG_API_HASH` or
  `TELEGRAM_API_*`); they go to the instance's `telegram-app.env` (`0600`) and are not printed.
- `--all-chats`: every chat of the account is open to the installation (a closed chat can still be closed one by one);
  without it the moved-in connection is default-deny like a wizard connection. Account-wide maintenance
  (`reactions_cleanup`) needs it.
- `--allow-root-bb`: when BB itself runs as root. The service then keeps one connection and one tool, but cannot hide
  the session from root — which could already read the file.
- The import refuses while any process holds the file open, and the service is stopped while the session moves.
  A moved-in connection is not logged out from a chat (`disconnect` refuses); `installation_owner` tells the
  installation's own scripts whose session it is.

Rollback gives the same session back (no log-out, no new sign-in): stop what uses `vallis-tg-call`, then

```sh
sudo /usr/bin/python3 setup.py telegram-integration --instance pa --bb-user <bb-user> --no-sign-in --give-back-session
```

It disables the instance's socket, stops the service, deletes the stored connection, renames the file back with its
old mode and removes the BB account's binding. Then return the scripts of the previous version.

### Disable or roll back My Telegram

1. Remove only the affected My Telegram site block from Caddy; validate and reload.
2. Disable and stop only the affected units, for example `sudo systemctl disable --now vallis-tg@employee-one.socket`
   then `sudo systemctl stop vallis-tg@employee-one.service`. For the legacy installation omit `@employee-one`.
   Do not stop BB or the Telegram Bot API service.
3. Keep the UID binding, credentials, UID and state for recovery. Do not remove the shared templates, status
   helper or runtime while another instance uses them. Cleaning up Telegram device sessions or permanently
   deleting credentials/data is a separate, explicitly authorized operation.
4. To roll back a named instance, rerun its host step from a verified release that supports `--instance`.
   An older single-instance-only installer cannot manage named instances; leave the named units disabled if
   rolling back before multi-instance support. A legacy instance can be restored by rerunning the earlier host
   step with the same BB user and public origin.

## Google Drive, Docs and Sheets

As the agent's account, with the OAuth app keys in its credentials store (`GOOGLE_OAUTH_CLIENT_ID`,
`GOOGLE_OAUTH_CLIENT_SECRET`): `deploy/google/google-connect link --email <agent's address>` prints the consent link.
A person signs in to the agent's Google account, presses «Allow» and sends back the address of the localhost page it
opens; put it in a file and run `deploy/google/google-connect finish <file> --workspace <the agent's project folder>` at once (the code lives minutes). The
servers are workspace-mcp 2.5.0 and mcp-google-sheets 0.6.3, as on the owner's installation; `uv` must be on the
agent's PATH. If the app is in testing mode, the agent's address must be in its test users, and
`http://localhost:8765/` an allowed redirect URI of the client. Restart BB for running conversations.

## The guest guard

The guard must be allowed in Codex. `setup.py acceptance` checks this in the project folder and in the folders of
conversations with guests, and names the folders where something is left to do. To put and allow the guard, under the
employee's account:

```sh
python3 setup.py guest-guard --workspace <the agent's project folder> --account
```

`--account` covers every folder of the account, new code worktrees too; agents started there outside BB become guests.
`--account-off` goes back to the project folder only. It is refused where conversations live in folders of their own, and it
names the folders where the guard is to be put again. Another channel of the bridge is set up with `setup.py channel-folders`;
this command does not replace it. New settings apply to a conversation from its next session: run `bb thread stop <thread>`
when it is idle, its context stays.

An employee's server also keeps Codex hooks on for every account of it, also the ones that run no agent: `[features] hooks = true` in
`/etc/codex/requirements.toml`. A new server gets it from `deploy/server-setup.sh`. On a server set up earlier the administrator
runs this once, before `setup.py acceptance`, which checks it:

```sh
sudo python3 setup.py server-modules --account <user>
```

## Keys in guest conversations

A conversation with a group or with a person other than the owner uses no keys of the credentials store. If the work of an
employee in its groups needs one, the installation names it, as root, for the account that runs BB:

```sh
sudo install -d -m 755 /etc/vallis-guest-guard
echo '{"guestSecrets": ["TRACKER_API_KEY"]}' | sudo tee /etc/vallis-guest-guard/$(id -u <user>).json
```

The named keys work through `vallis-secret run <name> -- python3 …` (also `python`, `node`, `curl`; not a shell) and only in
chats whose data access opens the working tools. The file may already hold the organisation's tools (next section): then add the
line to it instead of writing the file anew. The agent
cannot change the file. Prefer a connection of the tool catalog, where the agent does not hold the key at all, and remove
the line once it is there. To take it back, remove the name from `guestSecrets`; it applies at once.
Do not delete the file while it names `guestThreads`: those conversations would get the owner's rights.

### The organisation's own working tools

An organisation may have commands and local sockets of its own that give work data. Name them, and they follow the chat's
"working tools" setting like the browser and the tool catalog: open where it is on, closed where it is off or the chat's
data access is "only this chat". A file with a key is for the command that reads it; a guest conversation does not open it
with either setting. The names live in the organisation's repository, in `guest-tools.json` of the employee's folder:

```json
{"tools": [{"name": "Доска: задачи и сроки", "what": "карточки, исполнители, просрочки", "commands": ["board-tasks"],
            "sockets": ["/run/board/board.sock"], "connections": ["board"], "keyFiles": ["/etc/board/token"]}],
 "service": ["as-agent"]}
```

`name` is what people read in the question about a chat's data access and what the agent sees in `bb personal-assistant tools`;
`connections` are MCP connections by their names in the configuration. `service` holds programs of the server that give no data of
the organisation. `setup.py acceptance` names every command of `/usr/local/bin`, connection and local socket the account can use
that is written in neither place and fails until it is written down. Flat `commands`, `sockets`, `keyFiles` without `tools` still work.

```sh
sudo python3 setup.py server-modules --account <user> --guest-tools <file>
```

A conversation people write to from another program may be named there too: `"guestThreads": {"thr_…": ["board-tasks"]}`. It is a guest
conversation, and of the working tools it has the named ones only: commands, and direct connections as `"connection:tracker"`; each must be written at one of the tools. A file without
`guestThreads` leaves the named conversations as they are, an empty `{}` takes them away. The acceptance fails when the server has other conversations than the organisation's file, or a field nobody reads.
A new conversation of that program gets a new number: write it down here again.

The command puts them into the same file of root, next to `guestSecrets`, and applies at once; repeat it after a change. Keep
a socket in its own folder under `/run` and a key outside the folders agents work in, and give commands names that are not
ordinary words: a line that prints the name counts as using it. The command
checks the list before writing and replaces the file as a whole. A list that cannot be read stops commands in guest
conversations until it is corrected: the owner gets one line about it within a minute, and `setup.py acceptance` names
what is wrong.

### The keys of the connections

A connection's key is for the connection. The guard finds the key files itself in the lists of connections
(`.bb/tool-sources.json`, `.mcp.json`, `.codex/config.toml`) and keeps them, the lists, the account's SSH folder and its stores
of credentials closed in every conversation but the owner's private one. `keyFiles` above adds what no list names. Values belong
in a file, not in the list. A key file in the agent's working folder also closes a search over the whole folder: keep it outside.
For the catalog's sources, as the agent's account:

```sh
python3 setup.py connection-keys --root <the agent's folder> --dry-run   # what will move
python3 setup.py connection-keys --root <the agent's folder>             # to ~/.config/vallis/keys; --back undoes it
```

The order is Tool Catalog 0.4.3, the platform, then the keys; going back, the keys first. Commit the changed list. The acceptance
row `connection_keys` names every connection and what is wrong with the place of its key.

Git in a guest conversation reaches a repository over SSH only if the organisation names it in `guest-tools.json`:
`"gitRemotes": ["git@git.example:team/handbook.git"]`. Repositories over HTTPS and local ones need nothing. An older guard does not
know this field and closes the guest conversations, so update first and add it after; going back, take it out first.

A program in the agent's folder that reads a key itself is not started from a guest conversation: name it among the working
commands of `guest-tools.json` or make it a connection. An archive, a patch or a copied folder goes into a folder of its own
there (`-C new`, `-d new`), not over the folder where the lists of connections lie.

## A second employee on the same server

- `deploy/server-setup.sh <user> <port>` with a free port pair: `<port>` for the server, `<port>+1` for BB's host
  daemon (the first BB keeps 38886/38887). The installer requires a dedicated non-root Linux account
  and registers both ports in the host firewall before starting BB. See [BB port isolation](#bb-port-isolation).
- Without access to the organization's GitHub yet: give `--organization` a local copy (a git bundle cloned bare into
  the employee's home) and switch the copy's origin to GitHub when the access is given.
- The server's local Telegram Bot API (one per server): the employee's account gets only passage (`--x`) on its data
  folders and read access to its own bot's folder (ACL with defaults), never the group of that server; set
  `telegramApiRoot` and `telegramLocalRoot` of its bridge like the first employee's.
- Codex login: its own login is the default; a copy of another employee's `auth.json` works only on the owner's word
  and both must be checked after the next token refresh (about 8 days after the last one).
- Mail: an inbox of its own (AgentMail); the key goes into its credentials store.
- Quick decisions: `sudo deploy/decide/install.sh add-consumer <user>` — the account joins the ones allowed to use
  the service's OpenAI key (the others stay; a copy of decide.env is kept; the service restarts). Without it
  `vallis-decide` answers «not allowed for this account» and the bridge silently picks no reactions and topic icons.
- The bridge's list of the organization's bots (`agentBots`): the other employees' bots, so their messages in groups
  are accepted.
- Bot-to-bot communication: `sudo deploy/telegram-local.sh bots-talk --bb-data <its BB data folder>` (setMySettings
  can_communicate_with_bots; `switch --to local` does it too). The local Bot API server must be 10.5 or later —
  `sudo deploy/telegram-local.sh upgrade` recreates it from the pinned image, the previous container stays stopped as
  `vallis-telegram-api-prev` for a rollback. A bot with group privacy on sees another bot's messages only as an admin.

## BB port isolation

Port numbers and a loopback bind distinguish installations but do not authorize a local client. On Ubuntu
24.04 with cgroup v2, the installer configures nftables (`inet`, for IPv4 and IPv6). Only the owning
Linux UID and root can initiate local traffic to the BB service's TCP/UDP listeners, including ports
chosen dynamically by the host daemon. Non-loopback clients are denied. Replies to connections initiated
by the service are not filtered, so shared services such as the local Telegram Bot API can still respond.
Both configured BB TCP ports are also protected independently of the cgroup lookup.

BB's systemd service sets `BB_SERVER_URL` and `BB_HOST_DAEMON_PORT` explicitly. A root-only helper and
registration in `/etc/vallis-bb-isolation/` resolve the service cgroup before every start. If the cgroup
lookup or atomic nftables transaction fails, BB does not start. Outside that service environment, use
the installed CLI with both variables set for the account. Bare CLI with no connection settings can still
pick the standard port, but the firewall denies it when it belongs to another account. These variables are
not an access control.

The employee's account keeps `/usr/sbin/nologin`. The service-only drop-in
`95-vallis-bb-service-shell.conf` sets `SHELL=/bin/bash` for BB's environment
probe (BB 0.52.0 checks this variable before the account shell). It does not
change passwd, grant SSH or sudo access, or modify the nftables isolation.
When checking an upgrade, verify the live BB process has this variable, the
account still reports `nologin`, and the service journal has no `nologin`
events from startup onward.

The filter applies to INET listeners in the service cgroup, not Unix sockets or services outside that
cgroup. Do not forward BB ports or grant employees `sudo` or network administration privileges. Verify that
any additional local sockets have appropriate permissions, and any remote route is separately authenticated.
When Linux closes an authorized TCP connection, a final ACK may come from a `TIME_WAIT` socket
with no UID visible to nftables. The fixed-port rules permit that ACK only for an already established,
assured loopback flow in its original direction. New connections and packets with a foreign socket UID
still fail the original UID check.

The classifier uses skb priority on loopback; check for host-local traffic shaping or any rules that rewrite
that field. It does not set skb mark or alter tables owned by agents, Docker or other services. A global
`nft flush ruleset` also clears the isolation: coordinate such maintenance, keep BB stopped until its own
tables are restored, and do not restart `nftables.service` as part of this install.

To migrate an existing instance, first record its pinned BB, Node and provider versions, the service and
its drop-ins, UID, listeners, and the firewall state in a root-only backup. Inventory proxies, extra
listeners and running work. In the approved window stop only that BB service, verify the port pair is free,
and run the pinned installer with the same account and port. It refuses to register an occupied pair or
one that overlaps another registration. Check owner and administrative access without dumping conversations.
On the hardened **test** instance verify denial from a different test UID (CLI, both fixed ports and every
dynamic listener). Recheck after a BB restart and, if a dedicated test host is available, after reboot.
Verify the approved normal reply path and the shared Telegram Bot API.

To roll back, first stop that instance. Restore its saved unit and drop-ins (and runtime if changed), then
restore its prior registration, helper and netfilter state. Do not flush the ruleset. Remove only the new
`inet vallis_bb_<uid>` table and that UID's `.conf` and `-activate` files if absent before. Leave shared
`inet vallis_bb_classify` in place while any other BB uses it; remove it only if no installations need it.
Reload systemd; an unprotected instance must not be restarted on a host shared with untrusted accounts.
Leave it stopped until isolation is restored or move it to a dedicated host. No data migration is needed.

## A confirmation code for the owner

`bb personal-assistant code-to-owner [--from <sender>] [--minutes N]` sends a code from the agent's own mailbox to the
owner's private chat only; the agent never sees it, a guest conversation cannot run it (С85).
