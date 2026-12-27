import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { registerTelegramIntegrationTools } from "../integrations/tools.ts";

test("registerTelegramIntegrationTools registers 8 clean tools, enforces caller identity, and returns needs_setup for both cases", async () => {
  let silent = false;
  const tools = new Map();
  const calls = [];
  const dmSent = [];

  const agents = {
    registerTool(def) {
      tools.set(def.name, def);
    },
  };

  const bridge = {
    resolveCaller: async (threadId) => {
      if (silent) throw new Error("BB request timed out");
      if (threadId === "thr_alice") {
        return {
          threadId: "thr_alice",
          rootThreadId: "thr_alice",
          chatKind: "person",
          chatId: 10002,
          topicId: 0,
          telegramUserId: 10002,
          isOwner: false,
          isAdmin: false,
          hasBotAccess: true,
          installKind: "employee",
        };
      }
      if (threadId === "thr_group") {
        return {
          threadId: "thr_group",
          rootThreadId: "thr_group",
          chatKind: "group",
          chatId: -100777,
          topicId: 0,
          telegramUserId: 10002,
          isOwner: false,
          isAdmin: false,
          hasBotAccess: true,
          installKind: "employee",
        };
      }
      return null;
    },
    sendDm: async (uid, text) => {
      dmSent.push({ uid, text });
      return { ok: true };
    },
  };

  const transport = {
    async call(action, caller, params) {
      calls.push({ action, caller, params });
      if (action === "start_connect") {
        return { ok: true, result: { url: "https://tg.example.test/connect#tok", expires_in_seconds: 900 } };
      }
      if (action === "read_history" && params.chat_id === -100999) {
        return {
          ok: false,
          error: {
            code: "not_connected",
            message: "Personal Telegram account is not connected.",
            needs_setup: true,
            setup_reason: "not_connected",
            mode: "personal",
            can_setup: true,
          },
        };
      }
      if (action === "execute_write" && params.chat_id === -100500) {
        return {
          ok: false,
          error: {
            code: "chat_write_denied",
            message: "Write permission is not enabled for this chat.",
            needs_setup: true,
            setup_reason: "missing_permission",
            missing_permission: "write",
            mode: "personal",
            can_setup: true,
          },
        };
      }
      return { ok: true, result: { ok: true } };
    },
  };

  const { registry } = registerTelegramIntegrationTools(agents, bridge, transport);
  assert.deepEqual(registry.list().map((p) => p.id), ["telegram"]);
  assert.deepEqual([...tools.keys()].sort(), [
    "tg_account_connect",
    "tg_account_delete",
    "tg_account_disconnect",
    "tg_account_download",
    "tg_account_permissions",
    "tg_account_raw_call",
    "tg_account_read",
    "tg_account_send",
    "tg_account_status",
  ]);

  // 1. Connect from a group delivers the one-time link strictly to DM, never returning raw URL to group
  const connRes = JSON.parse(await tools.get("tg_account_connect").execute({ mode: "personal" }, { threadId: "thr_group" }));
  assert.equal(connRes.ok, true);
  assert.equal(connRes.result.delivered_to_dm, true);
  assert.equal(connRes.result.url, undefined);
  assert.equal(dmSent.length, 1);
  assert.equal(dmSent[0].uid, 10002);

  // 2. Spoofed userId/ownerId in LLM args is stripped before reaching transport
  await tools.get("tg_account_status").execute({ mode: "personal", userId: 10001, owner_id: 10001 }, { threadId: "thr_alice" });
  assert.equal(calls.at(-1).caller.telegramUserId, 10002);
  assert.deepEqual(calls.at(-1).params, { mode: "personal" });

  // 3. Both needs_setup cases propagate cleanly to the agent (not_connected & missing_permission)
  const notConn = JSON.parse(await tools.get("tg_account_read").execute(
    { operation: "read_history", mode: "personal", chat_id: -100999 },
    { threadId: "thr_alice" },
  ));
  assert.equal(notConn.ok, false);
  assert.equal(notConn.error.needs_setup, true);
  assert.equal(notConn.error.setup_reason, "not_connected");

  const missingWrite = JSON.parse(await tools.get("tg_account_send").execute(
    { mode: "personal", chat_id: -100500, text: "Hello" },
    { threadId: "thr_alice" },
  ));
  assert.equal(missingWrite.ok, false);
  assert.equal(missingWrite.error.needs_setup, true);
  assert.equal(missingWrite.error.setup_reason, "missing_permission");
  assert.equal(missingWrite.error.missing_permission, "write");

  // 4. Unbound thread is rejected cleanly
  await assert.rejects(
    () => tools.get("tg_account_status").execute({}, { threadId: "thr_unbound" }),
    /caller_not_bound/,
  );
  // 5. The bridge gave no answer: not «unbound», and nothing is done
  silent = true;
  await assert.rejects(
    () => tools.get("tg_account_status").execute({}, { threadId: "thr_alice" }),
    /bridge_unavailable: .*Repeat in a minute/,
  );
});

