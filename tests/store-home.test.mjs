import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { holds, mergeStore, storeHome } from "../store-home.ts";

const folder = () => mkdtempSync(join(tmpdir(), "store-"));
const put = (root, path, text) => { mkdirSync(join(root, "local", path, ".."), { recursive: true }); writeFileSync(join(root, "local", path), text); };
const read = (root, path) => readFileSync(join(root, "local", path), "utf8");

test("the store is where the data is; a new one starts in the plugin's own folder", () => {
  const coordinator = folder(), plugin = folder();
  assert.equal(storeHome(coordinator, plugin), plugin, "nothing anywhere: the plugin's folder");
  put(coordinator, "commitments/config.json", '{"chats": {}}');
  assert.equal(holds(coordinator, "commitments"), false, "a first call's empty settings are no data");
  assert.equal(storeHome(coordinator, plugin), plugin);
  put(coordinator, "cases/c-20261101-otchet.md", "id: c-20261101-otchet\n");
  assert.equal(storeHome(coordinator, plugin), coordinator, "an assistant with its cases in the coordinator folder keeps them");
  put(plugin, "commitments/ledger.json", "{}");
  assert.equal(storeHome(coordinator, plugin), plugin, "both hold data: the plugin's folder, after the join");
  assert.equal(storeHome(coordinator, undefined), coordinator, "no plugin folder: the coordinator's");
  assert.equal(storeHome(undefined, undefined, "/project"), "/project");
});

test("a store split between the two folders is joined once in the plugin's folder; nothing is lost or overwritten", () => {
  const coordinator = folder(), plugin = folder();
  // First records before the coordinator was bound: in the plugin's folder.
  put(plugin, "commitments/ledger.json", '{"open": 5}');
  put(plugin, "commitments/config.json", '{"chats": {"-1001": {}}}');
  put(plugin, "cases/c-20261220-svodka.md", "id: c-20261220-svodka\n");
  put(plugin, "cases/index.md", "c-20261220-svodka | open | личка владельца | Владелец\n");
  put(plugin, "traces/2026-12.jsonl", '{"id":"t-1"}\n');
  // Later ones after the binding: in the coordinator folder; its commitments only an empty first call.
  put(coordinator, "commitments/config.json", '{"chats": {}}');
  put(coordinator, "commitments/digests/2026-12-21.md", "пусто");
  put(coordinator, "cases/c-20261221-napomnit.md", "id: c-20261221-napomnit\n");
  put(coordinator, "cases/c-20261220-svodka.md", "id: c-20261220-svodka\nчужая копия\n");
  put(coordinator, "cases/index.md", "c-20261221-napomnit | open | группа | Борис\nc-20261220-svodka | open | x | y\n");
  put(coordinator, "traces/2026-12.jsonl", '{"id":"t-1"}\n{"id":"t-2"}\n');
  const moved = mergeStore(coordinator, plugin, new Date("2026-12-21T19:00:00Z"));
  assert.deepEqual(moved, ["cases/c-20261221-napomnit.md", "traces/2026-12.jsonl"]);
  assert.equal(read(plugin, "commitments/ledger.json"), '{"open": 5}', "the list already here stays");
  assert.match(read(plugin, "commitments/config.json"), /-1001/);
  assert.equal(read(plugin, "cases/c-20261220-svodka.md"), "id: c-20261220-svodka\n", "never overwritten");
  assert.ok(existsSync(join(plugin, "local", "cases", "c-20261221-napomnit.md")));
  assert.equal(read(plugin, "cases/index.md"), "c-20261220-svodka | open | личка владельца | Владелец\nc-20261221-napomnit | open | группа | Борис\n");
  assert.equal(read(plugin, "traces/2026-12.jsonl"), '{"id":"t-1"}\n{"id":"t-2"}\n', "each line once");
  assert.deepEqual(readdirSync(join(coordinator, "local")).sort(),
    ["cases.merged-20261221T190000", "commitments.merged-20261221T190000", "traces.merged-20261221T190000"], "kept aside, not deleted");
  assert.equal(storeHome(coordinator, plugin), plugin);
  assert.deepEqual(mergeStore(coordinator, plugin), [], "once: nothing left to join");
});

test("the coordinator's list moves whole when the plugin's folder has none", () => {
  const coordinator = folder(), plugin = folder();
  put(plugin, "cases/c-20261101-a.md", "id: c-20261101-a\n");
  put(plugin, "commitments/config.json", '{"chats": {}}');
  put(coordinator, "commitments/ledger.json", '{"open": 2}');
  put(coordinator, "commitments/transcripts/x.txt", "t");
  assert.deepEqual(mergeStore(coordinator, plugin, new Date("2026-12-21T19:00:00Z")), ["commitments"]);
  assert.equal(read(plugin, "commitments/ledger.json"), '{"open": 2}');
  assert.equal(read(plugin, "commitments/transcripts/x.txt"), "t");
  assert.ok(existsSync(join(plugin, "local", "commitments.replaced-20261221T190000", "config.json")));
});
