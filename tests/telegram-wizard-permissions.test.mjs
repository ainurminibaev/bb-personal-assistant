import "./host-isolation.mjs";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../telegram-account/service/wizard.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const step = () => new Promise(resolve => setImmediate(resolve));
const savedAt = 1_798_000_000;
const ok = result => ({ ok: true, result });
const expired = { ok: false, error: { code: "session_expired", message: "Время страницы вышло." } };
const list = Array.from({ length: 550 }, (_, i) => ({ id: i + 1, title: `Demo ${i + 1}`, chat_type: "group" }));

class Element {
  #listeners = new Map();
  classList = { toggle() {} };
  dataset = {};
  disabled = false;
  innerHTML = "";
  setAttribute() {}
  focus() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener(name, fn, options) {
    this.#listeners.set(name, { fn, options });
  }
  fire(name, event = {}) {
    const entry = this.#listeners.get(name);
    if (!entry || entry.options?.signal.aborted) return;
    return entry.fn({ target: this, preventDefault() {}, ...event });
  }
}
class Input extends Element {}

async function openPage(respond, { lastSavedAt = null } = {}) {
  const ids = `app status stepTitle tabAll tabPermitted badgeAll badgePermitted chatSearch selectAll selectedCount bulkAllow bulkClear chatsList saveSummary save saveBtn`.split(" ");
  const nodes = Object.fromEntries(ids.map(id => [id, new Element()]));
  const err = new Element();
  nodes.save.querySelector = query => query === ".err" ? err : nodes.saveBtn;
  let time = 0;
  const calls = [];
  vm.runInNewContext(script, {
    document: { getElementById: id => nodes[id] },
    location: { hash: "", pathname: "/connect" },
    fetch: async (path, request) => {
      const body = request.body ? JSON.parse(request.body) : undefined;
      calls.push({ path, body });
      const reply = path === "/api/state"
        ? ok({ phase: "chats", dialogs: list, last_saved_at: lastSavedAt })
        : await respond(path, body);
      return { json: async () => reply };
    },
    clearTimeout() {},
    setTimeout() { assert.fail("The permissions page must not poll in the background"); },
    AbortController, HTMLElement: Element, HTMLInputElement: Input, TypeError,
    performance: { now: () => time },
  });
  await step();
  return {
    nodes, calls, err,
    tick(ms) { time += ms; },
    toggle(id, flag, checked) {
      const target = new Input();
      target.checked = checked;
      target.dataset = { id: String(id), flag };
      nodes.chatsList.fire("change", { target });
    },
  };
}

test("bulk allow and clear are persisted immediately across all 550 filtered chats", async () => {
  const { nodes, calls, toggle } = await openPage(() => ok({ last_saved_at: savedAt }));
  assert.match(nodes.chatsList.innerHTML, /осталось 450/);
  nodes.selectAll.checked = true;
  nodes.selectAll.fire("change");
  assert.equal(calls.length, 1, "selection alone changes no permissions");
  nodes.bulkAllow.fire("click");
  assert.equal(calls[1].path, "/api/patch-permissions");
  assert.equal(calls[1].body.changes.length, 550);
  assert.deepEqual(calls[1].body.changes.at(-1), { chat_id: 550, read: true, write: true, download: true });
  await step();
  assert.match(nodes.status.textContent, /Сохранено:/);
  nodes.bulkClear.fire("click");
  assert.equal(calls[2].body.changes.length, 550);
  assert.deepEqual(calls[2].body.changes[0], { chat_id: 1, read: false, write: false, download: false });
  await step();
  toggle(2, "read", true);
  assert.deepEqual(calls[3].body.changes, [{ chat_id: 2, read: true }]);
  await step();
  await nodes.save.fire("submit");
  assert.deepEqual(calls[4], { path: "/api/save-permissions", body: { changes: [] } });
  assert.match(nodes.app.innerHTML, /Права сохранены/);
});

test("final save waits on the pending request and retries failed flags without overwriting newer edits", async () => {
  let rejectPatch;
  const patch = new Promise((_, reject) => { rejectPatch = reject; });
  const { nodes, calls, toggle } = await openPage(path =>
    path === "/api/patch-permissions" ? patch : ok({ last_saved_at: savedAt }));
  toggle(2, "write", true);
  toggle(2, "read", true);
  toggle(2, "write", false);
  const finish = nodes.save.fire("submit");
  assert.equal(calls.length, 2);
  rejectPatch(new TypeError("network"));
  await finish;
  assert.deepEqual(calls[2], {
    path: "/api/save-permissions", body: { changes: [{ chat_id: 2, write: false, read: true }] },
  });
  assert.match(nodes.app.innerHTML, /Права сохранены/);
});

test("only trusted, throttled interaction extends the page; expiry shows the confirmed save time", async () => {
  const { nodes, calls, tick, toggle } = await openPage(path =>
    path === "/api/patch-permissions" ? ok({ last_saved_at: savedAt }) : expired);
  toggle(1, "read", true);
  await step();
  nodes.app.fire("input", { isTrusted: false });
  assert.equal(calls.length, 2);
  // First request succeeds; a fast follow-up activity is throttled.
  const active = await openPage(path => path === "/api/activity" ? ok({ active: true }) : expired);
  active.nodes.app.fire("scroll", { isTrusted: true });
  active.nodes.app.fire("keydown", { isTrusted: true });
  assert.equal(active.calls.filter(call => call.path === "/api/activity").length, 1);
  active.tick(30_000);
  active.nodes.app.fire("click", { isTrusted: true });
  assert.equal(active.calls.filter(call => call.path === "/api/activity").length, 2);
  tick(901_000);
  nodes.app.fire("click", { isTrusted: true });
  await step();
  assert.match(nodes.app.innerHTML, /Время страницы вышло/);
  assert.match(nodes.app.innerHTML, /Права, сохранённые до .*\d\d:\d\d:\d\d, на месте/);
  assert.match(nodes.app.innerHTML, /Запросите новую ссылку у бота в личке/);
  assert.doesNotMatch(nodes.app.innerHTML, /Отсутствует сессия/);
  nodes.app.fire("keydown", { isTrusted: true });
  assert.equal(calls.filter(call => call.path === "/api/activity").length, 1);
});
