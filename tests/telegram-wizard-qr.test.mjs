import "./host-isolation.mjs";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../telegram-account/service/wizard.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const oldQr = "data:image/svg+xml;base64,b2xk";
const newQr = "data:image/svg+xml;base64,bmV3";
const ok = qr_data_url => ({ ok: true, result: { phase: "qr", qr_data_url } });

test("QR polls replace the image without rerendering and stop when the link expires", async () => {
  const expiryMessage = "Срок действия ссылки истёк. Запросите новую ссылку у бота в личке.";
  const replies = [ok(oldQr), ok(oldQr), ok(newQr), { ok: false, error: { message: expiryMessage } }];
  const timers = new Map();
  let seq = 0;
  let renders = 0;
  let markup;
  let image;
  let replacements = 0;
  const app = {
    set innerHTML(value) {
      renders++;
      markup = value;
      const src = value.match(/id="loginQr"[^>]+src="([^"]+)"/)?.[1];
      image = src ? {
        getAttribute: name => name === "src" ? imageSrc : null,
        set src(value) { replacements++; imageSrc = value; },
      } : null;
      imageSrc = src;
    },
  };
  let imageSrc;
  const status = { classList: { toggle() {} }, textContent: "" };
  vm.runInNewContext(script, {
    document: { getElementById: id => ({ app, status, stepTitle: { focus() {} }, loginQr: image })[id] },
    location: { hash: "", pathname: "/connect" },
    fetch: async path => {
      assert.equal(path, "/api/state");
      assert.ok(replies.length);
      return { json: async () => replies.shift() };
    },
    setTimeout: fn => { timers.set(++seq, fn); return seq; },
    clearTimeout: id => timers.delete(id),
  });
  await new Promise(resolve => setImmediate(resolve));
  const runPoll = async () => {
    assert.equal(timers.size, 1);
    const [[id, fn]] = timers;
    timers.delete(id);
    await fn();
  };
  assert.equal(imageSrc, oldQr);
  await runPoll();
  assert.equal(replacements, 0);
  const oldImage = image;
  await runPoll();
  assert.equal(renders, 1);
  assert.equal(replacements, 1);
  assert.equal(image, oldImage);
  assert.equal(imageSrc, newQr);
  await runPoll();
  assert.equal(image, null);
  assert.match(markup, /Срок действия ссылки истёк/);
  assert.equal(timers.size, 0);
});
