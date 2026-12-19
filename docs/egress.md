# Network exit by country

Some sites let in only visitors from their own country: from a server abroad they answer with a refusal, a block page
("disable the VPN"), a captcha, or drop the connection. An installation may name a **fallback exit** — the
organization's own server or proxy with an address of another country — and its tools then retry such a site through
it. The setting is optional and off by default: without it everything works as before.

## What the agent does

- `vallis-web` and `vallis-browser open` open a site directly first.
- When the site did not let the server in, they open it again through the exit and say so: `vallis-web` on the first
  line of its output, `vallis-browser` in a note on the page. The skills tell the agent to say so in its answer.
- A site that refuses is recognised by general signs only, never by one site's page: HTTP 403, 429, 451 and other
  unusual 4xx statuses; a short page that speaks of a captcha, a block, a VPN or the visitor's IP address; a reset or
  dropped connection.
- `vallis-browser` sends only the refusing site (and its subdomains) through the exit and remembers the site for a
  week; every other site stays direct. With an exit configured its Chromium goes through a small local proxy in the
  browser's own service that picks the way per site (the headless browser ignores proxy auto-config files).
  `vallis-web` decides per call.
- Without an exit, or when the exit does not answer, the agent says plainly that the site did not let it in.
- By hand: `--direct` (only from the server's address) and `--exit` (through the exit at once).

## The setting

One file of the installation's account, `~/.config/vallis/egress.json`, written by the installer:

```sh
python3 tools.py egress --country DE --exit-proxy socks5://127.0.0.1:1080 --exit-country RU --exit-name office
python3 tools.py egress           # the setting and whether the exit answers
python3 tools.py egress --off     # remove it: everything as before
```

In an organization the same fields go to `organization.yml` (every employee) or `employee.yml` (one employee; it
wins), and `setup.py` writes them on install; `egress: false` in `employee.yml` removes the setting:

```yaml
egress:
  country: DE
  exit: {proxy: "socks5://127.0.0.1:1080", country: RU, name: office}
```

The proxy is `socks5://HOST:PORT` or `http://HOST:PORT` without credentials: Chromium cannot pass them, and secrets
do not belong in this file. Keep the proxy reachable only from the installation's server — for example on
`127.0.0.1`.

## Reaching an exit: a reverse SSH tunnel

The organization chooses its own exit. A simple one that installs nothing on either side: a server in the needed
country opens an SSH connection to the installation's server and offers a SOCKS proxy there (OpenSSH's remote dynamic
forwarding, `ssh -R PORT` without a destination). It works even when the installation's server cannot reach the exit
server, only the other way round.

1. On the installation's server, a separate account with no login, and one line in its `authorized_keys` that allows
   nothing but this one listener (example address of the exit server: `203.0.113.10`):

   ```text
   restrict,port-forwarding,permitlisten="127.0.0.1:1080",permitopen="127.0.0.1:9",command="/bin/false",from="203.0.113.10" ssh-ed25519 AAAA... egress-tunnel
   ```

   `permitopen` points at a closed port, so the key cannot open connections into the server either.

2. On the exit server, a user service with its own key (`~/.config/systemd/user/egress-tunnel.service`; the user
   needs lingering so the service runs without a login):

   ```ini
   [Service]
   ExecStart=/usr/bin/ssh -N -T -i %h/.ssh/egress_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes \
     -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
     -R 127.0.0.1:1080 egress@192.0.2.20
   Restart=always
   RestartSec=15

   [Install]
   WantedBy=default.target
   ```

3. Check on the installation's server: `curl -x socks5h://127.0.0.1:1080 https://ipinfo.io/country` shows the exit's
   country, and `tools.py egress` says the exit answers.

Rollback: `tools.py egress --off`; stop the service on the exit server and remove the key line.
