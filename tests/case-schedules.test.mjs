import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { registerHooks } from "node:module";
// The sources name each other without ".ts"; the build understands it, node needs help.
registerHooks({ resolve: (name, context, next) => next(/^\.\/[\w-]+$/.test(name) && context.parentURL?.endsWith(".ts") ? `${name}.ts` : name, context) });
const { liveSchedules } = await import("../case-command.ts");
const { checkCases, openCase } = await import("../cases.ts");

const sdk = answer => ({ projects: { list: async () => [{ id: "a" }, { id: "b" }] },
  plugins: { callRpc: async ({ input }) => answer(input.projectId) } });

test("a project that fails or does not answer leaves its schedules unknown, the others are read", async () => {
  const list = [{ id: "auto_1", enabled: true }, { id: "auto_2", enabled: false }];
  assert.deepEqual(await liveSchedules(sdk(async () => list)), { live: new Set(["auto_1"]), partial: false });
  const failed = await liveSchedules(sdk(async p => { if (p === "b") throw Error("no"); return list; }));
  assert.deepEqual(failed, { live: new Set(["auto_1"]), partial: true });
  const slow = await liveSchedules(sdk(p => p === "b" ? new Promise(() => {}) : Promise.resolve(list)), 20);
  assert.deepEqual(slow, { live: new Set(["auto_1"]), partial: true });
});

test("a schedule that could not be looked up is not called missing", () => {
  const root = mkdtempSync(join(tmpdir(), "case-schedules-"));
  try {
    openCase(root, { title: "Отчёт", chat: "owner", schedule: "auto_9" });
    const said = partial => checkCases(root, null, new Set(), new Date(), undefined, undefined, undefined, { act: false }, partial).join("\n");
    assert.match(said(false), /расписания нет или выключено — auto_9; поставь следующий шаг заново/);
    assert.match(said(true), /расписание не удалось проверить — auto_9; заново не ставь/);
    assert.doesNotMatch(said(true), /нет ни расписания следующего шага/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});
