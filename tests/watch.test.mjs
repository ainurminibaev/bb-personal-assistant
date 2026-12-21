import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { exampleUntil, watches } from "../watch-command.ts";
import { CAP_MS, POLL_MS, QUIET_MS, step } from "../watch.ts";

// С29: a thread subscribes to a person's answer in one Telegram chat. Invented chats, people and threads only.
const CHAT = -1001234, OTHER_CHAT = -1009999;
const T0 = Date.parse("2026-12-19T10:00:00Z");

function world({ callers = { "owner-chat": { isOwner: true }, "person-chat": { isOwner: false } }, title = "Пётр" } = {}) {
  const clock = { now: T0 };
  const chats = new Map([[CHAT, []], [OTHER_CHAT, []]]);
  const denied = new Set([OTHER_CHAT]);
  const sent = [];
  const archived = new Set();
  const parents = { "task-1": ["owner-chat"], "project-thread": [], "person-task": ["person-chat"] };
  const kv = new Map();
  const say = (id, { own = false, file = null, at = clock.now } = {}) =>
    chats.get(CHAT).push({ id, date: new Date(at).toISOString(), sender: own ? "Владелец" : "Пётр", text: `сообщение ${id}`, own,
      ...(file ? { file: { name: file } } : {}) });
  let failOnce = null;
  const polls = [];
  const reader = {
    // Like the service's watch_poll: messages after `seen`, from memory.
    async poll(w) {
      polls.push(w.id);
      if (failOnce) { const e = failOnce; failOnce = null; return e; }
      if (denied.has(w.chat)) return { ok: false, code: "chat_access_denied", message: "Access to this chat is not enabled.", fatal: true };
      return { ok: true, title, messages: chats.get(w.chat).filter(m => m.id > w.seen) };
    },
    async history(w, limit) {
      return { ok: true, title, messages: chats.get(w.chat).slice().reverse().slice(0, limit) };
    },
    async download(w, id) { return { ok: true, path: `/downloads/${id}.pdf` }; },
  };
  const api = watches({
    kv: { get: async k => kv.get(k), set: async (k, v) => { kv.set(k, structuredClone(v)); } },
    alive: async id => !archived.has(id),
    ancestors: async id => parents[id] ?? [],
    send: async (threadId, text) => { sent.push({ threadId, text }); },
    reader,
    ownerThread: () => "owner-chat",
    callerOf: async id => callers[id] ?? null,
    now: () => clock.now,
  });
  const at = async seconds => { clock.now = T0 + seconds * 1000; await api.tick(); };
  return { api, clock, chats, denied, sent, archived, say, at, polls, failNext: r => { failOnce = r; } };
}

const idOf = res => res.stdout.split("\n")[0];

test("three messages with a file wake the subscribed thread once, within a minute; it reads everything itself", async () => {
  const w = world();
  w.say(100, { own: true });                                  // the question, sent from the owner's account
  const add = await w.api.run(["add", "--chat", String(CHAT), "--after", "100", "--thread", "project-thread", "--until", "24h"], { threadId: "owner-chat" });
  assert.equal(add.exitCode, 0, add.stderr);
  const id = idOf(add);
  w.clock.now = T0 + 60_000;
  w.say(101, { at: T0 + 60_000 }); w.say(102, { at: T0 + 65_000 }); w.say(103, { at: T0 + 70_000, file: "смета.pdf" });
  await w.at(75);
  assert.equal(w.sent.length, 0, "the person is still writing");
  await w.at(105);
  assert.equal(w.sent.length, 1);
  assert.equal(w.sent[0].threadId, "project-thread");
  assert.match(w.sent[0].text, /Ответили в переписке «Пётр»: 3 сообщения, 1 файл/);
  assert.match(w.sent[0].text, new RegExp(`watch read ${id}`));
  assert.ok(105_000 - 70_000 <= 60_000, "woken within a minute of the last message");
  for (const s of [135, 165, 195]) await w.at(s);
  assert.equal(w.sent.length, 1, "one notice for the batch");

  const read = await w.api.run(["read", id], { threadId: "project-thread" });
  assert.equal(read.exitCode, 0, read.stderr);
  assert.doesNotMatch(read.stdout, /^№100 /m, "the window starts after the question");
  assert.match(read.stdout, /№101 .* Пётр: сообщение 101/);
  assert.match(read.stdout, /\[файл: смета\.pdf → \/downloads\/103\.pdf\]/);
});

