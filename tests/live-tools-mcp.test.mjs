import "./host-isolation.mjs";
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { z } from 'zod';
import { platformMcp, registerPlatformMcp } from '../live-tools-mcp.ts';
import { livePlatformTools } from '../live-tools.ts';
import { registerTelegramIntegrationTools } from '../integrations/tools.ts';

const header = 'x-vallis-thread-key';
const url = new URL('http://localhost/mcp');
const owner = 'thr_fixtureowner', guest = 'thr_fixtureguest';
const secret = Buffer.alloc(32, 7);
const active = async () => true;
function request(mcp, key, method, params, extra = {}) {
  return mcp.serve(new Request(url, {
    method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream',
      ...(key ? { [header]: key } : {}) },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params, ...extra }),
  }));
}

function clientFor(mcp, threadId) {
  const client = new Client({ name: 'fixture', version: '1' });
  const transport = new StreamableHTTPClientTransport(url, {
    requestInit: { headers: { [header]: mcp.keyFor(threadId) } },
    fetch: (input, init) => mcp.serve(new Request(input, init)),
  });
  return client.connect(transport).then(() => client);
}

const registry = (canUse = async () => true) => livePlatformTools({ registerTool() {} }, canUse);

test('real SDK client re-lists live definitions; HTTPS header is stable and bound to this installation and thread', async t => {
  const tools = registry(), mcp = platformMcp(secret, tools, active);
  const client = await clientFor(mcp, guest);
  t.after(() => client.close());
  assert.deepEqual((await client.listTools()).tools, []);
  tools.registerTool({ name: 'added_after_connect', description: 'fixture', parameters: z.object({ count: z.number().default(2) }),
    execute: async ({ count }, ctx) => `${count}:${ctx.threadId}` });
  const [{ name, inputSchema }] = (await client.listTools()).tools;
  assert.equal(name, 'added_after_connect');
  assert.equal(inputSchema.properties.count.type, 'number');
  const invoke = { name, arguments: { threadId: owner } };
  const result = await client.callTool(invoke);
  assert.equal(result.content[0].text, `2:${guest}`);
  const key = mcp.keyFor(guest);
  assert.equal(platformMcp(secret, tools, active).keyFor(guest), key);
  assert.notEqual(mcp.keyFor(owner), key);
  for (const bad of [undefined, 'not-a-key', key.replace(guest, owner), `${key}, ${key}`, platformMcp(Buffer.alloc(32, 8), tools, active).keyFor(guest)]) {
    const response = await request(mcp, bad, 'tools/call', invoke, { threadId: owner });
    assert.equal(response.status, 401);
  }
  const tooLarge = await request(mcp, key, 'tools/call', { name, arguments: { count: 'x'.repeat(260 * 1024) } });
  assert.equal(tooLarge.status, 413);
  const get = await mcp.serve(new Request(url, { headers: { [header]: key } }));
  assert.equal(get.status, 405);
  assert.equal(get.headers.get('mcp-session-id'), null);
});

test('MCP rechecks working tools and resolves the author of the current group turn, not initialization or args', async t => {
  let working = true, running = false, author = 101;
  const callers = [], actions = [];
  const tools = registry(async thread => thread === guest && working);
  registerTelegramIntegrationTools(tools, { resolveCaller: async threadId => {
    callers.push([threadId, author]);
    return { threadId, rootThreadId: threadId, chatKind: 'group', chatId: -555, topicId: 7,
      telegramUserId: author, isOwner: false, isAdmin: false, hasBotAccess: true, installKind: 'employee' };
  } }, { call: async (action, caller, params) => {
    actions.push([action, caller.telegramUserId, caller.isOwner, params]);
    return { ok: true, result: { status: 'fixture' } };
  } });
  const mcp = platformMcp(secret, tools, async () => running);
  const client = await clientFor(mcp, guest);
  t.after(() => client.close());
  const definitions = (await client.listTools()).tools;
  assert.deepEqual(definitions.filter(tool => tool.annotations?.readOnlyHint).map(tool => tool.name), ['tg_account_status']);
  assert.equal(definitions.find(tool => tool.name === 'tg_account_disconnect').annotations.destructiveHint, true);
  const args = { name: 'tg_account_status', arguments: { mode: 'personal', threadId: owner, telegramUserId: 999, isOwner: true } };
  const idle = await client.callTool(args);
  assert.equal(idle.isError, true);
  assert.match(idle.content[0].text, /caller_turn_inactive/);
  running = true;
  for (const current of [201, 202]) {
    author = current;
    assert.equal(JSON.parse((await client.callTool(args)).content[0].text).ok, true);
  }
  const invalid = await client.callTool({ ...args, arguments: { mode: 9 } });
  assert.equal(invalid.isError, true);
  assert.match(invalid.content[0].text, /invalid_tool_arguments/);
  working = false;
  assert.deepEqual((await client.listTools()).tools, []);
  const denied = await client.callTool(args);
  assert.equal(denied.isError, true);
  assert.match(denied.content[0].text, /working_tools_disabled/);
  assert.deepEqual(callers, [[guest, 201], [guest, 202]]);
  assert.deepEqual(actions, [['status', 201, false, { mode: 'personal' }], ['status', 202, false, { mode: 'personal' }]]);
});

test('unexpected executor exceptions do not leak transport errors', async t => {
  const tools = registry();
  tools.registerTool({ name: 'fixture_error', description: 'fixture', parameters: z.object({}),
    execute: async () => { throw new Error('test-private-value'); } });
  const client = await clientFor(platformMcp(secret, tools, active), guest);
  t.after(() => client.close());
  const result = await client.callTool({ name: 'fixture_error' });
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /platform_tool_failed/);
  assert.doesNotMatch(JSON.stringify(result), /test-private-value/);
});

test('BB contributions use local HTTP and the same stored secret on reload, with native fallback outside Codex and Claude', () => {
  let secretRow, contribution;
  const routes = new Map();
  const bb = {
    storage: { database: () => ({ exec() {}, prepare: sql => ({
      run: value => { assert.match(sql, /INSERT OR IGNORE/); secretRow ??= value; },
      get: () => ({ secret: secretRow }),
    }) }) },
    agents: { experimental_contributeMcpServers: fn => { contribution = fn; } },
    http: { route: (method, path, handler, options) => routes.set(method, { path, handler, options }) },
  };
  const tools = registry();
  const classify = (project, id) => project === "fixture" && id === guest;
  const select = registerPlatformMcp(bb, tools, classify);
  const config = (provider, id = guest) => contribution({ provider: { id: provider }, project: { id: "fixture" }, thread: { id } });
  const saved = config('codex');
  assert.equal(saved[0].name, 'vallis_guest_platform');
  assert.deepEqual(config('claude-code'), [{ ...saved[0], name: 'vallis' }]);
  assert.equal(config('codex', owner)[0].name, 'vallis');
  assert.equal(select('claude-code', guest), true);
  assert.equal(select('codex', guest), true);
  assert.notDeepEqual(config('codex', owner), saved);
  assert.equal(config('pi'), null);
  assert.equal(select('pi', guest), false);
  assert.equal(config('codex', 'bad_id'), null);
  assert.equal(registerPlatformMcp({ agents: {} }, tools)('codex', guest), false);
  for (const method of ['GET', 'POST', 'DELETE']) {
    assert.equal(routes.get(method).path, saved[0].route);
    assert.deepEqual(routes.get(method).options, { auth: 'local' });
  }
  registerPlatformMcp(bb, tools, classify);
  assert.deepEqual(config('codex'), saved);
});
