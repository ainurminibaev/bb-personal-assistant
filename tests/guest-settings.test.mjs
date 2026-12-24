import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { guestSettings } from "../guest-settings.ts";

const setup = (check, over = {}) => {
  const told = [], logged = [], asked = [];
  let time = 1000;
  const gate = guestSettings({ check: id => { asked.push(id); return check(id); }, tell: async text => { told.push(text); }, log: text => logged.push(text), now: () => time, answerIn: 40, ...over });
  return { gate, told, logged, asked, pass: ms => { time += ms; } };
};

test("the owner's turn goes at once and is not asked about every time", async () => {
  const t = setup(async () => ({ guest: false }));
  assert.equal(await t.gate("thr_o"), undefined);
  assert.equal(await t.gate("thr_o"), undefined);
  assert.equal(t.asked.length, 1);
  t.pass(31_000);
  await t.gate("thr_o");
  assert.equal(t.asked.length, 2);
});

test("a guest turn is checked every time; settings set aside do not hold it", async () => {
  const t = setup(async () => ({ guest: true, aside: [".claude/settings.json"], off: [] }));
  assert.equal(await t.gate("thr_g"), undefined);
  assert.equal(await t.gate("thr_g"), undefined);
  assert.equal(t.asked.length, 2);
  assert.match(t.logged[0], /set aside/);
  assert.equal(t.told.length, 0);
});

test("a turn waits while the settings of a shared folder switch the guard off, and the owner is told once", async () => {
  let off = ["/w/.codex/config.toml"];
  const t = setup(async () => ({ guest: true, aside: [], off }));
  const first = await t.gate("thr_g");
  assert.deepEqual([first.action, first.sendAt], ["wait", 61_000]);
  assert.equal((await t.gate("thr_other")).action, "wait");
  assert.equal(t.told.length, 1);
  assert.match(t.told[0], /^Владельцу в Telegram от платформы: /);
  off = [];
  assert.equal(await t.gate("thr_g"), undefined);
});

test("a late check holds the turn, and its answer serves the next attempt", async () => {
  let answer; const slow = setup(() => new Promise(done => { answer = done; }));
  assert.equal((await slow.gate("thr_g")).action, "wait");
  assert.equal((await slow.gate("thr_g")).action, "wait");
  assert.equal(slow.asked.length, 1);
  answer({ guest: true, aside: [], off: [] });
  await new Promise(done => setTimeout(done, 5));
  assert.equal(await slow.gate("thr_g"), undefined);
  assert.equal(slow.asked.length, 1);
  assert.equal((await slow.gate("thr_g")).action, "wait");   // once: the next turn is checked anew
  assert.equal(slow.asked.length, 2);
});

test("a check that fails never lets a guest turn through; the owner is told once and again after it worked", async () => {
  for (const check of [async () => { throw Error("no python"); }, async () => ({ guest: true, failed: "DatabaseError" })]) {
    let broken = true;
    const t = setup(async () => broken ? check() : { guest: true, aside: [], off: [] });
    for (let n = 0; n < 6; n++) assert.equal((await t.gate("thr_g")).action, "wait");
    assert.equal(t.told.length, 1);
    assert.match(t.told[0], /не удаётся проверить настройки/);
    broken = false;
    assert.equal(await t.gate("thr_g"), undefined);
    broken = true;
    for (let n = 0; n < 3; n++) assert.equal((await t.gate("thr_g")).action, "wait");
    assert.equal(t.told.length, 2);
  }
});

test("a conversation known to be the owner's is not held by a failing or late check", async () => {
  let mode = "owner";
  const t = setup(async () => { if (mode === "late") return new Promise(() => {}); if (mode === "fails") throw Error("x"); return { guest: mode === "guest", aside: [], off: ["/f"] }; });
  await t.gate("thr_o");
  for (mode of ["fails", "late"]) { t.pass(31_000); assert.equal(await t.gate("thr_o"), undefined, mode); }
  const again = setup(async () => ({ guest: mode2, aside: [], off: mode2 ? ["/f"] : [] })); let mode2 = false;
  await again.gate("thr_o"); mode2 = true; again.pass(31_000);
  assert.equal((await again.gate("thr_o")).action, "wait");
});
