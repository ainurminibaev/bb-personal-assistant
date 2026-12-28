import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

/**
 * С136: the agent's working tools in people's words, for the bridge's question about a chat's data access. Read at the
 * moment of the question from what is really connected: names of connections only, never addresses or values. A
 * connection without a known name is «другие подключения» — internal names are not shown.
 */
const NAMES: [RegExp, string][] = [
  [/^google[-_]?workspace/, "Google Диск, документы и таблицы"],
  [/^google[-_]?sheets/, "Google Таблицы"],
  [/yougile/, "задачи в YouGile"],
  [/bitrix/, "Битрикс24"],
  [/jira/, "задачи в Jira"],
  [/notion/, "Notion"],
  [/github/, "GitHub"],
];
// The platform's own helpers and the browser, which is named separately.
const SERVICE = /^(context-mode|vallis_guest_platform|bb([-_].*)?|vallis|chrome-devtools|playwright|browser.*)$/;

const read = (path: string) => { try { return readFileSync(path, "utf8"); } catch { return ""; } };
const json = (path: string): any => { try { return JSON.parse(read(path)); } catch { return undefined; } };

/** Names of the servers in a Codex config; one switched off there is not connected. */
export function codexServers(text: string) {
  const names = new Map<string, boolean>();
  let current: string | undefined;
  for (const line of text.split("\n")) {
    const table = /^\s*\[\s*([^\]]+?)\s*\]/.exec(line)?.[1];
    if (table !== undefined) {
      current = /^mcp_servers\.(?:"([^"]+)"|([\w-]+))$/.exec(table)?.slice(1).find(Boolean);
      if (current) names.set(current, true);
    } else if (current && /^\s*enabled\s*=\s*false\b/.test(line)) names.set(current, false);
  }
  return [...names].filter(([, on]) => on).map(([name]) => name);
}

export function connections(folder: string | undefined, home = homedir(), codexHome = process.env.CODEX_HOME || join(home, ".codex")) {
  const claude = (path: string) => Object.keys(json(path)?.mcpServers ?? {});
  return [...new Set([
    ...claude(join(home, ".claude.json")), ...codexServers(read(join(codexHome, "config.toml"))),
    ...(folder ? [...claude(join(folder, ".mcp.json")), ...codexServers(read(join(folder, ".codex", "config.toml")))] : []),
  ])];
}

/** The project's own sources of the tool catalog; one switched off there is not connected. */
export function catalogSources(folder: string | undefined) {
  const all = folder ? json(join(folder, ".bb", "tool-sources.json"))?.mcpServers ?? {} : {};
  return Object.keys(all).filter(name => all[name]?.enabled !== false);
}

/** Is the agent connected to Bitrix24 — by a tool of its own or through the catalog? */
export const hasBitrix = (folder: string | undefined, home?: string, codexHome?: string) =>
  [...connections(folder, home, codexHome), ...catalogSources(folder)].some(name => /bitrix/i.test(name));

type Recorded = { name: string; what?: string; commands: string[]; connections: string[] };
/** С36: the tools the organisation wrote down for this employee (guest-tools.json, work_tools.py checks it). */
export function recordedTools(folder: string | undefined): Recorded[] {
  const strings = (v: unknown) => Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  const file = folder ? json(join(folder, "guest-tools.json")) : undefined, list = (file?.workTools ?? file)?.tools;
  return (Array.isArray(list) ? list : []).flatMap((t: any) => typeof t?.name === "string" && t.name.trim() && !t.name.includes("://")
    ? [{ name: t.name.trim().slice(0, 100), ...(typeof t.what === "string" && t.what.trim() && { what: t.what.trim().slice(0, 200) }),
        commands: strings(t.commands), connections: strings(t.connections) }] : []);
}

export function workingTools(folder: string | undefined, opts: { home?: string; codexHome?: string; list?: string } = {}): string[] {
  const recorded = recordedTools(folder), known = new Set(recorded.flatMap(t => t.connections));
  const names: string[] = recorded.map(t => t.name);
  let other = false;
  for (const server of connections(folder, opts.home, opts.codexHome)) {
    if (SERVICE.test(server) || known.has(server)) continue;
    const name = NAMES.find(([pattern]) => pattern.test(server.toLowerCase()))?.[1];
    if (name) names.push(name); else other = true;
  }
  const google = NAMES[0][1];
  const result = [...new Set(names)].filter(name => name !== NAMES[1][1] || !names.includes(google));
  const installed = (id: string) => !!folder &&
    (json(join(folder, "local", "tools-report.json"))?.tools ?? []).some((t: any) => t?.id === id && t.state === "installed");
  if (installed("persistent-browser") || installed("browser")) result.push("браузер");
  const list = opts.list ?? join("/etc/vallis-guest-guard", `${process.getuid?.() ?? 0}.json`);
  const commands: unknown = json(list)?.workTools?.commands;
  if (Array.isArray(commands) && commands.some(c => !recorded.some(t => t.commands.includes(c)))) result.push("рабочие программы организации");
  if (result.length > 15) { result.length = 15; other = true; }   // a question, not a catalogue
  if (other) result.push("другие подключения");
  return result;
}