test("setup link is DM-only in both places; delivery outcome is truthful", async () => {
  const tools = new Map();
  const sent = [];
  const link = "https://setup.example.test/connect#unit-fixture";
  let delivers = true;
  let publicOrigin = new URL(link).origin;
  registerTelegramIntegrationTools({registerTool: tool => tools.set(tool.name, tool)}, {
    resolveCaller: async threadId => ({threadId, chatKind: threadId === "thr_dm" ? "person" : "group", telegramUserId: 102}),
    sendDm: async (uid, text) => { sent.push({uid, text}); return {ok: delivers}; },
    publicOrigin: () => publicOrigin,
  }, {call: async action => action === "start_connect"
    ? {ok: true, result: {url: link, expires_in_seconds: 900}}
    : {ok: false, error: {code: "personal_dm_only", needs_setup: true, mode: "personal", can_setup: true}}});
  const connect = (threadId) => tools.get("tg_account_connect").execute({mode: "personal"}, {threadId});
  const dm = await connect("thr_dm");
  assert.equal(dm.includes(link), false);
  assert.equal(JSON.parse(dm).result.delivered_to_dm, true);
  assert.equal(sent[0].uid, 102);
  assert.ok(sent[0].text.includes(link));
  delivers = false;
  const refused = await connect("thr_group");
  assert.equal(refused.includes(link), false);
  assert.equal(JSON.parse(refused).error.delivered_to_dm, false);
  delivers = true;
  const read = await tools.get("tg_account_read").execute({operation: "read_history", mode: "personal"}, {threadId: "thr_group"});
  assert.equal(read.includes(link), false);
  assert.equal(JSON.parse(read).error.needs_setup, true);
  assert.equal(JSON.parse(read).error.delivered_to_dm, true);
  assert.deepEqual(sent.map(x => x.uid), [102, 102, 102]);
  publicOrigin = "https://other.example.test";
  const wrongOrigin = await connect("thr_dm");
  assert.equal(JSON.parse(wrongOrigin).error.code, "setup_dm_not_delivered");
  assert.equal(wrongOrigin.includes(link), false);
  assert.equal(sent.length, 3);  // never publish another instance's setup URL
});

