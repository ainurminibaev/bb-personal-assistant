import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { guestToolsWatch, listUnreadable } from "../guest-tools-alert.ts";

test("С152: the owner hears once that the list cannot be read, and again only after a repair", async t => {
  const folder = mkdtempSync(join(tmpdir(), "guest-tools-"));
  t.after(() => rmSync(folder, { recursive: true }));
  const file = join(folder, "1.json"), said = [], store = new Map();
  let bad = false, checks = 0, down = false;
  const kv = { get: async k => store.get(k), set: async (k, v) => { store.set(k, v); } };
  const send = async text => { if (down) throw new Error("no way"); said.push(text); };
  const fresh = () => guestToolsWatch(kv, send, async () => { checks++; return bad; }, file);
  let minute = fresh();
  await minute(); await minute();
  assert.deepEqual([said.length, checks], [0, 1], "nothing changed: the guard is not started again");
  bad = true; down = true; writeFileSync(file, "{");
  await assert.rejects(minute());
  down = false; await minute(); await minute();
  assert.equal(said.length, 1, "not sent is tried again, sent is not repeated");
  assert.match(said[0], /не выполняет команды/); assert.doesNotMatch(said[0], /\/etc\//);
  minute = fresh(); await minute();
  assert.equal(said.length, 1, "nor after a restart");
  bad = null; writeFileSync(file, "{ "); await minute();
  bad = false; await minute();
  bad = true; writeFileSync(file, "{  "); await minute();
  assert.equal(said.length, 2, "broken anew");
  bad = false; writeFileSync(file, "{}"); await minute();
  const keep = kv.set; kv.set = async () => { throw new Error("busy"); };
  bad = true; writeFileSync(file, "{   "); await assert.rejects(minute()); await assert.rejects(minute());
  kv.set = keep; await minute();
  assert.equal(said.length, 3, "told once though the store did not take it");
});

test("the guard answers for the list of this machine", async () => {
  assert.equal(await listUnreadable(fileURLToPath(new URL("../hooks/guest-thread-guard.py", import.meta.url))), false);
  assert.equal(await listUnreadable("/no/such/guard.py"), null);
});
