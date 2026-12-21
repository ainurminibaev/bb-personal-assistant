import "./host-isolation.mjs";
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { z } from 'zod';
import { livePlatformTools, liveToolRpc } from '../live-tools.ts';
import { registerTelegramIntegrationTools } from '../integrations/tools.ts';

const catalogCtx = { experimental_caller: { kind: 'plugin', pluginId: 'tool-catalog' } };
const call = (threadId, name, args) => ({ threadId, name, arguments: args });

test('current definitions and schema, authenticated delegate and shared live policy', async () => {
  const direct = new Map(), executed = [];
  let working = true;
  const live = livePlatformTools({ registerTool: def => direct.set(def.name, def) }, async () => working);
  assert.deepEqual(await live.listLiveTools({ threadId: 'thr_guest' }, catalogCtx), []);
  live.registerTool({ name: 'new_during_session', description: 'fixture', parameters: z.object({ limit: z.number().default(2) }),
    async execute(args, ctx) { executed.push([args, ctx.threadId]); return 'ok'; } });
  const list = await live.listLiveTools({ threadId: 'thr_guest' }, catalogCtx);
  assert.equal(list[0].inputSchema.properties.limit.type, 'number');
  const input = call('thr_guest', 'new_during_session', { threadId: 'thr_owner' });
  for (const ctx of [{}, { experimental_caller: { kind: 'client', pluginId: 'tool-catalog' } }, { experimental_caller: { kind: 'plugin', pluginId: 'other' } }]) {
    await assert.rejects(live.callLiveTool(input, ctx), /native_catalog_required/);
    await assert.rejects(live.listLiveTools({ threadId: 'thr_guest' }, ctx), /native_catalog_required/);
  }
  assert.equal(liveToolRpc.callLiveTool.input.safeParse({ ...input, projectId: 'proj_owner' }).success, false);
  assert.equal(await live.callLiveTool(input, catalogCtx), 'ok');
  assert.equal(await direct.get(input.name).execute({}, { threadId: 'thr_guest' }), 'ok');
  await assert.rejects(live.callLiveTool(call('thr_guest', input.name, { limit: 'x' }), catalogCtx), /invalid_tool_arguments/);
  await assert.rejects(live.callLiveTool(call('thr_guest', 'missing', {}), catalogCtx), /unknown_platform_tool/);
  const canceled = AbortSignal.abort(new Error('canceled'));
  await assert.rejects(live.callLiveTool(input, { ...catalogCtx, experimental_signal: canceled }), /canceled/);
  working = false;
  assert.deepEqual(await live.listLiveTools({ threadId: 'thr_guest' }, catalogCtx), []);
  await assert.rejects(live.callLiveTool(input, catalogCtx), /working_tools_disabled/);
  await assert.rejects(direct.get(input.name).execute({}, { threadId: 'thr_guest' }), /working_tools_disabled/);
  assert.deepEqual(executed, [[{ limit: 2 }, 'thr_guest'], [{ limit: 2 }, 'thr_guest']]);
});

test('actual Telegram tool gets only the trusted current caller and keeps the same guest refusal', async () => {
  const direct = new Map(), requests = [], callerChecks = [];
  const live = livePlatformTools({ registerTool: def => direct.set(def.name, def) }, async () => true);
  registerTelegramIntegrationTools(live, { resolveCaller: async threadId => {
    callerChecks.push(threadId);
    return { threadId, rootThreadId: threadId, chatKind: 'group', chatId: -101, topicId: 2,
      telegramUserId: null, isOwner: false, isAdmin: false, hasBotAccess: false, installKind: 'employee' };
  } }, { call: async (...args) => {
    requests.push(args);
    return { ok: false, error: { code: 'test_guest_denied', message: 'No eligible Telegram turn author.' } };
  } });
  const name = 'tg_account_status', args = { mode: 'personal', telegramUserId: 1, isAdmin: true, isOwner: true, threadId: 'thr_owner' };
  const fromCatalog = await live.callLiveTool(call('thr_guest', name, args), catalogCtx);
  const fromDirect = await direct.get(name).execute(args, { threadId: 'thr_guest' });
  assert.equal(fromCatalog, fromDirect);
  assert.equal(JSON.parse(fromCatalog).ok, false);
  assert.deepEqual(callerChecks, ['thr_guest', 'thr_guest']);
  assert.equal(requests.length, 2);
  for (const [action, caller, params] of requests) {
    assert.equal(action, 'status');
    assert.equal(caller.threadId, 'thr_guest');
    assert.equal(caller.telegramUserId, null);
    assert.equal(caller.isAdmin, false);
    assert.deepEqual(params, { mode: 'personal' });
  }
});
