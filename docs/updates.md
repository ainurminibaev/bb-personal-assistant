# Update center: seeing (stage 2)

What every installation has, how it differs from the release of its ring, and where an update did not arrive — without
changing anything. Stage 2 of the update center; it installs and updates nothing. Code: `updates/`; command:
`vallis-updates` (`python3 -m updates` in the package); installed by `deploy/updates/install.sh`.

## Parts

| Part | What it is | Where |
|---|---|---|
| The list | `tools.yml`: every component with `scope`, `latest`, `probe`, `update`, `rollback`, `approval` | the platform |
| Release check | `vallis-updates check`: what the platform installs without a line is refused | before every platform release |
| Showcase | `keys.json`, `releases/<n>.json`, `channels/<ring>.json`, each with an OpenSSH signature `.sig` | a folder or an https address |
| Executor | `vallis-updates observe`: one pass over the server's installation profiles, by a systemd timer, under a lock | every server; `/etc/vallis/updates`, `/var/lib/vallis-updates` |
| Mailbox | `vallis-updates mailbox serve`: reports, the list of expected installations, the policy | the center's server, `127.0.0.1:38700` |
| Summary | `vallis-updates summary`: one line, the exceptions, one installation | the coordinator, the organization's administrator |

## Signatures and keys

`ssh-keygen -Y sign/verify` (OpenSSH), three namespaces: `vallis-updates-keys`, `vallis-updates-release`,
`vallis-updates-channel`. The **root key** signs only `keys.json` — the list of center keys and the revoked ones; it
lives off the servers, with the owner; servers keep its public half (`rootKey` of `server.json`). The **center key**
signs releases and channels. A channel carries a growing `generation` and `expires` 72 hours after `issued`; the
executor rejects a channel with a smaller generation than it has seen, an expired one, one signed by a key not in the
root-signed list, and one whose showcase `Date` header is more than 2 minutes from the server's clock. Rejection codes:
`channel-unreachable`, `channel-signature`, `channel-schema`, `channel-generation`, `channel-expired`, `clock`.

Published files have a closed schema (`updates/channel.py`: `check_release`, `check_channel`, `check_keys`): component
ids, versions, hashes, numbers and an https link to public notes — no free text, no names of installations.

```sh
vallis-updates keys new --out root --comment "vallis root"                  # on the owner's machine
vallis-updates keys new --out center --comment "vallis center 1"            # the center's account
vallis-updates keys publish --showcase DIR --root-key root --center c1=center.pub --generation 1
vallis-updates release zero --report stand-report.json --showcase DIR --center-key center   # release 0
vallis-updates channel publish --showcase DIR --center-key center --ring canary --release 0 --generation 1
vallis-updates channel verify --showcase DIR --root-public root.pub --ring canary
```

The zero release is what stands on the stand now: every installation-level line with a version, except backups, the
organization's description and system packages. Differences are counted from it.

## Installation profile and server file

Written by the installer (root), never taken from a message:

```sh
vallis-updates server --server srv-1 --organization org --showcase https://… --root-key /etc/vallis/updates/root.pub \
    --mailbox http://127.0.0.1:38700 --key-file /etc/vallis/updates/server.key
vallis-updates profile --name kit --id <permanent id> --organization org --role employee --ring canary \
    --account kit --workspace /var/lib/kit/org/employees/kit --runtime-dir /var/lib/kit/runtime \
    --bb-command /var/lib/kit/runtime/tools/node_modules/.bin/bb --bb-env BB_SERVER_URL=http://127.0.0.1:38890 \
    --backup-stamp '/var/backups/kit/*.tar.zst' --mailbox-key-file /etc/vallis/updates/kit.key
```

`mode`: `off` (not looked at), `observe` (stage 2), `ask` (a later stage) and `auto` (one line
updates itself, below). Rings: `stand`, `canary`,
`early`, `main`, `owner`.

## One pass of the executor

For every profile not `off`: read the ring's channel (above); probe every line of the list selected for the
installation's kind (`probe` of the line, run as the installation's account with its BB's PATH); compare with the
ring's release; list what stands in the platform's space outside the list (plugins not built into BB, programs in
`~/.local/bin` and `<runtime>/node/bin`, MCP servers of the workspace); check the settings with this version
(`tools.py check-form`); readiness. Then one report for the server: server-level lines, units `vallis*`/`bb-*`,
containers, `/opt` (all of `/opt` with `wide` — the stand), free disk and memory, NTP. Reports wait in
`/var/lib/vallis-updates/outbox` and go to the mailbox in order; on a failure the pause doubles from 1 minute to
6 hours. The last report of each installation stays in `last/`.

While an installer or a release holds one of the server's `busyLocks` (`vallis-updates server --busy-lock FILE`),
the pass is skipped: the observer reads `/proc/locks` and never takes that lock itself, so an installer's
`flock -n` is not refused because of it.

Row states: `match`, `behind` (with how many releases), `ahead`, `diverged`, `absent` (the line is selected, the
installation lacks it), `unpinned`, `not-in-release`, `unknown`. Readiness codes (closed list): the channel codes
above, `no-backup`, `stale-backup`, `config-refused`, `low-disk`, `low-memory`, `no-profile-account`.

