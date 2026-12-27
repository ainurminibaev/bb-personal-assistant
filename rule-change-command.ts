import { execFile } from "node:child_process";
import { constants, existsSync } from "node:fs";
import { lstat, mkdir, open, realpath, rename, rm, stat } from "node:fs/promises";
import { basename, dirname, extname, isAbsolute, join, relative, resolve } from "node:path";
import { installerEnv } from "./tools-status";

/**
 * С152: a shared rule or skill changed at the word of a person with access, from a conversation whose agent runs in a sandbox
 * and cannot write outside its own folder (Codex in a group with a folder of its own). Nothing is decided here: the installed
 * guard judges the same «write this file» it judges for an agent without a sandbox — who asked, which rules, the record of it.
 */
export const RULE_CHANGE_USAGE = "bb personal-assistant rule-change <AGENTS.md or a skill's file> --from <the new text, a file in this conversation's folder>";
type Result = { exitCode: number; stdout?: string; stderr?: string };
export type RuleChangeDeps = {
  thread: string | undefined;
  /** The project's folder, whose rules these are, and the folder the conversation itself works in. */
  project: string | undefined; own: string | undefined;
  judge?: (guard: string, thread: string, event: object, cwd: string) => Promise<{ code: number; said: string }>;
};
const MAX = 256 * 1024;

const inside = (path: string, folder: string) => { const r = relative(folder, path); return !!r && !r.startsWith("..") && !isAbsolute(r); };
/** Words the agent works by; hooks, connections and settings are not changed this way. */
export function ruleFile(path: string) {
  const parts = path.split("/"), skills = parts.findIndex((one, i) => /^\.(?:agents|claude|codex)$/.test(one) && parts[i + 1] === "skills");
  return /^(?:AGENTS|CLAUDE)\.md$/.test(parts.at(-1)!) && !parts.includes(".git") || skills >= 0 && parts.length > skills + 3 && !parts.includes(".git");
}

function ask(guard: string, thread: string, event: object, cwd: string): Promise<{ code: number; said: string }> {
  return new Promise(done => {
    const child = execFile("python3", [guard], { encoding: "utf8", timeout: 20_000, cwd, env: { ...installerEnv(), BB_THREAD_ID: thread, VALLIS_RULES_ONLY: "1" } },
      (error, _out, said) => done({ code: error ? typeof error.code === "number" ? error.code : 2 : 0, said }));
    child.stdin?.on("error", () => {}); child.stdin?.end(JSON.stringify(event));
  });
}

export async function ruleChange(argv: string[], deps: RuleChangeDeps): Promise<Result> {
  const refuse = (stderr: string, exitCode = 1): Result => ({ exitCode, stderr });
  if (argv.length !== 3 || argv[1] !== "--from" || argv[0].startsWith("-") || !argv[2]) return refuse(RULE_CHANGE_USAGE, 2);
  const { thread, project, own } = deps;
  if (!thread || !project || !own) return refuse("Команда работает только из разговора.");
  const guard = join(project, ".bb", "hooks", "guest-thread-guard.py");
  if (!existsSync(guard)) return refuse("В папке проекта нет защиты разговоров: кто просит, проверить нельзя. Правила не изменены.");
  const root = await realpath(project), home = await realpath(own);
  const wanted = resolve(root, argv[0]), near = await realpath(dirname(wanted)).catch(() => dirname(wanted));
  const target = await realpath(wanted).catch(() => join(near, basename(wanted)));
  if (!inside(target, root) || !ruleFile(relative(root, target)))
    return refuse("Так меняются только AGENTS.md, CLAUDE.md и файлы навыков этого проекта. Остальное запиши обычным способом.");
  const draft = resolve(home, argv[2]);
  if (!inside(draft, home) || await realpath(draft).catch(() => "") !== draft || relative(home, draft).split("/").some(one => one.startsWith(".")) || extname(draft) !== extname(target))
    return refuse("Новый текст положи обычным файлом в папку этого разговора, с тем же окончанием имени, что у правила.");
  const judge = deps.judge ?? ask;
  const refused = async (tool_name: string, tool_input: object) => {
    const { code, said } = await judge(guard, thread, { hook_event_name: "PreToolUse", cwd: home, tool_name, tool_input }, home);
    return code === 0 ? undefined : refuse(said.trim() || "Защита не ответила. Правила не изменены.");
  };
  const unread = await refused("Read", { file_path: draft });
  if (unread) return unread;
  let text: Buffer;
  const file = await open(draft, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const size = await file.stat();
    // A folder on the way may have become a link since the check.
    const there = await realpath(draft) === draft ? await stat(draft) : undefined;
    if (there?.ino !== size.ino || there.dev !== size.dev) return refuse("Файл с новым текстом изменился. Правила не изменены.");
    if (!size.isFile() || size.size > MAX) return refuse("Новый текст — обычный файл не больше 256 КБ.");
    text = await file.readFile();
  } finally { await file.close(); }
  if (!text.toString("utf8").trim() || text.includes(0)) return refuse("Новый текст пуст или это не текст. Правила не изменены.");
  // Asked last: with this answer the guard writes down who changes the rules.
  const unwritten = await refused("Write", { file_path: target, content: "" });
  if (unwritten) return unwritten;
  await mkdir(dirname(target), { recursive: true });
  // The place may have been made since the check: it must still be the one that was judged.
  if (join(await realpath(dirname(target)), basename(target)) !== target || (await lstat(target).catch(() => undefined))?.isSymbolicLink()) return refuse("Место файла изменилось. Правила не изменены.");
  const mode = (await stat(target).catch(() => undefined))?.mode ?? 0o644, fresh = `${target}.${process.pid}.new`;
  try {
    const out = await open(fresh, "wx", mode & 0o777);
    try { await out.writeFile(text); await out.sync(); } finally { await out.close(); }
    await rename(fresh, target);
  } catch (error) { await rm(fresh, { force: true }); return refuse(`Не записалось: ${(error as Error).message}`); }
  return { exitCode: 0, stdout: `Записано: ${relative(root, target)}. Правило действует со следующего хода каждого разговора; в git его сохраняют отдельно.\n` };
}
