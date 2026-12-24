import { execFile } from "node:child_process";
import { statSync } from "node:fs";
import { dirname, join } from "node:path";

/** The organisation's list of working tools (docs/install.md). While it cannot be read, commands stop in every guest
 * conversation, so the owner hears of it once, before the people in the chats do; after a repair the next time counts anew. */
const LIST = join("/etc/vallis-guest-guard", `${process.getuid?.() ?? 0}.json`);
const KEY = "guest-tools:unreadable";

export const GUEST_TOOLS_TEXT = "Владельцу в Telegram от платформы: список рабочих инструментов на сервере не читается, поэтому во всех " +
  "группах и личках других людей агент сейчас не выполняет команды; ответы по самому чату работают. Администратору сервера: поставить " +
  "список заново командой setup.py server-modules --guest-tools; если файл испорчен, она скажет, что с ним сделать (docs/install.md).";

interface Kv { get<T>(key: string): Promise<T | undefined | null>; set(key: string, value: unknown): Promise<unknown> }

/** true — unreadable, false — in order or not there, null — not known now. The guard itself judges: it is the one that stops. */
export function listUnreadable(guard: string): Promise<boolean | null> {
  return new Promise(resolve => execFile("python3", ["-B", guard, "--work-tools-check"], { encoding: "utf8", timeout: 10_000 }, (error, out) => {
    try { resolve(error ? null : (JSON.parse(out) as { unreadable?: boolean }).unreadable === true); } catch { resolve(null); }
  }));
}

function stamp(path: string): string {
  const of = (p: string) => { try { const s = statSync(p); return `${s.ino}:${s.ctimeMs}:${s.size}`; } catch (e) { return String((e as { code?: string }).code); } };
  return `${of(path)} ${of(dirname(path))}`;
}

/** Called every minute; the guard is started only when the file has changed since the last answer. */
export function guestToolsWatch(kv: Kv, send: (text: string) => Promise<unknown>, check: () => Promise<boolean | null>, path = LIST) {
  let known = "", said = false, busy = false;
  return async (): Promise<boolean> => {
    const now = stamp(path);
    if (busy || now === known) return false;
    busy = true;
    try {
      const bad = await check();
      if (bad === null) return false;
      const stored = (await kv.get<boolean>(KEY)) === true, told = said || stored;
      if (bad && !told) await send(GUEST_TOOLS_TEXT);   // not sent: asked again in a minute
      said = bad;   // also when BB's store does not take it
      if (bad !== stored) await kv.set(KEY, bad);
      known = now;
      return bad && !told;
    } finally { busy = false; }
  };
}
