# The return page of a Google sign-in

A person signs an agent's Google account in from their own computer and copies nothing. One public address serves every
agent, so the Google application gets one more redirect URI once and for all.

    Google ──302──▶ https://platform.example.com/google/return?state=…&code=…      (relay: one nginx location)
           ──302──▶ https://agents.example.com/google/return#state=…&code=…        (the agent's own server)
                    the page posts the part after «#» to the receiver on 127.0.0.1 ──▶ token, login file, «Готово»

- The relay keeps nothing. It knows only labels and addresses from its own list, so it cannot send a browser anywhere else.
- To the relay the code comes in the address, so its log settings matter: `relay.nginx` keeps the address out of the
  access log of the location and of the whole site, and out of the error log at the level `error`. After «#», from the
  relay on, the code is not part of any request line: no other web server can log it, and there is no Referer.
- The app's secret and the PKCE key of the link never leave the agent's server; the code alone is useless.
- `state` is accepted once and until its term; another account or missing permissions are refused, nothing is saved.
- A stranger can open both addresses. Junk neither spends the link nor stops the receiver; a request has ten seconds,
  and at most 24 are served at a time.

## Set up

1. Google console, the application's web client → Authorized redirect URIs: `https://platform.example.com/google/return`.
   Its domain goes to Branding → Authorized domains first.
2. Relay: `relay.nginx` — part 1 into the `http` section, part 2 into the site; add a line per agent. Look for what the
   site already has: `error_page` (the files for 400, 414 and 494 must exist, or nginx logs the address as it looks for
   them), headers of its own, a proxy in front with its own log.
3. The agent's server: `agent.Caddyfile` next to its «My Telegram» page.
4. The agent's account: `~/.config/vallis/google-return.json` —
   `{"redirect": "https://platform.example.com/google/return", "label": "acme", "port": 8766}`.
   Agents of one server have different ports. The account needs a user manager that stays on (`loginctl enable-linger`), as the browser line does.
5. `google-connect link --page --email agent@example.com --workspace <project folder>` prints the link;
   `google-connect status` says what came of it. After a restart of the server a waiting link is gone: make a new one.

Off: remove the agent's line from the `map` (its links stop at the relay), then the rest in reverse order.