test("setup distinguishes private chat from group and reports only safe delivery reasons", async () => {
  const tools = new Map();
  const link = "https://setup.example.test/connect#unit-fixture";
  let reason = "send_unconfirmed";
  let sendThrows = false;
  let starts = true;
  registerTelegramIntegrationTools({registerTool: tool => tools.set(tool.name, tool)}, {
    resolveCaller: async chatKind => ({chatKind, telegramUserId: 102}),
    sendDm: async () => {
      if (sendThrows) throw new Error(`Attempt to send ${link}`);
      return {ok: false, reason};
    },
    publicOrigin: () => new URL(link).origin,
  }, {call: async action => action === "start_connect"
    ? starts ? {ok: true, result: {url: link}} : {ok: false, error: {code: "timeout", message: "Timed out"}}
    : {ok: false, error: {code: "needs_setup", needs_setup: true, mode: "personal", can_setup: true}}});
  const invoke = async (tool, threadId, extra = {}) => {
    const raw = await tools.get(tool).execute({mode: "personal", ...extra}, {threadId});
    assert.doesNotMatch(raw, /unit-fixture/);
    const res = JSON.parse(raw);
    assert.equal(res.ok, false);
    assert.equal(res.error.delivered_to_dm, false);
    return res.error;
  };
  for (const kind of ["owner", "person"]) {
    const dm = await invoke("tg_account_connect", kind);
    assert.equal(dm.code, "setup_dm_not_delivered");
    assert.equal(dm.delivery_reason, "send_unconfirmed");
    assert.match(dm.message, /already in the bot's private chat/);
    assert.doesNotMatch(dm.message, /open it/);
  }
  assert.match((await invoke("tg_account_connect", "group")).message, /open it and try again/);
  reason = "user_not_allowed";
  const denied = await invoke("tg_account_connect", "group");
  assert.equal(denied.delivery_reason, reason);
  assert.match(denied.message, /denied delivery/);
  assert.doesNotMatch(denied.message, /open it/);
  const readArgs = {operation: "read_history", chat_id: 114};
  const read = await invoke("tg_account_read", "person", readArgs);
  assert.equal(read.code, "needs_setup");
  assert.equal(read.needs_setup, true);
  assert.equal(read.delivery_reason, reason);
  assert.match(read.delivery_message, /denied delivery/);
  reason = `unexpected response for ${link}`;
  assert.equal((await invoke("tg_account_connect", "person")).delivery_reason, "send_unconfirmed");
  sendThrows = true;
  assert.equal((await invoke("tg_account_connect", "person")).delivery_reason, "rpc_unavailable");
  starts = false;
  assert.equal((await invoke("tg_account_read", "person", readArgs)).delivery_reason, "setup_start_failed");
});

test("personal Telegram writes stay blocked in a guest group with bot access", async () => {
  const tools = new Map();
  const calls = [];
  const group = {
    threadId: "thr_group", rootThreadId: "thr_group", chatKind: "group", chatId: -100777,
    topicId: 0, telegramUserId: 10002, isOwner: false, isAdmin: false,
    hasBotAccess: true, installKind: "employee",
  };
  registerTelegramIntegrationTools({registerTool: tool => tools.set(tool.name, tool)}, {
    resolveCaller: async threadId => threadId === group.threadId ? group : null,
    sendDm: async () => ({ok: true}),
  }, {call: async (action, caller) => {
    calls.push({action, caller});
    return {ok: true, result: {url: "https://setup.example.test/connect#unit-fixture"}};
  }});
  const tool = tools.get("tg_account_send");
  const args = tool.parameters.parse({mode: "personal", chat_id: -100500, text: "Not from a group"});
  const result = JSON.parse(await tool.execute(args, {threadId: group.threadId}));
  assert.equal(result.ok, false);
  assert.equal(result.error.code, "personal_dm_only");
  assert.equal(result.error.delivered_to_dm, true);
  assert.deepEqual(calls, [{action: "start_connect", caller: group}]); // no execute_write reaches the service
});

test("tg_account_raw_call goes to the service only from the owner's conversation, with method and params", async () => {
  const tools = new Map();
  const calls = [];
  const callerFor = (chatKind) => ({ threadId: `thr_${chatKind}`, rootThreadId: `thr_${chatKind}`, chatKind, chatId: 10001,
    topicId: 0, telegramUserId: 10001, isOwner: chatKind === "owner", isAdmin: false, hasBotAccess: true, installKind: "assistant" });
  registerTelegramIntegrationTools({ registerTool: (def) => tools.set(def.name, def) }, {
    resolveCaller: async (threadId) => callerFor(threadId.replace("thr_", "")),
  }, { async call(action, caller, params) { calls.push({ action, caller, params }); return { ok: true, result: { kind: "read" } }; } });
  const tool = tools.get("tg_account_raw_call");
  const args = { method: "messages.GetHistory", params: { peer: 7001, limit: 5 }, telegramUserId: 999, mode: "shared" };
  for (const kind of ["person", "group"]) {
    const res = JSON.parse(await tool.execute(args, { threadId: `thr_${kind}` }));
    assert.equal(res.error.code, "raw_call_owner_only");
  }
  assert.equal(calls.length, 0);
  const res = JSON.parse(await tool.execute(args, { threadId: "thr_owner" }));
  assert.equal(res.ok, true);
  assert.deepEqual(calls.map(c => [c.action, c.caller.telegramUserId, c.params]),
    [["raw_call", 10001, { method: "messages.GetHistory", params: { peer: 7001, limit: 5 }, mode: "personal" }]]);
});

test("tg_account_send edits a message with a new file from this thread; other attachment sources stay refused (С153)", async () => {
  const tools = new Map();
  const calls = [];
  const read = [];
  registerTelegramIntegrationTools({ registerTool: (def) => tools.set(def.name, def) }, {
    resolveCaller: async (threadId) => ({ threadId, rootThreadId: threadId, chatKind: "owner", chatId: 10001,
      topicId: 0, telegramUserId: 10001, isOwner: true, isAdmin: false, hasBotAccess: true, installKind: "assistant" }),
    readAttachment: async (threadId, input) => { read.push([threadId, input]); return { name: "new.png", data: "AAAA" }; },
  }, { async call(action, caller, params) { calls.push({ action, params }); return { ok: true, result: { message_id: 5 } }; } });
  const send = async (args) => JSON.parse(await tools.get("tg_account_send").execute({ chat_id: 7001, ...args }, { threadId: "thr_owner" }));

  const ok = await send({ action_kind: "edit_message", message_id: 5, file_path: "outputs/new.png", as_media: true });
  assert.equal(ok.ok, true);
  assert.deepEqual(read, [["thr_owner", { path: "outputs/new.png" }]]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].action, "execute_write");
  assert.deepEqual(calls[0].params.attachment, { name: "new.png", data: "AAAA" });
  assert.equal(calls[0].params.action_kind, "edit_message");
  assert.equal(calls[0].params.message_id, 5);
  assert.equal(calls[0].params.as_media, true);
  assert.equal("text" in calls[0].params, false);
  assert.equal("file_path" in calls[0].params, false);

  const source = { chat_id: 7001, message_id: 9 };
  for (const bad of [{ archive_attachment: source }, { connection_attachment: source }]) {
    assert.equal((await send({ action_kind: "edit_message", message_id: 5, ...bad })).error.code, "invalid_attachment");
  }
  assert.equal((await send({ action_kind: "forward_message", message_id: 5, file_path: "outputs/new.png" })).error.code, "invalid_attachment");
  assert.equal(calls.length, 1);
});

