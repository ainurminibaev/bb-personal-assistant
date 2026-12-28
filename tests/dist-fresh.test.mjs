import "./host-isolation.mjs";
// С165: most tests load dist/server.js. A set run on a build older than the sources checks yesterday's code and passes —
// so an old build fails the set and says what to do.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SKIP = new Set(["node_modules", "dist", "tests", "plugins", ".git"]);   // plugins/ are built on their own
const sources = folder => readdirSync(folder, { withFileTypes: true }).flatMap(e =>
  e.isDirectory() ? (SKIP.has(e.name) || e.isSymbolicLink() ? [] : sources(join(folder, e.name)))
    : /\.ts$|^package\.json$/.test(e.name) ? [join(folder, e.name)] : []);

test("dist is built from these very sources: `bb plugin build .` before the set", () => {
  const built = join(ROOT, "dist", "server.js");
  assert.ok(existsSync(built), "no dist/server.js: run `bb plugin build .` first");
  const at = statSync(built).mtimeMs, newer = sources(ROOT).filter(f => statSync(f).mtimeMs > at);
  assert.deepEqual(newer.map(f => f.slice(ROOT.length)), [], "changed after the build: run `bb plugin build .` and the set again");
});
