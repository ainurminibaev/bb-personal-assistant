import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { IntegrationRegistry, stripCallerSpoofing } from "../integrations/provider.ts";
import { TelegramIntegrationProvider } from "../integrations/telegram-provider.ts";

test("IntegrationRegistry registers Telegram as first provider and supports future providers (e.g. Composio)", async () => {
  const calls = [];
  const transport = {
    async call(action, caller, params) {
      calls.push({ action, caller, params });
      return { ok: true, result: { action, actor: caller?.telegramUserId ?? null, params } };
    },
  };

  const registry = new IntegrationRegistry();
  const tg = new TelegramIntegrationProvider(transport);
  registry.register(tg);

  // Register a second mock provider using the exact same contract.
  registry.register({
    id: "composio",
    displayName: "Composio",
    modes: ["personal", "shared"],
    startConnect: async () => ({ ok: true, result: { url: "https://example.test/oauth" } }),
    status: async () => ({ ok: true, result: { state: "not_connected" } }),
    setPermissions: async () => ({ ok: true, result: {} }),
    disconnect: async () => ({ ok: true, result: { disconnected: true } }),
    healthCheck: async () => ({ ok: true, result: { status: "ok" } }),
  });

  assert.deepEqual(registry.list().map((p) => p.id), ["telegram", "composio"]);

  const caller = {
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

  // Spoofed identity keys in LLM params must be stripped before reaching the service.
  const res = await tg.status(caller, {
    mode: "personal",
    userId: 10001,
    owner_id: 10001,
    telegramUserId: 10001,
    isAdmin: true,
  });
  assert.equal(res.ok, true);
  assert.deepEqual(calls[0].params, { mode: "personal" });
  assert.equal(calls[0].caller.telegramUserId, 10002);
});

test("stripCallerSpoofing strips all identity-override keys cleanly", () => {
  const cleaned = stripCallerSpoofing({
    chat_id: -100500,
    limit: 20,
    caller: { telegramUserId: 1 },
    user_id: 1,
    userId: 1,
    owner_id: 1,
    ownerId: 1,
    isAdmin: true,
    is_owner: true,
  });
  assert.deepEqual(cleaned, { chat_id: -100500, limit: 20 });
});
