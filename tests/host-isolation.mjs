// Imported first by every test file: the plugin must not see what this host
// has installed. A server with a connected «Мой Telegram» account (binding in
// /etc) or with the credentials store and commitments tools on the PATH would
// otherwise change the tools and skills under test, or reach a live service.
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

if (!process.env.VALLIS_TG_CLIENT_DIR) {
  const dir = mkdtempSync(join(tmpdir(), "vallis-tg-clients-"));
  process.env.VALLIS_TG_CLIENT_DIR = dir;
  process.on("exit", () => rmSync(dir, {recursive: true, force: true}));
}

// Tests that need these tools put a stub of their own in front of the PATH.
const installed = ["vallis-secret", "vallis-commitments"];
process.env.PATH = (process.env.PATH ?? "").split(":")
  .filter(dir => !dir || !installed.some(name => existsSync(join(dir, name)))).join(":");
