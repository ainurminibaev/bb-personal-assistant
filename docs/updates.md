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

`mode`: `off` (not looked at), `observe` (stage 2), `ask` and `auto` (later stages). Rings: `stand`, `canary`,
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
The executor runs with `Nice=15`, idle I/O, 25% CPU, 300 MB memory.
