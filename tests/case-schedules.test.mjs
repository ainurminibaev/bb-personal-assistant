import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { registerHooks } from "node:module";
// The sources name each other without ".ts"; the build understands it, node needs help.
registerHooks({ resolve: (name, context, next) => next(/^\.\/[\w-]+$/.test(name) && context.parentURL?.endsWith(".ts") ? `${name}.ts` : name, context) });
const { liveSchedules, yearly } = await import("../case-command.ts");
const { checkCases, openCase } = await import("../cases.ts");

const sdk = answer => ({ projects: { list: async () => [{ id: "a" }, { id: "b" }] },
  plugins: { callRpc: async ({ input }) => answer(input.projectId) } });

test("a project that fails or does not answer leaves its schedules unknown, the others are read", async () => {
  const list = [{ id: "auto_1", enabled: true }, { id: "auto_2", enabled: false }];
  assert.deepEqual(await liveSchedules(sdk(async () => list)), { live: new Set(["auto_1"]), failing: new Set(), programs: new Set(), yearly: new Set(), asleep: new Set(), partial: false });
  const broken = await liveSchedules(sdk(async p => [{ id: `auto_${p}`, enabled: p === "a", lastRunStatus: "failed" }]));
  assert.deepEqual([...broken.failing], ["auto_a"], "a paused one is somebody's decision");
  const failed = await liveSchedules(sdk(async p => { if (p === "b") throw Error("no"); return list; }));
  assert.deepEqual(failed, { live: new Set(["auto_1"]), failing: new Set(), programs: new Set(), yearly: new Set(), asleep: new Set(), partial: true });
  const run = (lastRunAt, carried) => liveSchedules(sdk(async p => p === "b" ? [] : [{ id: "auto_a", enabled: true, lastRunStatus: "failed", lastRunAt }]), 100, carried);
  assert.equal((await run(1000, { auto_a: 1000 })).failing.size, 0, "С158: BB calls it failed, its repeat did the work");
  assert.equal((await run(1000 + 3_600_000, { auto_a: 1000 })).failing.size, 1, "a later run failed anew");
  const kinds = await liveSchedules(sdk(async p => [{ id: `auto_${p}`, enabled: true, execution: { mode: p === "a" ? "script" : "agent" } }]));
  assert.deepEqual([...kinds.programs], ["auto_a"]);
  const slow = await liveSchedules(sdk(p => p === "b" ? new Promise(() => {}) : Promise.resolve(list)), 20);
  assert.deepEqual(slow, { live: new Set(["auto_1"]), failing: new Set(), programs: new Set(), yearly: new Set(), asleep: new Set(), partial: true });
});

test("a schedule that could not be looked up is not called missing", () => {
  const root = mkdtempSync(join(tmpdir(), "case-schedules-"));
  try {
    openCase(root, { title: "Отчёт", chat: "owner", schedule: "auto_9" });
    const said = partial => checkCases(root, null, new Set(), new Date(), undefined, undefined, undefined, { act: false }, partial).join("\n");
    assert.match(said(false), /расписания нет или выключено — auto_9; поставь следующий шаг заново/);
    assert.match(said(true), /расписание не удалось проверить — auto_9; заново не ставь/);
    assert.doesNotMatch(said(true), /нет ни расписания следующего шага/);
    const check = failing => checkCases(root, null, new Set(["auto_9"]), new Date(), undefined, undefined, undefined, { act: false }, false, new Set(failing)).join("\n");
    assert.match(check(["auto_9"]), /последний запуск не удался — auto_9/); assert.doesNotMatch(check([]), /не удался/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("С143: a cron for one day of the year and a one-off left switched off after a move are named, others are not", async () => {
  for (const c of ["0 10,13,16,17 25 12 *", "20 17 25 dec *"]) assert.ok(yearly(c), c);
  for (const c of ["0 9 * * 1-5", "0 9 1 * *", "0 9 1 1,4,7,10 *", "0 9 */5 12 *", "", null, undefined]) assert.ok(!yearly(c), String(c));
  const later = Date.now() + 3_600_000, once = runAt => ({ triggerType: "once", runAt });
  const s = await liveSchedules(sdk(async p => p === "b" ? [] : [
    { id: "auto_y", enabled: true, trigger: { triggerType: "schedule", cron: "0 10 25 12 *" } },
    { id: "auto_z", enabled: false, trigger: once(later) }, { id: "auto_p", enabled: false, trigger: once(1) }, { id: "auto_ok", enabled: true, trigger: once(later) }]));
  assert.deepEqual([[...s.yearly], [...s.asleep]], [["auto_y"], ["auto_z"]]);
  const root = mkdtempSync(join(tmpdir(), "case-schedules-"));
  try {
    for (const schedule of ["auto_y", "auto_z", "auto_p", "auto_ok"]) openCase(root, { title: schedule, chat: "owner", schedule, next: "проверить" });
    const out = checkCases(root, null, s.live, new Date(), undefined, undefined, undefined, { act: false }, false, s.failing, s);
    const about = id => out.filter(l => l.includes(id)).join("\n");
    assert.match(about("auto_y"), /повторится через год — auto_y/);
    assert.match(about("auto_z"), /выключено, а его время впереди — auto_z.*resume/);
    assert.doesNotMatch(about("auto_z"), /расписания нет|следующего шага/);
    assert.match(about("auto_p"), /расписания нет или выключено — auto_p/);
    assert.equal(about("auto_ok"), "");
  } finally { rmSync(root, { recursive: true, force: true }); }
});
