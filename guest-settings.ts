import { execFile } from "node:child_process";

/**
 * Before each turn of a guest conversation the guard looks at the agent settings of its folder (guest-thread-guard.py
 * --settings-check): only what the installation put there applies. A shared folder is not changed: a turn there waits
 * while its settings switch the guard off, and the owner is told once. A check that fails or is late is not a pass:
 * the turn waits; only a conversation already known to be the owner's goes on.
 */
export interface SettingsAnswer { guest: boolean; aside?: string[]; off?: string[]; failed?: string }
type Decision = { action: "wait"; reason: string; sendAt: number };
const OWNER_FOR = 30_000, ANSWER_IN = 1200, READY_FOR = 5000, FAILURES = 3;

export function guestSettings(d: {
  check: (threadId: string) => Promise<SettingsAnswer>;
  tell: (text: string) => Promise<unknown>;
  log: (text: string) => void;
  now?: () => number; answerIn?: number;
}) {
  const now = d.now ?? Date.now;
  const owners = new Map<string, number>(), running = new Map<string, Promise<SettingsAnswer>>();
  const ready = new Map<string, { at: number; answer: SettingsAnswer }>();
  let told = new Set<string>(), failures = 0;
  const ask = (threadId: string) => {
    const going = running.get(threadId);
    if (going) return going;
    const next = d.check(threadId).catch(error => ({ guest: true, failed: (error as Error)?.message || "no answer" }) as SettingsAnswer).then(answer => {
      ready.set(threadId, { at: now(), answer });
      if (answer.failed) d.log(`guest settings check failed for ${threadId}: ${answer.failed.slice(0, 200)}`);
      else { failures = 0; told.delete("failed"); }
      return answer;
    }).finally(() => running.delete(threadId));
    running.set(threadId, next);
    return next;
  };
  const tell = (key: string, text: string) => {
    if (told.has(key)) return;
    told.add(key);
    void d.tell(`Владельцу в Telegram от платформы: гостевые разговоры ждут — ${text}`)
      .then(way => d.log(`the owner was told that guest conversations wait: ${String(way).slice(0, 200)}`))
      .catch(error => { told.delete(key); d.log(`the owner was not told: ${(error as Error)?.message?.slice(0, 200)}`); });
  };
  return async (threadId: string): Promise<Decision | undefined> => {
    if ((owners.get(threadId) ?? 0) > now()) return undefined;
    const wait = (reason: string, ms: number): Decision => ({ action: "wait", reason, sendAt: now() + ms });
    // An answer that came after the last turn had stopped waiting for it serves the next attempt, once.
    const kept = ready.get(threadId);
    ready.delete(threadId);
    let answer: SettingsAnswer | "late";
    if (kept && !kept.answer.failed && now() - kept.at < READY_FOR) answer = kept.answer;
    else {
      let timer: NodeJS.Timeout | undefined;
      const late = new Promise<"late">(done => { timer = setTimeout(() => done("late"), d.answerIn ?? ANSWER_IN); });
      answer = await Promise.race([ask(threadId), late]);
      clearTimeout(timer);
      if (answer !== "late") ready.delete(threadId);
    }
    if (answer === "late" || answer.failed) {
      if (owners.has(threadId)) return undefined;
      if (answer === "late") return wait("Проверяются настройки папки разговора.", 1000);
      if (++failures >= FAILURES) tell("failed", `не удаётся проверить настройки агента: ${answer.failed!.slice(0, 200)}. Разговоры продолжатся сами, когда проверка заработает.`);
      return wait("Не удалось проверить настройки папки разговора; проверка повторится.", Math.min(2000 * failures, 60_000));
    }
    if (!answer.guest) {
      owners.set(threadId, now() + OWNER_FOR);
      if (owners.size > 5000) owners.delete(owners.keys().next().value!);
      return undefined;
    }
    owners.delete(threadId);
    if (answer.aside?.length) d.log(`agent settings not made by the installation were set aside in the folder of ${threadId}: ${answer.aside.join(", ")}`);
    if (!answer.off?.length) {
      if (told.size) told = new Set([...told].filter(key => !key.startsWith(threadId + " ")));   // put right: a new case is told again
      return undefined;
    }
    const files = [...new Set(answer.off)].sort().join(", ");
    if (![...told].some(key => key.endsWith(" " + files))) {
      d.log(`agent settings switch the guard off: ${files}`);
      tell(threadId + " " + files, `настройки агента отключают защиту: ${files}. Уберите отключение, и разговоры продолжатся сами.`);
    }
    return wait("Настройки агента в этой папке отключают защиту гостевых разговоров; владельцу сообщено.", 60_000);
  };
}

export const checkWith = (guard: string, dataDir: () => string | undefined) => (threadId: string) =>
  new Promise<SettingsAnswer>((done, fail) => {
    const data = dataDir();
    if (!data) return fail(Error("the BB data folder is not known"));
    execFile("python3", [guard, "--settings-check", threadId, data], { timeout: 10_000, killSignal: "SIGKILL" }, (error, out) => {
      if (error) return fail(error);
      try {
        const answer = JSON.parse(out) as SettingsAnswer;
        if (typeof answer?.guest !== "boolean") throw Error("the settings check gave no answer");
        done(answer);
      } catch (e) { fail(e as Error); }
    });
  });
