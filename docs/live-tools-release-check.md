# Release stand: a tool added after a conversation starts

Run on the designated release stand only, under its shared lock, on **BB 0.52.0 or later**. Repeat this gate for every BB version before deploying it. Record plugin SHAs, BB and provider CLI versions, timeline tool calls/results and evidence of the original conversation (a random marker from the first user message, not supplied on later turns).

1. On the baseline platform (before MCP and before the harmless candidate probe tool), start one thread per native provider: Codex and Claude Code. Have each remember a non-sensitive marker. Verify the tool is absent, and capture the BB thread ID and provider session ID. Also check a pre-existing native tool; leave the catalog enabled if testing the compatibility track.
2. Install the candidate without removing plugins or changing context. Run `bb thread stop <thread>` on each idle thread and then resume it with a normal turn. Ask the agent to invoke the new tool using **only** the `vallis` MCP server and repeat the marker. Verify real MCP tool calls and results in BB's timeline, the same provider session and BB thread IDs, and the marker. Do not clear, fork, compact or replace the conversation. Check that the old direct tool still works if present, and that a fresh control has only the MCP names (no duplicate direct names).
3. In an isolated, muted test group, make a guest Codex turn call `vallis` with Working tools on, and record a real result or the existing per-author refusal without any approval stall. In the same warm session turn Working tools off and ask for the same call: the server must return `working_tools_disabled` before any integration action. Test with two different authorized turn authors using distinct fixture results; supplying invented owner/thread identity in tool arguments must not change who is acting. A request without a key or with the thread field of the key changed is unauthorized. A bare authenticated request cannot execute a tool outside an active BB turn. Verify a guest child inherits group policy. No real Telegram content is needed for the probe.
4. Store sanitized logs, report each provider and each refusal separately, and restore the baseline. Do not log request headers or use credentials from a working employee. Mark any provider or case that could not be exercised unverified.

For a candidate that only introduces the MCP transport, use `tg_account_status` as a new **MCP** name absent before installation. If comparing tool additions independently of the transport, use a test-only probe registered in the same live registry on the stand, never a production special case.

## Telegram private-chat gate

Run in the muted **test bot's private chat**, not a working account or group. Use an existing Telegram-bound conversation with the catalog already attached, started before the release being checked. Keep thread and provider session IDs unchanged, and note the route used (Vallis MCP, legacy direct tool or native catalog). Also run a fresh private-chat control. Do not repair a failure by clearing either conversation.

1. Check that the seven `tg_account_*` tool schemas are accessible in that conversation, via Vallis MCP, directly or via native `tool_describe` (`bb/personal-assistant.<name>`): `connect`, `status`, `permissions`, `read`, `download`, `send`, `disconnect`. Run harmless `tg_account_status` and capture the actual tool call and result. Do not invoke write/disconnect just to check availability.
2. Ask the test bot to connect a personal account. Verify that `tg_account_connect` actually ran, returned `delivered_to_dm: true`, and the test user **received the one-time setup message in that same private chat**. A page returning HTTP 200, a model reply or a tool response alone does not count. On the stand, open it and verify the setup page; don't copy the URL or token into evidence, and don't enter real credentials. Record time, success and actual receipt without the link or token.
3. Exercise an unconfirmed/refused send on an isolated test configuration or transport fixture. Verify `delivered_to_dm: false`, a reason and no “open the private chat” prompt for a caller already in a DM. For automatic setup after `needs_setup`, verify the underlying setup reason is preserved and the delivery failure is reported separately. Never test a refusal by changing a working installation.

If either the tool availability or real private receipt is missing, mark this gate failed (unverified if it wasn't run). The result of the synthetic probe above is not a substitute.

## Compatibility

On BB 0.52.0+, native Codex and Claude Code get `vallis` through BB's session MCP contribution API. An already-loaded runtime does not get a new contribution until it restarts. Stop an idle runtime to pick it up without clearing the conversation. Other providers and older BB continue to select the native registrations. The native tools remain registered for saved provider sessions that already know them.

The compatibility fallback uses the platform's current tool definitions through native catalog tools carried by the conversation. Both platform and catalog must support the live route. The shell's thread environment is not trusted as author evidence: neither `bb tools call` nor Code Mode is an alternative. If direct, MCP and the native catalog are all absent, report the tool unavailable instead of treating it as a Telegram permission refusal.

## Why this route

1. BB's contributed MCP is the supported integration point: unlike native dynamic tools, BB can pass it again on Codex resume. Prefer it over a plugin-specific runtime restart or a new conversation.
2. Both providers already support HTTP MCP through BB; no edits to an agent's local configuration are required. The official MCP TypeScript SDK handles the stateless protocol. The platform owns only the route, thread authentication and adapter to the existing registry.
