/**
 * One store per installation: commitments, case cards and traces (`<folder>/local/{commitments,cases,traces}`).
 *
 * Two folders can hold it: the coordinator project's folder of the settings (the assistants installed before the
 * plugin had a folder of its own, and employees whose owner chat was bound at installation) and this plugin's own
 * data folder next to its data.db (in BB's backup, never inside an organization's git copy). The store is where the
 * data already is; a new installation starts in the plugin's folder. When both hold data (the coordinator was bound
 * after the first records were written, so the later ones went elsewhere) the coordinator folder's records are moved
 * into the plugin's folder once — nothing is lost and nothing is asked of anyone; what was moved stays next to it as
 * `<name>.merged-<date>` for a later look.
 */
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, statSync } from "node:fs";
import { join } from "node:path";

const KINDS = ["commitments", "cases", "traces"] as const;
const local = (folder: string, kind: string) => join(folder, "local", kind);
const files = (dir: string) => { try { return readdirSync(dir); } catch { return []; } };

/** Records of a kind, not the empty settings a first call leaves (a config.json with no chats, a lock, an index). */
export function holds(folder: string | undefined, kind: (typeof KINDS)[number]): boolean {
  if (!folder) return false;
  const dir = local(folder, kind);
  if (kind === "commitments") return existsSync(join(dir, "ledger.json"));
  if (kind === "cases") return files(dir).some(f => /^c-.*\.md$/.test(f));
  return files(dir).some(f => f.endsWith(".jsonl") && statSync(join(dir, f)).size > 0);
}

const holdsAny = (folder: string | undefined) => KINDS.some(k => holds(folder, k));

/** The folder of the store, the plugin's own unless only the coordinator's holds data. */
export function storeHome(coordinator: string | undefined, plugin: string | undefined, project?: string): string | undefined {
  if (coordinator && plugin && coordinator !== plugin && holdsAny(coordinator) && !holdsAny(plugin)) return coordinator;
  return plugin || coordinator || project;
}

/** Move the coordinator folder's records into the plugin's folder when both hold some. Returns what was moved. */
export function mergeStore(from: string | undefined, to: string | undefined, now = new Date()): string[] {
  if (!from || !to || from === to || !holdsAny(from) || !holdsAny(to)) return [];
  const stamp = now.toISOString().slice(0, 19).replace(/[-:]/g, "");
  const moved: string[] = [];
  const retire = (kind: string) => {
    const dir = local(from, kind);
    if (existsSync(dir)) renameSync(dir, `${dir}.merged-${stamp}`);
  };
  for (const kind of KINDS) {
    const src = local(from, kind), dst = local(to, kind);
    if (!holds(from, kind)) { retire(kind); continue; }
    if (kind === "commitments") {
      // Two lists cannot be joined number by number: the one already here stays, the other is only kept aside.
      if (!holds(to, kind)) {
        if (existsSync(dst)) renameSync(dst, `${dst}.replaced-${stamp}`);   // a first call's empty settings
        mkdirSync(join(to, "local"), { recursive: true, mode: 0o700 });
        renameSync(src, dst);
        moved.push("commitments");
        continue;
      }
    } else if (kind === "cases") {
      mkdirSync(dst, { recursive: true, mode: 0o700 });
      const index = join(dst, "index.md");
      const lines = (p: string) => existsSync(p) ? readFileSync(p, "utf8").split("\n").filter(l => l.includes(" | ")) : [];
      const known = new Set(lines(index).map(l => l.split(" | ")[0].trim()));
      for (const f of files(src).filter(f => /^c-.*\.md$/.test(f))) {
        const id = f.slice(0, -3);
        if (known.has(id) || existsSync(join(dst, f))) continue;   // ids are unique per store; never overwrite
        renameSync(join(src, f), join(dst, f));
        const line = lines(join(src, "index.md")).find(l => l.split(" | ")[0].trim() === id);
        if (line) appendFileSync(index, line + "\n", { mode: 0o600 });
        moved.push(`cases/${f}`);
      }
    } else {
      mkdirSync(dst, { recursive: true, mode: 0o700 });
      for (const f of files(src).filter(f => f.endsWith(".jsonl"))) {
        const have = new Set(existsSync(join(dst, f)) ? readFileSync(join(dst, f), "utf8").split("\n") : []);
        const add = readFileSync(join(src, f), "utf8").split("\n").filter(l => l.trim() && !have.has(l));
        if (add.length) appendFileSync(join(dst, f), add.join("\n") + "\n", { mode: 0o600 });
        moved.push(`traces/${f}`);
      }
    }
    retire(kind);
  }
  return moved;
}
