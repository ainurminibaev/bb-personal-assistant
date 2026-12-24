import {
  announced, describe, dueAt, endText, FAILURES_TO_STOP, formatRead, HOLD_SECONDS, isFloodWait, newId, noticeText, parseUntil,
  POLL_MS, readUpTo, step, type ReadResult, type Watch, type WatchReader,
} from "./watch.ts";

export const WATCH_USAGE = [
  "bb personal-assistant watch add --chat <id> [--topic <id>] [--mode personal|shared] [--after <message id>] [--thread <thread>] --until <24h | 90m | ГГГГ-ММ-ДДTчч:ммZ> [--case <id>] [--title TEXT]",
  "bb personal-assistant watch list [--all] | cancel <id> | read <id>",
].join("\n");

const KEY = "watch:list";

/** An example moment for the refusal text: a few hours from now, in UTC, never a date already past. */
export function exampleUntil(now: number): string {
  return new Date(Math.ceil((now + 3 * 3_600_000) / 3_600_000) * 3_600_000).toISOString().slice(0, 16) + "Z";
}

type Kv = { get<T>(key: string): Promise<T | undefined>; set(key: string, value: unknown): Promise<void> };
type Result = { exitCode: number; stdout?: string; stderr?: string };

export interface WatchDeps {
  kv: Kv;
  /** The thread is there and not archived. */
  alive(threadId: string): Promise<boolean>;
  ancestors(threadId: string): Promise<string[]>;
  send(threadId: string, text: string): Promise<void>;
  reader: WatchReader;
  /** The owner's coordinator conversation of this installation, if any. */
  ownerThread(): string | undefined;
  /** «Мой Telegram»: the conversation's Telegram caller (null — not bound to Telegram). */
  callerOf(threadId: string): Promise<{ isOwner: boolean; chatKind?: "owner" | "person" | "group"; askedBy?: number[] } | null>;
  now?: () => number;
  /** Waits `ms` or until the signal aborts (tests replace it). */
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>;
}

const realSleep = (ms: number, signal?: AbortSignal) => new Promise<void>(resolve => {
  if (signal?.aborted) return resolve();
  const timer = setTimeout(done, ms);
  function done() { clearTimeout(timer); signal?.removeEventListener("abort", done); resolve(); }
  signal?.addEventListener("abort", done, { once: true });
});

function flag(argv: string[], name: string): string | undefined {
  const i = argv.indexOf(name);
  return i >= 0 ? argv[i + 1] : undefined;
}

const int = (s: string | undefined) => s !== undefined && /^-?\d+$/.test(s) ? Number(s) : undefined;