test("the owner writing in the chat does not wake the thread", async () => {
  const w = world();
  const id = idOf(await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" }));
  w.say(1, { own: true, at: T0 + 1000 }); w.say(2, { own: true, at: T0 + 2000 });
  for (let s = 30; s <= 300; s += 30) await w.at(s);
  assert.equal(w.sent.length, 0);
  assert.match((await w.api.run(["list"], { threadId: "project-thread" })).stdout, new RegExp(`${id}.*ответов: 0`));
});

test("a person writing every 20 seconds for five minutes gives at most two notices", async () => {
  const w = world();
  await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" });
  let next = 1;
  for (let s = 0; s <= 400; s += 10) {
    w.clock.now = T0 + s * 1000;
    if (s % 20 === 0 && s < 300) w.say(next++, { at: w.clock.now });
    if (s % (POLL_MS / 1000) === 0) await w.at(s);
  }
  assert.ok(w.sent.length >= 1 && w.sent.length <= 2, `notices: ${w.sent.length}`);
  const total = w.sent.map(s => Number(/(\d+) сообщ/.exec(s.text)[1])).reduce((a, b) => a + b, 0);
  assert.equal(total, next - 1, "every message is announced once");
});

test("cancelled in words — no more notices; expired — one line and gone", async () => {
  const w = world();
  const a = idOf(await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1h"], { threadId: "owner-chat" }));
  assert.equal((await w.api.run(["cancel", a], { threadId: "project-thread" })).exitCode, 0);
  w.say(5, { at: T0 + 1000 });
  await w.at(60);
  assert.equal(w.sent.length, 0);
  assert.equal((await w.api.run(["list"], { threadId: "project-thread" })).stdout, "Подписок нет.");

  const b = idOf(await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1h"], { threadId: "owner-chat" }));
  await w.at(3600 + 70);
  assert.equal(w.sent.length, 1);
  assert.match(w.sent[0].text, new RegExp(`${b}.*закончилась по сроку\\. Ответа не было\\. Если всё ещё ждёшь ответа`));
  // The project thread cannot read Telegram itself: it asks the conversation that subscribed it.
  assert.ok(w.sent[0].text.includes(`bb thread tell owner-chat 'Подпиши заново: bb personal-assistant watch add --chat ${CHAT} --after `));
  assert.match(w.sent[0].text, /--thread project-thread --until 24h'/);
  await w.at(3600 + 100);
  assert.equal(w.sent.length, 1, "gone after the end line");
});

test("at most a day; at the end the thread itself is told how to subscribe again, after what it already saw", async () => {
  const w = world();
  const id = idOf(await w.api.run(["add", "--chat", String(CHAT), "--until", "24h"], { threadId: "owner-chat" }));
  w.say(5, { at: T0 + 1000 });
  await w.at(60);
  assert.equal(w.sent.length, 1, "the answer is announced");
  await w.at(86_400 + 40);
  assert.equal(w.sent.length, 2);
  const end = w.sent[1].text;
  assert.match(end, new RegExp(`${id}.*закончилась по сроку\\. Ответы были \\(1 сообщение\\)`));
  assert.ok(end.includes(`подпишись заново: \`bb personal-assistant watch add --chat ${CHAT} --after 5 --until 24h\``), end);
  assert.equal(w.sent[1].threadId, "owner-chat");
});

test("rights: only a conversation allowed to read the chat subscribes; only the subscriber and its creator read", async () => {
  const w = world();
  const denied = await w.api.run(["add", "--chat", String(OTHER_CHAT), "--until", "1d"], { threadId: "owner-chat" });
  assert.equal(denied.exitCode, 1);
  assert.match(denied.stderr, /Читать этот чат нельзя.*chat_access_denied/);
  const unbound = await w.api.run(["add", "--chat", String(CHAT), "--until", "1d"], { threadId: "project-thread" });
  assert.match(unbound.stderr, /не связан с Telegram/);
  // A person's own conversation subscribes itself or its subthread, not someone else's thread.
  assert.equal((await w.api.run(["add", "--chat", String(CHAT), "--thread", "person-task", "--until", "1d"], { threadId: "person-chat" })).exitCode, 0);
  const foreign = await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "person-chat" });
  assert.match(foreign.stderr, /себя или свой подтред/);
  const id = idOf(await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" }));
  assert.match((await w.api.run(["read", id], { threadId: "person-task" })).stderr, /нет среди твоих/);
  assert.match((await w.api.run(["cancel", id], { threadId: "person-chat" })).stderr, /нет среди твоих/);
  assert.equal((await w.api.run(["list"], { threadId: "person-chat" })).stdout.split("\n").length, 1, "only its own");
  assert.equal((await w.api.run(["add", "--chat", String(CHAT), "--until", "25h"], { threadId: "owner-chat" })).exitCode, 2, "at most a day");
  assert.equal((await w.api.run(["add", "--chat", String(CHAT), "--until", "2d"], { threadId: "owner-chat" })).exitCode, 2, "at most a day");
});

test("the refusal's example moment is a few hours from the current time and is itself accepted", async () => {
  const w = world();
  const refused = await w.api.run(["add", "--chat", String(CHAT), "--until", "25h"], { threadId: "owner-chat" });
  const example = /не дальше 24 часов \((\S+), 24h, 90m\)/.exec(refused.stderr)?.[1];
  assert.match(example ?? "", /^\d{4}-\d\d-\d\dT\d\d:00Z$/);
  const ahead = Date.parse(example) - w.clock.now;
  assert.ok(ahead >= 3 * 3_600_000 && ahead < 4 * 3_600_000, `${example} is 3–4 hours ahead`);
  assert.equal(exampleUntil(Date.parse("2031-05-04T10:20:00Z")), "2031-05-04T14:00Z");
  assert.equal((await w.api.run(["add", "--chat", String(CHAT), "--until", example], { threadId: "owner-chat" })).exitCode, 0);
});

test("FLOOD_WAIT: the subscription waits without counting failures and goes on after", async () => {
  const w = world();
  await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" });
  for (let s = 30; s <= 30 * 40; s += 30) {             // 20 minutes of «wait», more than FAILURES_TO_STOP looks
    w.failNext({ ok: false, code: "flood_wait", message: "Telegram asked to wait 1200 s (FLOOD_WAIT).", fatal: false });
    await w.at(s);
  }
  assert.equal(w.sent.length, 0, "no end line: waiting is not a failure");
  assert.match((await w.api.run(["list"], { threadId: "project-thread" })).stdout, /FLOOD_WAIT/);
  w.say(7, { at: T0 + 1230_000 });
  await w.at(1260);
  assert.equal(w.sent.length, 1);
  assert.match(w.sent[0].text, /1 сообщение/);
});

test("an archived thread drops its subscription silently; a closed chat ends it with the reason", async () => {
  const w = world();
  await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" });
  w.archived.add("project-thread");
  await w.at(30);
  assert.equal(w.sent.length, 0);
  w.archived.delete("project-thread");
  assert.equal((await w.api.run(["list"], { threadId: "project-thread" })).stdout, "Подписок нет.");

  await w.api.run(["add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat" });
  w.failNext({ ok: false, code: "chat_access_denied", message: "Access to this chat is not enabled.", fatal: true });
  await w.at(60);
  assert.equal(w.sent.length, 1);
  assert.match(w.sent[0].text, /читать её больше нельзя — Access to this chat is not enabled/);
});

test("step: quiet window and cap", () => {
  const base = { id: "w-1", source: "telegram", mode: "personal", chat: CHAT, title: "x", after: 0, seen: 0, thread: "t", creator: "c",
    until: T0 + 86_400_000, createdAt: T0, pending: [], answered: 0, files: 0, pendingFiles: 0, notices: 0, failures: 0 };
  const m = (id, at) => ({ id, date: new Date(at).toISOString(), text: "", own: false });
  assert.equal(step(base, [m(1, T0)], T0 + QUIET_MS - 1).notice, null);
  assert.deepEqual(step(base, [m(1, T0)], T0 + QUIET_MS).notice, { count: 1, files: 0 });
  const { watch } = step(base, [m(1, T0)], T0 + 1000);
  assert.deepEqual(step(watch, [m(2, T0 + CAP_MS - 1000)], T0 + CAP_MS).notice, { count: 2, files: 0 }, "the cap closes a running batch");
});

test("the plugin: the skill and the line for every thread; a look goes to the service's watch_poll, one notice", async () => {
  // A fake «Мой Telegram» service on a Unix socket: answers watch_poll from «memory», like the real hub.
  const dir = mkdtempSync(join(tmpdir(), "watch-"));
  const socketPath = join(dir, "tg.sock");
  const calls = [];
  let messages = [{ id: 7, text: "вопрос", own: true }];
  const server = createServer(sock => {
    let buf = "";
    sock.on("data", d => {
      buf += d;
      const nl = buf.indexOf("\n");
      if (nl < 0) return;
      const req = JSON.parse(buf.slice(0, nl));
      calls.push(req);
      const after = req.params.chats?.[0]?.after ?? 0;
      sock.end(JSON.stringify({ ok: true, result: { mode: "personal", chats: [{ chat_id: CHAT, chat_title: "Пётр",
        messages: messages.filter(m => m.id > after) }] } }) + "\n");
    });
  });
  await new Promise(r => server.listen(socketPath, r));
  process.env.VALLIS_TG_SOCKET = socketPath;
  const { default: plugin } = await import("../dist/server.js?watch");
  let command, contributed, configure, service;
  const sent = [];
  const kv = new Map();
  await plugin({
    settings: { define: () => ({ get: async () => ({ projectId: "proj", threadId: "owner-chat" }), onChange() {} }) },
    agents: { configure: c => { configure = c; }, registerTool() {}, contributeInstructions: p => { contributed = p; } },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => [], get() {}, run() {} }) }),
      kv: { get: async k => kv.get(k), set: async (k, v) => { kv.set(k, v); }, delete: async k => { kv.delete(k); } } },
    cli: { register: c => { command = c; } }, rpc: { register() {} },
    background: { schedule() {}, service: (name, s) => { if (name === "people-watch") service = s; } },
    experimental_hooks: { on() {} }, experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: {
      projects: { list: async () => [] },
      threads: { list: async ({ threadIds }) => (threadIds ?? []).map(id => ({ id })), send: async a => { sent.push(a); return {}; },
        experimental_listAncestors: async ({ threadIds }) => ({ threads: threadIds.map(threadId => ({ threadId, ancestorIds: [] })) }) },
      plugins: { getSettings: async () => ({ values: { installKind: "assistant" } }),
        callRpc: async ({ pluginId, method, input, outputSchema }) => {
          if (pluginId === "telegram-projects" && method === "status") return outputSchema.parse({ chatBindings: [{ topicId: 0, threadId: "owner-chat" }] });
          if (pluginId === "telegram-projects" && method === "resolveThreadCaller")
            return input.threadId === "owner-chat" ? { threadId: "owner-chat", rootThreadId: "owner-chat", chatKind: "owner", chatId: 70,
              topicId: 0, telegramUserId: 70, isOwner: true, isAdmin: true, hasBotAccess: true } : null;
          throw Error("plugin_not_found");
        } },
    },
  });
  try {
    await new Promise(r => setTimeout(r, 30));
    assert.ok(configure({ project: { id: "other" }, thread: { id: "project-thread" }, provider: { id: "codex" } }).skills.includes("people-messages"));
    assert.ok(configure({ project: { id: "proj" }, thread: { id: "owner-chat" }, provider: { id: "codex" } }).skills.includes("people-messages"));
    contributed({ threadId: "project-thread", projectId: "other" });   // the owner's conversation is looked up in the background
    await new Promise(r => setTimeout(r, 30));
    const line = contributed({ threadId: "project-thread", projectId: "other" });
    assert.match(line, /people-messages/);
    assert.match(line, /подписывает тред на ответ/);

    const refused = await command.run(["watch", "add", "--chat", String(CHAT), "--until", "1d"], { threadId: "project-thread", projectId: "other" });
    assert.match(refused.stderr, /не связан с Telegram/);
    const add = await command.run(["watch", "add", "--chat", String(CHAT), "--thread", "project-thread", "--until", "1d"], { threadId: "owner-chat", projectId: "proj" });
    assert.equal(add.exitCode, 0, add.stderr);
    assert.match(add.stdout, /после сообщения №7/);
    messages = [...messages, { id: 8, text: "ответ", own: false, date: "2026-01-01T00:00:00Z" }];
    const ctrl = new AbortController();
    const running = service.start(ctrl.signal);
    for (let i = 0; i < 50 && !sent.length; i++) await new Promise(r => setTimeout(r, 20));
    ctrl.abort();
    await running;
    assert.equal(sent.length, 1);
    assert.equal(sent[0].threadId, "project-thread");
    assert.equal(sent[0].mode, "queue-if-active");
    assert.match(sent[0].input[0].text, /Ответили в переписке «Пётр»: 1 сообщение/);
    assert.ok(calls.every(c => c.action === "watch_poll"), "a look is watch_poll only, never a history read");
    assert.deepEqual(calls.at(-1).params.chats, [{ chat_id: CHAT, after: 7 }]);
    assert.equal(calls.at(-1).caller.threadId, "owner-chat", "read with the creator's rights");
  } finally {
    server.close();
    delete process.env.VALLIS_TG_SOCKET;
  }
});

test("a chat that comes without a title (a forum on the stand, 21.12) is still named", async () => {
  const w = world({ title: "" });
  const add = await w.api.run(["add", "--chat", String(CHAT), "--until", "1h"], { threadId: "owner-chat" });
  assert.match(add.stdout, new RegExp(`Подписка на ответ в «чат ${CHAT}»`));
});