Personal or someone else's things are named in `components-local.yml` of the installation's workspace — next to the
description when the team keeps it in git, or in `local/` when it is true of this machine only — and in the server's
`local` file: `local: [{name: …, why: …}]`. The summary shows them as personal, not as a difference.

`vallis-updates verify --report FILE` is the stand's composition check: anything outside the list or a selected line
that is absent — refused, with the reason.

## Mailbox

One key per party; the mailbox keeps only sha256 of keys and sets the time of receipt itself.

| Party | May |
|---|---|
| installation | `POST /v1/report` — its own report and start mark; `GET /v1/policy` |
| server | `POST /v1/report` — its server's report |
| installer | `POST /v1/installations` (add, returns the installation's key), `POST /v1/installations/remove` |
| admin | `GET /v1/summary`, `GET /v1/fleet` — its own organization |
| center | the same for every organization kept here |

```sh
vallis-updates mailbox key --db /var/lib/vallis-updates-mailbox/mailbox.db --party installer --organization org
vallis-updates mailbox register --url http://127.0.0.1:38700 --key-file installer.key --id <id> --name kit \
    --ring canary --server srv-1 --out /etc/vallis/updates/kit.key
```

## Summary

```sh
vallis-updates summary --url http://127.0.0.1:38700 --key-file admin.key           # line + exceptions
vallis-updates summary … --detail kit                                              # one installation or server
vallis-updates summary … --line                                                    # one line
vallis-updates daily --db … -- <command that delivers one line on stdin>           # daily line to the administrator
```

An installation stays in the summary until it reaches its release or is removed from the list. One without a report
for more than 26 hours (by the mailbox's time) and one listed but never reported are both «нет отчёта». Long groups are
cut with a count; outside-the-list findings are grouped by name with the number of installations.

## Switching observation on

Per installation, after the coordinator's word: the first employee, three days, then the next; the owner's assistant
on the shared BB — by the owner's own word. `deploy/updates/install.sh` puts the code and the units with the timer
stopped; `--enable` starts it; `--mailbox` adds the mailbox; `--remove` takes it all away (state and profiles stay).
The executor runs with `Nice=15`, idle I/O, 25% CPU, 700 MB memory.

## The copy before an update

An update by hand makes a copy to go back to, and the next accepted update removes it: one copy per installation, plus the one of an
update that is going on. As root on the installation's server, from the new release:

```sh
python3 setup.py update-copy make --account <user> --data <BB data folder> --workspace <agent's folder> \
  --to-bridge <version>:<commit> --to-platform <version>:<commit> [--rollback <home>/rollback-<version>] [--bb-url <url>] [--project <id>]
# install the bridge, then the platform
python3 setup.py update-copy accept --account <user>     # or, after going back: undone
python3 setup.py update-copy list
```

- `make` runs the acceptance and remembers its red lines, copies the databases of the bridge, the schedules and BB, the data of the plugins, the
  settings of the agents, the cases. It refuses when there is no room for two copies or an earlier update is unfinished. A copy whose making
  was killed is removed by the next `make`. The copy lies in `/var/backups`, closed to everybody but root.
- `accept` checks that the promised versions stand, opens the copy, runs the acceptance itself and removes the previous copy only when nothing
  is worse: no new red line, and no check that had an answer before and has none now (`programs` may wait for its next runs). A line a person
  has read and leaves is named: `--known <check>`. When a failed update was mended by newer versions, name them: `--to-bridge`, `--to-platform`.
- `undone` removes the copy of a failed attempt when the former versions stand again. The previous copy stays.
- A copy is known by `made-by-update.json` in it, not by its name. A folder without it, a link, a folder of another installation or of another
  place is never touched. An interrupted removal is finished by the next `accept`.

There are two archives with paths from the root of the disk: `files.tar`, and `programs.tar` with the files of the former versions, which BB
deletes when it replaces them. Unpack both as the account, never as root: `tar -xf - -C / < files.tar`. The databases go back while BB is
stopped. A `bb.db` put back without `programs.tar` names versions that are not on the disk, and BB shows the plugins as missing.
`programs.tar` has the bridge and the platform only. When another plugin was updated after the copy, the returned `bb.db` names its former
folder too, and that plugin is shown as missing. So before the databases go back, write down `bb plugin list` and compare it with the table
`plugins` of the `bb.db` in the copy (`id`, `version`, `root_dir`). After BB starts, bring each such plugin to the version that stood before the
way back: `bb plugin update <id>`. It refuses with «current» when there is nothing newer than the missing version; then the plugin needs a newer
release. Never `bb plugin remove` it: that deletes its settings, secrets and files. Of a `bb.db` over 1 GB the copy has only the tables of the plugins,
`bb-plugins.db`: BB's own database then stays in its place, the former versions are put back by `bb plugin update`, and a lost setting or
record is taken from the copy row by row. Never put `bb-plugins.db` in the place of `bb.db`.

From 0.4.79 to an earlier version, before the platform is replaced, empty the agents' ranks: the earlier guard does not know them.
`bb plugin config telegram-projects set seniorAgents ""`, and the same for `juniorAgents`. The next setup of 0.4.79 writes them again.

## Plugins that only carry skills follow their tag

A plugin of ours that is nothing but skills is brought to its newest tag without a person, in every mode but `off` (`updates/skills.py`).
It has nothing to do with the mode `auto` below. Which plugins: the lines of the list from our repositories whose files, both of the
version that stands and of the one that comes, are only skills by what is inside: an empty server entry, nothing else in the manifest,
no dependencies, neither of npm nor asked of Codex, no scripts of npm, no build brought along, no links, no skill that gives itself permissions or hooks, or runs a command
when it is opened; and for which BB keeps no records, settings, schedules, files or secrets. Everything else waits for a person.

1. The newest tag within the range of the list. The profile's `skills` says when: `first` takes it at the next pass, `next` (the default)
   when it works at the first one on this server, or 12 hours after it was seen; `off` never.
2. No turn is running and no installer. Then `bb plugin update --range <the list's>`.
3. The version, the commit that was looked at, the state, the other plugins, and every skill opened by BB.
4. Otherwise the previous version is put back, the version is not tried again on this server, and the `alert` command of the profile is
   called once. A break in the middle is finished or taken back by the next pass and by `recover`.

Servers do not tell each other: a version that failed on one is tried on another until its tag is withdrawn, and is taken back there too.

## The source of a plugin

An installed plugin gets new versions only from the source BB has for it. `setup.py` brings the source to the list by itself where the
plugin only carries skills and keeps nothing; it looks at the version that stands, not at the one that comes: it is started by a person and
takes what the list names. Both versions are looked at only by the executor. For the others `tools status`, the acceptance and the report say the difference. A range is changed with
`bb plugin update <id> --range`. The repository, the folder or the tag prefix change only by a removal and a new installation, and the
removal deletes the plugin's settings, records and schedules, so that is a person's decision.

## The line that updates itself: context-mode

The executor changes one line of the list without a person, and only where the installation's profile says `"mode": "auto"`
(`vallis-updates profile … --mode auto`; `observe` by default, and a repeated run of the installer keeps what stands). Which line it is
stands in the code (`SELF_APPLY` in `updates/apply.py`), not in the release: another line of a signed release changes nothing.

1. The release names the version and the print of its files (`artifact`: the sha256 of `SHA256SUMS` of the package). `release zero` takes
   both from the report of the stand, so a version that did not stand there cannot be named.
2. In the installation's window the package is put aside and compared with the print. Another package, a needed Node that is not there —
   the version is refused, nothing has been touched. Where BB has the plugin `context-mode-rollout` switched on, the line is left to it.
3. No turn may run. New turns are held in BB's own line (`bb concurrency-limit global 0`) and go on afterwards; a limit of 0 somebody else
   has set puts the update off. That no turn runs and that nothing was recorded is looked at again right before the replacement.
4. A snapshot (program, records, settings), the replacement by renaming, the check: the version, every file, the hooks, a record left by a
   trial call. Open sessions that run the old program are closed; their conversations go on with the next turn.
5. The snapshot is kept until the first record of a real turn. An error, or turns without records for 30 minutes, bring back the previous
   version with its records (a settings file somebody changed meanwhile stays as it is); **records made after the snapshot are lost then**. This version is not tried here again.
   This snapshot is not a backup of the installation. Where the owner has refused a backup (`backup: no`, `by: owner`), `no-backup` no longer
   holds the line back: with `mode: auto` context-mode is then updated without any other copy. Tell the owner so before the refusal is written.
6. A break (a restart of the server, a timeout) is finished by `vallis-updates recover`: after every pass, at the start of the server and at
   the start of the next pass; `setup.py` and the executor take the same lock of the
   installation's account, so neither starts in the middle of the other. Settings are put back only while nobody else could have changed them, or
   when the hooks are out of order without that and no new one was allowed meanwhile. It leaves the new version whole or the previous one whole, and gives the limit back.

**Hooks.** Codex runs a hook only after it is allowed. The hooks of context-mode are allowed by its own `setup`, for this account, and only
when the files are those of the release and the command is exactly ours. A changed command, changed files or a hook of anybody else are never
allowed by the executor, and a hook a person switched off stays off. The hooks of others that ran before must run afterwards, the guard of the
guest conversations first of all: Codex keeps a permission by the place in the list, so anything that would rewrite the list is refused. Hooks managed for the whole server (`/etc/codex/requirements.toml`) are not used: Codex does not notice a changed
file there, the file is common to all accounts of the server, and its strict mode would switch off the guard of the guest conversations.

**What is seen.** The row of the line has `watch`: the files, the hooks (`trusted`, `waiting`, `altered`, `absent`), the last record and
whether turns go on without records. The reasons (behind for more than a day, hooks not allowed, silence, a version that did not stand) are
in the summary; with `--alert COMMAND …` in the profile the owner gets each reason once, e.g.
`--alert bb telegram-projects send --person owner --text`. It is said again only after it closed and came back.