export function watches(deps: WatchDeps) {
  const now = () => (deps.now ?? Date.now)();
  let lock: Promise<unknown> = Promise.resolve();
  const locked = <T>(fn: () => Promise<T>): Promise<T> => {
    const run = lock.then(fn, fn);
    lock = run.catch(() => undefined);
    return run;
  };
  const load = async () => (await deps.kv.get<Watch[]>(KEY)) ?? [];
  const save = (list: Watch[]) => deps.kv.set(KEY, list);

  /** The owner's conversation or one of its subthreads: sees and manages every subscription of the installation. */
  const ownerSide = async (threadId: string) => {
    const owner = deps.ownerThread();
    return Boolean(owner) && (threadId === owner || (await deps.ancestors(threadId).catch(() => [])).includes(owner!));
  };

  /** Who may act on a subscription: its thread, the conversation that made it, and the owner's side. */
  const mayTouch = async (w: Watch, threadId: string) => threadId === w.thread || threadId === w.creator || await ownerSide(threadId);

  async function add(argv: string[], threadId: string): Promise<Result> {
    const chat = int(flag(argv, "--chat"));
    const topic = int(flag(argv, "--topic"));
    const mode = (flag(argv, "--mode") ?? "personal") as Watch["mode"];
    const afterArg = flag(argv, "--after");
    const after = int(afterArg);
    const target = flag(argv, "--thread") ?? threadId;
    const until = parseUntil(flag(argv, "--until") ?? "", now());
    if (chat === undefined) return { exitCode: 2, stderr: "Нужен --chat <id> чата." };
    if (mode !== "personal" && mode !== "shared") return { exitCode: 2, stderr: "--mode: personal или shared." };
    if (afterArg !== undefined && (after === undefined || after < 0)) return { exitCode: 2, stderr: "--after — номер сообщения." };
    if (until === null) return { exitCode: 2, stderr: `Нужен --until: момент в будущем, не дальше 24 часов (${exampleUntil(now())}, 24h, 90m); по сроку тред получит одно сообщение и сам решит, подписаться ли заново.` };

    // Rights: the reading goes with the creator's rights; the subscription goes only to a thread the creator answers for.
    const caller = await deps.callerOf(threadId).catch(() => null);
    if (!caller) return { exitCode: 1, stderr: "Этот разговор не связан с Telegram: подписку ставит разговор, которому разрешено читать этот чат (тред проекта просит помощника)." };
    if (target !== threadId && !caller.isOwner && !(await deps.ancestors(target).catch(() => [])).includes(threadId))
      return { exitCode: 1, stderr: "Подписать можно себя или свой подтред." };
    if (!await deps.alive(target)) return { exitCode: 1, stderr: `Тред ${target} не найден или в архиве.` };

    const probe: Watch = {
      id: newId(), source: "telegram", mode, chat, ...(topic ? { topic } : {}), title: flag(argv, "--title") ?? `чат ${chat}`,
      after: after ?? 0, seen: after ?? 0, thread: target, creator: threadId, until,
      ...(caller.askedBy?.length ? { by: caller.askedBy } : {}),
      ...(flag(argv, "--case") ? { caseId: flag(argv, "--case") } : {}),
      createdAt: now(), pending: [], answered: 0, files: 0, pendingFiles: 0, notices: 0, failures: 0,
    };
    // The first look checks the right to read this chat now and fixes the window when --after is not given.
    const first = await deps.reader.poll(probe);
    if (!first.ok) return { exitCode: 1, stderr: `Читать этот чат нельзя: ${first.message} (${first.code}).` };
    // A group conversation knows who is talking only during a turn started by a message there. The owner's own
    // forum passed the service's check just now (personal mode is refused in any other group); later looks go
    // with the rights of his own conversation, so the subscription lives on between turns.
    const owner = deps.ownerThread();
    const reader = mode === "personal" && caller.chatKind === "group" && caller.isOwner && owner && owner !== threadId ? owner : undefined;
    const newest = first.messages.reduce((m, x) => Math.max(m, x.id), 0);
    const w: Watch = {
      ...probe,
      ...(reader ? { reader } : {}),
      title: flag(argv, "--title") || first.title || probe.title,  // a forum may come without a title
      ...(after === undefined ? { after: newest, seen: newest } : {}),
    };
    await locked(async () => save([...(await load()), w]));
    wake();
    return { exitCode: 0, stdout: `${w.id}\nПодписка на ответ в «${w.title}» после сообщения №${w.after}: тред ${w.thread} получит одно уведомление на серию ответов — через минуту тишины после последнего сообщения, не позже 2 минут от первого (следующее — после \`watch read\`), до ${new Date(w.until).toISOString().slice(0, 16).replace("T", " ")} UTC.` };
  }

  async function list(argv: string[], threadId: string): Promise<Result> {
    const all = argv.includes("--all") && await ownerSide(threadId);
    const rows = (await load()).filter(w => all || w.thread === threadId || w.creator === threadId);
    return { exitCode: 0, stdout: rows.map(describe).join("\n") || "Подписок нет." };
  }

  async function cancel(id: string | undefined, threadId: string): Promise<Result> {
    const w = (await load()).find(x => x.id === id);
    if (!w || !await mayTouch(w, threadId)) return { exitCode: 1, stderr: `Подписки ${id ?? ""} нет среди твоих.` };
    await locked(async () => save((await load()).filter(x => x.id !== w.id)));
    return { exitCode: 0, stdout: `Подписка ${w.id} на «${w.title}» снята.` };
  }

  async function read(id: string | undefined, threadId: string): Promise<Result> {
    const w = (await load()).find(x => x.id === id);
    if (!w || !await mayTouch(w, threadId)) return { exitCode: 1, stderr: `Подписки ${id ?? ""} нет среди твоих.` };
    const res = await deps.reader.history(w, 200);
    if (!res.ok) return { exitCode: 1, stderr: `Прочитать не удалось: ${res.message} (${res.code}).` };
    const files = new Map<number, string>();
    const problems: string[] = [];
    for (const m of res.messages.filter(x => x.id > w.after && x.file && !x.own).slice(-10)) {
      const got = await deps.reader.download(w, m.id);
      if (got.ok) files.set(m.id, got.path);
      else problems.push(`файл №${m.id} не скачан: ${got.message}`);
    }
    // Read: what it saw is announced, and the person's next message wakes the thread again.
    const upTo = res.messages.reduce((m, x) => Math.max(m, x.id), 0);
    await locked(async () => save((await load()).map(x => x.id === w.id ? readUpTo(x, upTo) : x)));
    return { exitCode: 0, stdout: [formatRead(w, res.messages, files), ...problems].join("\n") };
  }

  async function run(argv: string[], ctx: { threadId?: string }): Promise<Result> {
    if (!ctx.threadId) return { exitCode: 2, stderr: "Команда работает из треда BB." };
    const [sub, ...rest] = argv;
    if (sub === "add") return add(rest, ctx.threadId);
    if (sub === "list") return list(rest, ctx.threadId);
    if (sub === "cancel") return cancel(rest[0], ctx.threadId);
    if (sub === "read") return read(rest[0], ctx.threadId);
    return { exitCode: 2, stderr: WATCH_USAGE };
  }

  /** One pass over the live subscriptions; the caller repeats it after `wait`. */
  async function tick(): Promise<void> {
    const snapshot = await load();
    if (!snapshot.length) return;
    const done = new Map<string, Watch | null>();
    for (const w of snapshot) {
      const t = now();
      if (!await deps.alive(w.thread).catch(() => true)) { done.set(w.id, null); continue; }
      if (t >= w.until) {
        await deps.send(w.thread, endText(w, "expired")).catch(() => undefined);
        done.set(w.id, null);
        continue;
      }
      const res: ReadResult = await deps.reader.poll(w)
        .catch(e => ({ ok: false as const, code: "read_failed", message: (e as Error).message, fatal: false }));
      if (!res.ok && isFloodWait(res.code)) {
        // Telegram asked the account to wait: the service sends nothing until then; the subscription just waits.
        done.set(w.id, { ...w, lastError: res.message });
        continue;
      }
      if (!res.ok) {
        const failures = w.failures + 1;
        if (res.fatal || failures >= FAILURES_TO_STOP) {
          await deps.send(w.thread, endText(w, "failed", res.message)).catch(() => undefined);
          done.set(w.id, null);
        } else done.set(w.id, { ...w, failures, lastError: res.message });
        continue;
      }
      const { watch, notice } = step(w, res.messages, t);
      if (!notice) { done.set(w.id, watch); continue; }
      const sent = await deps.send(w.thread, noticeText(watch, notice)).then(() => true, () => false);
      done.set(w.id, sent ? announced(watch) : watch);
    }
    // Merge: a subscription cancelled or added while reading stays as the command left it.
    await locked(async () => {
      const current = await load();
      await save(current.flatMap(w => done.has(w.id) ? (done.get(w.id) ? [done.get(w.id)!] : []) : [w]));
    });
  }

  // ----- waiting for news between passes -----
  const inflight = new Map<string, Promise<boolean>>();
  let wakeUp: (() => void) | null = null;
  function wake() { wakeUp?.(); }

  /**
   * Between passes: the service holds one look per subscription (HOLD_SECONDS) and answers on the Telegram event, so
   * this returns within a second of the person's message; it also returns when a waiting series closes (QUIET_MS /
   * CAP_MS), so the notice is not late. A look still held from the last wait is reused, not doubled. A service that
   * cannot hold (or refuses) answers at once: then the passes come every POLL_MS.
   */
  async function wait(signal?: AbortSignal): Promise<void> {
    const sleep = deps.sleep ?? realSleep;
    const started = Date.now();
    const live = (await load()).filter(w => w.until > now());
    const due = live.map(dueAt).filter((t): t is number => t !== undefined);
    const dueIn = due.length ? Math.max(0, Math.min(...due) - now()) : undefined;
    const news = live.map(w => {
      let look = inflight.get(w.id);
      if (!look) {
        look = deps.reader.poll(w, HOLD_SECONDS)
          .then(r => r.ok && r.messages.some(m => m.id > w.seen), () => false)
          .finally(() => inflight.delete(w.id));
        inflight.set(w.id, look);
      }
      return look;
    });
    const stop = new AbortController();  // ends the series timer once this wait is over
    const heard = await new Promise<boolean>(resolve => {
      wakeUp = () => resolve(true);
      signal?.addEventListener("abort", () => resolve(true), { once: true });
      for (const look of news) void look.then(got => { if (got) resolve(true); });
      if (dueIn !== undefined) void sleep(dueIn, signal ? AbortSignal.any([signal, stop.signal]) : stop.signal).then(() => resolve(true));
      void Promise.all(news).then(() => resolve(false));
      if (!news.length) resolve(false);
    });
    wakeUp = null;
    stop.abort();
    const left = POLL_MS - (Date.now() - started);
    if (!heard && left > 0) await sleep(left, signal);
  }

  return { run, tick, wait };
}
