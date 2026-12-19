import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { telegramClientConfig } from "../integrations/client-config.ts";
import { UnixSocketClient } from "../integrations/socket-client.ts";

test("the registered socket and HTTPS origin are selected by client UID; unbound accounts keep the legacy default", async t => {
  const dir = mkdtempSync(join(tmpdir(), "tg-bindings-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  t.mock.method(process, "getuid", () => 50001);
  const override = process.env.VALLIS_TG_SOCKET;
  t.after(() => {
    if (override === undefined) delete process.env.VALLIS_TG_SOCKET;
    else process.env.VALLIS_TG_SOCKET = override;
  });
  delete process.env.VALLIS_TG_SOCKET;
  assert.deepEqual(telegramClientConfig(50003, dir), {socketPath: "/run/vallis-integrations/telegram.sock"});
  process.env.VALLIS_TG_SOCKET = "/run/dev/override.sock";
  for (const [uid, name] of [[50001, "alpha"], [50002, "beta"]]) {
    const config = {socketPath: `/run/vallis-integrations/telegram-${name}.sock`, publicOrigin: `https://${name}.example.org`};
    writeFileSync(join(dir, `${uid}.json`), JSON.stringify(config));
    assert.deepEqual(telegramClientConfig(uid, dir), config);
  }
  assert.equal(telegramClientConfig(undefined, dir).publicOrigin, "https://alpha.example.org");
  assert.equal(telegramClientConfig(50003, dir).socketPath, "/run/dev/override.sock");
  writeFileSync(join(dir, "50001.json"), "not valid JSON");
  const transport = new UnixSocketClient(() => telegramClientConfig(undefined, dir).socketPath);
  const error = await transport.call("health", null);
  assert.equal(error.error.code, "service_unavailable");
  assert.match(error.error.message, /installation configuration/);
});

test("an installation without a sign-in page (its session moved in) has a socket and no HTTPS origin", t => {
  const dir = mkdtempSync(join(tmpdir(), "tg-bindings-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  writeFileSync(join(dir, "0.json"), JSON.stringify({instance: "pa", socketPath: "/run/vallis-integrations/telegram-pa.sock",
    publicOrigin: null, wizardPort: null}));
  assert.deepEqual(telegramClientConfig(0, dir), {socketPath: "/run/vallis-integrations/telegram-pa.sock"});
  writeFileSync(join(dir, "0.json"), JSON.stringify({socketPath: "/run/vallis-integrations/telegram-pa.sock",
    publicOrigin: "http://plain.example.org"}));
  assert.throws(() => telegramClientConfig(0, dir), /Invalid My Telegram client configuration/);
});
