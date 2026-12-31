import "./host-isolation.mjs";
// С188: the platform's answer to the bridge — may people besides the owner be let in — and its memory of the record.
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { peopleGate, peopleGateRpc } from "../people-gate.ts";

const FIRST = '{"schema": 1, "first": true, "version": "1", "at": "2026-01-01T00:00:00Z"}';
const MOVED = '{"schema": 1, "first": false, "version": "1", "at": "2026-01-01T00:00:00Z", "moved": true}';
const open = { required: false, state: "open", missing: [], unsure: [] };

function place(t) {
  const folder = mkdtempSync(join(tmpdir(), "gate-")), path = join(folder, "local", "installation.json");
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  mkdirSync(join(folder, "local"));
  const data = new Map();
  const kv = { get: async k => data.get(k), set: async (k, v) => { data.set(k, v); } };
  const start = (over = kv, folders = [folder]) => {
    const own = peopleGate(over, async () => folders);
    return { recorded: own.recorded, gate: async () => peopleGateRpc.peopleGate.output.parse(await own.gate()) };
  };
  return { folder, path, data, kv, start, put: text => writeFileSync(path, text), drop: () => rmSync(path, { recursive: true, force: true }) };
}

test("an installation that stood before the record works as it did", async t => {
  const p = place(t);
  assert.deepEqual(await p.start().gate(), open);
  assert.equal(p.data.size, 0);
});

test("a record nobody told the platform of changes nothing: a file in a folder is not enough", async t => {
  const p = place(t);
  p.put(FIRST);
  assert.deepEqual(await p.start().gate(), open);
});

test("a new installation is closed, and stays so after a restart", async t => {
  const p = place(t);
  p.put(FIRST);
  assert.deepEqual(await p.start().recorded(p.folder), { required: true });
  const closed = { required: true, state: "closed", missing: ["release"], unsure: [] };
  assert.deepEqual(await p.start().gate(), closed);
  p.put(MOVED);   // the file changed by hand later does not open it
  assert.deepEqual(await p.start().gate(), { ...closed, missing: ["record", "release"] });
  assert.deepEqual(await p.start().recorded(p.folder), { required: true });
  for (const lose of [() => p.put("{"), p.drop]) {
    lose();
    assert.deepEqual(await p.start().gate(), { ...closed, missing: ["record", "release"] });
  }
});

test("a moved one keeps its people; a lost or broken record is told and does not close them for good", async t => {
  const p = place(t), elsewhere = join(p.folder, "other.json");
  p.put(MOVED);
  const gate = p.start();
  assert.deepEqual(await gate.recorded(p.folder), { required: false });
  assert.deepEqual(await gate.gate(), open);
  const broken = { required: false, state: "broken", missing: ["record"], unsure: [] };
  for (const text of ["", "{", "[]", "null", '{"schema": 1}', '{"schema": 2, "first": false}', '{"schema": 1, "first": 0}', " ".repeat(5000) + MOVED]) {
    p.put(text);
    assert.deepEqual(await gate.gate(), broken, text.slice(0, 30));
  }
  p.drop();
  assert.deepEqual(await gate.gate(), broken);
  mkdirSync(p.path);
  assert.deepEqual(await gate.gate(), broken);
  p.drop();
  writeFileSync(elsewhere, MOVED);
  symlinkSync(elsewhere, p.path);
  assert.deepEqual(await gate.gate(), broken);
  p.drop();
  p.put(MOVED);
  assert.deepEqual(await gate.gate(), open);
  p.put(FIRST);   // the file says another thing than setup recorded: a fault, not a new assistant
  assert.deepEqual(await gate.gate(), broken);
});

test("setup is told when the record was not taken: another folder, no record, nothing remembered", async t => {
  const p = place(t);
  await assert.rejects(p.start().recorded(p.folder), /no record/);
  p.put(FIRST);
  await assert.rejects(p.start(p.kv, ["/srv/other"]).recorded(p.folder), /not a folder of a project/);
  await assert.rejects(p.start(p.kv, ["local"]).recorded("local"), /not a folder of a project/);
  assert.equal(p.data.size, 0);
  await assert.rejects(p.start({ ...p.kv, set: async () => {} }).recorded(p.folder), /not remembered/);
});

test("a memory that cannot be read is no answer, not «open»; what was read once is kept", async t => {
  const p = place(t);
  p.put(FIRST);
  await p.start().recorded(p.folder);
  let broken = true;
  const kv = { ...p.kv, get: async k => { if (broken) throw new Error("busy"); return p.kv.get(k); } };
  const gate = p.start(kv);
  await assert.rejects(gate.gate(), /busy/);
  broken = false;
  assert.equal((await gate.gate()).state, "closed");
  broken = true;
  assert.equal((await gate.gate()).state, "closed");
  for (const kept of [{}, "x", 1, { folder: 5 }, { first: "no" }]) {
    p.data.set("installation:recorded", kept);
    await assert.rejects(p.start().gate(), /does not read/, JSON.stringify(kept));
  }
});