test("tg_account_delete sends delete_messages with the named chat; a guest group gets nothing deleted (С140)", async () => {
  const tools = new Map();
  const calls = [];
  const callerFor = (chatKind) => ({ threadId: `thr_${chatKind}`, rootThreadId: `thr_${chatKind}`, chatKind,
    chatId: chatKind === "group" ? -100777 : 10001, topicId: 0, telegramUserId: 10001, isOwner: chatKind === "owner",
    isAdmin: false, hasBotAccess: false, installKind: "assistant" });
  registerTelegramIntegrationTools({ registerTool: (def) => tools.set(def.name, def) }, {
    resolveCaller: async (threadId) => callerFor(threadId.replace("thr_", "")),
  }, { async call(action, caller, params) { calls.push({ action, params }); return { ok: true, result: { deleted: 1 } }; } });
  const tool = tools.get("tg_account_delete");
  assert.throws(() => tool.parameters.parse({ chat_id: 7001, message_ids: [] }));
  assert.throws(() => tool.parameters.parse({ message_ids: [5] }));
  const args = tool.parameters.parse({ chat_id: 7001, message_ids: [5], action_kind: "send_text" });
  const refused = JSON.parse(await tool.execute(args, { threadId: "thr_group" }));
  assert.equal(refused.error.code, "personal_dm_only");
  assert.equal(calls.length, 0);
  const res = JSON.parse(await tool.execute(args, { threadId: "thr_owner" }));
  assert.equal(res.ok, true);
  assert.deepEqual(calls, [{ action: "execute_write", params: { mode: "personal", chat_id: 7001, message_ids: [5], action_kind: "delete_messages" } }]);
});
