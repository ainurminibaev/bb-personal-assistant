import {
  announced, describe, endText, FAILURES_TO_STOP, formatRead, newId, noticeText, parseUntil, READ_LIMIT, step,
  type ReadResult, type Watch, type WatchReader, type WatchSource,
} from "./watch.ts";

export const WATCH_USAGE = [
  "bb personal-assistant watch add --chat <id> [--topic <id>] [--mode personal|shared] [--after <message id>] [--thread <thread>] --until <2026-12-20T18:00 | 2d | 36h> [--case <id>] [--title TEXT]",
  "bb personal-assistant watch list [--all] | cancel <id> | read <id>",
].join("\n");

const KEY = "watch:list";

type Kv = { get<T>(key: string): Promise<T | undefined>; set(key: string, value: unknown): Promise<void> };
type Result = { exitCode: number; stdout?: string; stderr?: string };

export interface WatchDeps {
  kv: Kv;
  /** The thread is there and not archived. */
  alive(threadId: string): Promise<boolean>;
  ancestors(threadId: string): Promise<string[]>;
  send(threadId: string, text: string): Promise<void>;
  readers: Record<WatchSource, Pick<WatchReader, "read" | "download">>;
  /** Which source reads the chats of this installation: the installation's own command when set, else «Мой Telegram». */
  source(): WatchSource;
  /** The owner's coordinator conversation of this installation, if any. */
  ownerThread(): string | undefined;
  /** «Мой Telegram»: the conversation's Telegram caller (null — not bound to Telegram). */
  callerOf(threadId: string): Promise<{ isOwner: boolean } | null>;
  now?: () => number;
}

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

  /** The owner's conversation or one of its subthreads: may use the installation's own reading of the owner's chats. */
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
    if (until === null) return { exitCode: 2, stderr: "Нужен --until: момент в будущем, не дальше 14 дней (2026-12-20T18:00, 2d, 36h)." };

    // Rights: the reading goes with the creator's rights; the subscription goes only to a thread the creator answers for.
    const source = deps.source();
    let ownerAuthority: boolean;
    if (source === "command") {
      if (!await ownerSide(threadId))
        return { exitCode: 1, stderr: "Подписку на переписку владельца ставит его помощник: попроси его через `bb thread tell` (строка «Как связаться с владельцем»)." };
      ownerAuthority = true;
    } else {
      const caller = await deps.callerOf(threadId).catch(() => null);
      if (!caller) return { exitCode: 1, stderr: "Этот разговор не связан с Telegram: подписку ставит разговор, которому разрешено читать этот чат." };
      ownerAuthority = caller.isOwner;
    }
    if (target !== threadId && !ownerAuthority && !(await deps.ancestors(target).catch(() => [])).includes(threadId))
      return { exitCode: 1, stderr: "Подписать можно себя или свой подтред." };
    if (!await deps.alive(target)) return { exitCode: 1, stderr: `Тред ${target} не найден или в архиве.` };

    const probe: Watch = {
      id: newId(), source, mode, chat, ...(topic ? { topic } : {}), title: flag(argv, "--title") ?? `чат ${chat}`,
      after: after ?? 0, seen: after ?? 0, thread: target, creator: threadId, until,
      ...(flag(argv, "--case") ? { caseId: flag(argv, "--case") } : {}),
      createdAt: now(), pending: [], answered: 0, files: 0, pendingFiles: 0, notices: 0, failures: 0,
    };
    // The first read checks the right to read this chat now and fixes the window when --after is not given.
    const first = await deps.readers[source].read(probe, 1);
    if (!first.ok) return { exitCode: 1, stderr: `Читать этот чат нельзя: ${first.message} (${first.code}).` };
    const newest = first.messages.reduce((m, x) => Math.max(m, x.id), 0);
    const w: Watch = {
      ...probe,
      title: flag(argv, "--title") ?? first.title ?? probe.title,
      ...(after === undefined ? { after: newest, seen: newest } : {}),
    };
    await locked(async () => save([...(await load()), w]));
    return { exitCode: 0, stdout: `${w.id}\nПодписка на ответ в «${w.title}» после сообщения №${w.after}: тред ${w.thread} получит одно сообщение на каждую пачку ответов, до ${new Date(w.until).toISOString().slice(0, 16).replace("T", " ")} UTC.` };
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
    const res = await deps.readers[w.source].read(w, 200);
    if (!res.ok) return { exitCode: 1, stderr: `Прочитать не удалось: ${res.message} (${res.code}).` };
    const files = new Map<number, string>();
    const problems: string[] = [];
    for (const m of res.messages.filter(x => x.id > w.after && x.file && !x.own).slice(-10)) {
      const got = await deps.readers[w.source].download(w, m.id);
      if (got.ok) files.set(m.id, got.path);
      else problems.push(`файл №${m.id} не скачан: ${got.message}`);
    }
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

  /** One pass over the live subscriptions; the caller repeats it every POLL_MS. */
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
      const res: ReadResult = await deps.readers[w.source].read(w, READ_LIMIT)
        .catch(e => ({ ok: false as const, code: "read_failed", message: (e as Error).message, fatal: false }));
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

  return { run, tick };
}
