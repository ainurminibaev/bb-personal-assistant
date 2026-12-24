import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { installerEnv, PACKAGE } from "./tools-status";

type Answer = { exitCode: number; stdout?: string; stderr?: string };
export const RULES_USAGE = "bb personal-assistant rules-update run | status | pause | resume | rollback";

function start(args: string[]): Promise<Answer> {
  return new Promise(resolve => execFile("python3", args, { timeout: 240_000, maxBuffer: 4 << 20, env: installerEnv() },
    (error, stdout, stderr) => resolve({ exitCode: error ? (typeof error.code === "number" ? error.code : 1) : 0,
      stdout: String(stdout), stderr: String(stderr).slice(-2000) })));
}

/**
 * С146: the organization's rules reach the working folders by themselves; the work is in rules_update.py. The schedule
 * calls it from the server (no thread); in a conversation only the owner's may — a version of the rules is everybody's.
 * It is switched on from the server's shell only (`rules_update.py enable`), after main is protected.
 */
export async function runRules(argv: string[], caller: { threadId?: string; owner: boolean }, data: string | undefined,
  run = start): Promise<Answer> {
  if (argv.length !== 1 || !["run", "status", "pause", "resume", "rollback"].includes(argv[0]))
    return { exitCode: 2, stderr: `usage: ${RULES_USAGE}` };
  if (caller.threadId && !caller.owner)
    return { exitCode: 1, stderr: "Версией правил организации распоряжается владелец — в своём разговоре." };
  const script = join(PACKAGE, "rules_update.py");
  if (!data || !existsSync(script)) return { exitCode: 1, stderr: "Обновление правил на этой установке недоступно." };
  return run([script, "--state", join(data, "rules-update"), argv[0]]);
}
