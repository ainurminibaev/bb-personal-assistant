import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { organizationOf } from "./team";

/**
 * May this place know of a task of a tracker service (mycelium step 1, a closed marker «есть в личке, здесь закрыто»)?
 * The same rights the place gets its tools by:
 *  - the BB tool catalog, when the service is a catalog source: it is visible to the place's project, or shared with a
 *    grant for this project and, when the grant names chats or threads, this chat or thread (bb tools grant --chat …);
 *  - otherwise the employee's own spaces (organization.yml / employee.yml, kind: tracker, via …:<service>) — a tracker
 *    connected in the employee's folder reaches every conversation of the employee alike.
 * Anything unknown is «no».
 */

export interface CatalogSource {
  server?: string; project?: string; scope?: string; disabled?: boolean; status?: string;
  grants?: { project?: string; threads?: string[] | null; chats?: string[] | null }[];
}
export interface Caller { projectId?: string; projectName?: string; threadId?: string; chat?: string }

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9а-яё_-]+/g, "-").replace(/^-+|-+$/g, "");

function chatMatches(grant: string, caller?: string): boolean {
  if (!caller) return false;
  return grant === caller || (/^group:-\d+$/.test(grant) && caller.startsWith(grant + ":"));
}

export function catalogAllows(src: CatalogSource, c: Caller): boolean {
  if (src.disabled || src.status === "removed") return false;
  if (c.projectName && src.project === c.projectName) return true;
  if (src.scope !== "shared") return false;
  return (src.grants ?? []).some(g => (g.project === "*" || g.project === c.projectId)
    && (!g.threads?.length || Boolean(c.threadId && g.threads.includes(c.threadId)))
    && (!g.chats?.length || g.chats.some(x => chatMatches(x, c.chat))));
}

/** The `spaces:` section of a YAML file, two levels deep: `  key:` + `    field: value`, or `  key: {field: value, …}`. */
export function spacesOf(text: string): Record<string, Record<string, string | string[]>> {
  const out: Record<string, Record<string, string | string[]>> = {};
  const value = (v: string): string | string[] => {
    const t = v.trim();
    if (/^\[.*\]$/.test(t)) return t.slice(1, -1).split(",").map(x => x.trim().replace(/^["']|["']$/g, "")).filter(Boolean);
    return t.replace(/^["']|["']$/g, "");
  };
  let inside = false, cur: string | null = null;
  for (const raw of text.split("\n")) {
    const line = raw.replace(/\s+#.*$/, "").replace(/^#.*$/, "");
    if (!line.trim()) continue;
    if (/^\S/.test(line)) { inside = /^spaces:\s*$/.test(line); cur = null; continue; }
    if (!inside) continue;
    const entry = /^ {2}([\w-]+):\s*(.*)$/.exec(line);
    if (entry) {
      cur = entry[1];
      out[cur] = {};
      const rest = entry[2].trim();
      if (/^\{.*\}$/.test(rest)) {
        for (const part of rest.slice(1, -1).match(/(?:[^,[\]]+|\[[^\]]*\])+/g) ?? []) {
          const i = part.indexOf(":");
          if (i > 0) out[cur][part.slice(0, i).trim()] = value(part.slice(i + 1));
        }
      } else if (rest) out[cur]._ = value(rest);
      continue;
    }
    const field = /^ {4}([\w-]+):\s*(.+)$/.exec(line);
    if (field && cur) out[cur][field[1]] = value(field[2]);
  }
  return out;
}

/** The employee's tracker spaces (organization's for all or for it, minus excluded, plus its own). */
function trackerSpaces(installation: string | undefined): Record<string, string | string[]>[] {
  const org = organizationOf(installation);
  if (!org) return [];
  try {
    const read = (p: string) => existsSync(p) ? spacesOf(readFileSync(p, "utf8")) : {};
    const orgSpaces = read(join(org.clone, "organization.yml"));
    const own = read(join(org.clone, "employees", org.me, "employee.yml"));
    const spaces: Record<string, Record<string, string | string[]>> = {};
    for (const [k, v] of Object.entries(orgSpaces)) {
      const to = v.to ?? "all";
      if (to === "all" || (Array.isArray(to) && to.includes(org.me))) spaces[k] = v;
    }
    const exclude = own.exclude?._;
    for (const k of Array.isArray(exclude) ? exclude : exclude ? [exclude] : []) delete spaces[k];
    for (const [k, v] of Object.entries(own)) if (k !== "exclude") spaces[k] = v;
    return Object.values(spaces).filter(v => v.kind === "tracker");
  } catch { return []; }
}

/** Tracker services of the employee's own spaces. */
export function employeeTrackers(installation: string | undefined): string[] {
  return trackerSpaces(installation).filter(v => typeof v.via === "string" && v.via.includes(":"))
    .map(v => (v.via as string).split(":")[1].trim()).filter(Boolean);
}

/**
 * How the employee's tracker names its tasks, from the tracker space: `keys` — the prefixes of task keys
 * (`keys: [TST, QRX]` → «TST-7»), `links` — the beginnings of task addresses (`links: [https://tracker.example/task/]`).
 * Neither set: nothing is taken from a text by itself — a task is named with `--space`.
 */
export function taskFormat(installation: string | undefined): { prefixes: string[]; links: string[] } {
  const list = (v: string | string[] | undefined) => (Array.isArray(v) ? v : v ? [v] : []).map(x => x.trim()).filter(Boolean);
  const spaces = trackerSpaces(installation);
  return { prefixes: spaces.flatMap(s => list(s.keys)), links: spaces.flatMap(s => list(s.links)) };
}

/** A function telling whether the place may know of tasks of a tracker service. */
export function trackerRights(sources: CatalogSource[] | null, caller: Caller, installation: string | undefined): (service: string) => boolean {
  const own = new Set(employeeTrackers(installation).map(slug));
  return (service: string) => {
    const s = slug(service);
    const catalog = (sources ?? []).filter(x => x.server && slug(x.server) === s);
    if (catalog.length) return catalog.some(x => catalogAllows(x, caller));
    return own.has(s);
  };
}
