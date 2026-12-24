import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { askedByOwner, isOwner, ownerConversation, ownerPair, readOwnerConversation } from "../owner-conversation.ts";

const setting = { projectId: "P_OWNER", threadId: "T_OLD" };

test("С141: the bridge's thread wins; null, an error or an older bridge — the setting", async () => {
  assert.deepEqual(ownerPair({ threadId: "T_NEW", projectId: "P_OWNER" }, setting), { threadId: "T_NEW", projectId: "P_OWNER" });
  assert.deepEqual(ownerPair({ threadId: "T_NEW", projectId: null }, setting), { threadId: "T_NEW", projectId: "P_OWNER" });
  assert.deepEqual(ownerPair({ threadId: null, projectId: null }, setting), setting);
  assert.deepEqual(ownerPair(null, setting), setting);
  const sdk = answer => ({ plugins: { callRpc: async () => { if (answer instanceof Error) throw answer; return answer; } } });
  assert.deepEqual(await readOwnerConversation(sdk({ threadId: "T_NEW", projectId: "P_OWNER" })), { threadId: "T_NEW", projectId: "P_OWNER" });
  assert.equal(await readOwnerConversation(sdk(new Error("unknown method ownerConversation"))), null);
  assert.deepEqual(await readOwnerConversation(sdk({ threadId: null, projectId: null })), { threadId: null, projectId: null });
  const started = Date.now();
  assert.equal(await readOwnerConversation({ plugins: { callRpc: () => new Promise(() => {}) } }, 50), null, "a silent bridge — the setting");
  assert.ok(Date.now() - started < 1000);
});

test("С141: after /new the new thread is the owner's without changing the setting; commands get a fresh answer", async () => {
  let clock = 0, calls = 0, bridgeThread = "T_OLD";
  const owner = ownerConversation(async () => { calls++; return { threadId: bridgeThread, projectId: "P_OWNER" }; },
    () => setting, 15_000, () => clock);
  assert.equal(isOwner(await owner.fresh(), "P_OWNER", "T_OLD"), true);
  bridgeThread = "T_NEW";                         // /new in the owner's private chat
  clock += 1_000;
  assert.equal(isOwner(await owner.fresh(), "P_OWNER", "T_NEW"), false, "within the short cache the old answer stands");
  clock += 15_000;
  const fresh = await owner.fresh();
  assert.equal(isOwner(fresh, "P_OWNER", "T_NEW"), true);
  assert.equal(isOwner(fresh, "P_OWNER", "T_OLD"), false);
  assert.equal(calls, 2, "asked only when the answer was old — no polling");
  assert.deepEqual(setting, { projectId: "P_OWNER", threadId: "T_OLD" });
});

test("С141: current() answers at once and refreshes an old answer in the background; a failing bridge falls back", async () => {
  let clock = 0, fail = false;
  const owner = ownerConversation(async () => { if (fail) throw new Error("bridge off"); return { threadId: "T_NEW", projectId: null }; },
    () => setting, 15_000, () => clock);
  assert.deepEqual(owner.current(), setting, "nothing known yet — the setting");
  await owner.refresh();
  assert.deepEqual(owner.current(), { threadId: "T_NEW", projectId: "P_OWNER" });
  fail = true; clock += 20_000;
  await owner.refresh();
  assert.deepEqual(owner.current(), setting);
  assert.equal(isOwner({ projectId: "P_OWNER" }, "P_OWNER", undefined), false);
});

test("С44: only the bridge's word makes a turn the owner's own request", async () => {
  const sdk = answer => ({ plugins: { callRpc: async () => { if (answer instanceof Error) throw answer; return answer; } } });
  assert.equal(await askedByOwner(sdk({ role: "owner" }), "T"), true);
  for (const other of [{ role: "access" }, { role: "member" }, null, new Error("unknown method turnAuthor")])
    assert.equal(await askedByOwner(sdk(other), "T"), false);
  assert.equal(await askedByOwner(sdk({ role: "owner" })), false);
});
