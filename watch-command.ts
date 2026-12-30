import {
  announced, describe, dueAt, endText, formatRead, GIVE_UP_MS, HOLD_SECONDS, isFloodWait, newId, NOT_BOUND, noticeText, parseUntil, passes,
  modeWords, parseMode, POLL_MS, reactionKey, readUpTo, RETRY_CAP_MS, standingText, step, TROUBLE_TELL_MS, troubleText, UNBOUND_MS, when, type ReadResult, type Watch, type WatchMessage, type WatchReaction, type WatchReader,
} from "./watch.ts";

export const WATCH_USAGE = [
  "bb personal-assistant watch add --chat <id> [--topic <id>] [--mode personal|shared] [--after <message id>] [--thread <thread>] --until <24h | 90m | ГГГГ-ММ-ДДTчч:ммZ> [--case <id>] [--what <what is awaited>] [--every 30m | --at <time with a zone | 90m>] [--title TEXT]",
  "bb personal-assistant watch list [--all] | cancel <id> | read <id> | mode <id> --now | --every 30m | --at <time with a zone | 90m>",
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
  /** `service` — the last line, a part of the message by itself. */
  send(threadId: string, text: string, service?: string): Promise<void>;
  /** The time zone of the installation, if it is known now. */
  zone?(): Promise<string | undefined>;
  reader: WatchReader;
  /** The bridge's record: is message N of the person's private chat with the bot sent by the bot, and until when its answer is awaited. */
  sentByBot?(threadId: string, chat: number, message: number): Promise<{ sent: boolean; until?: number; late?: true; elsewhere?: true } | undefined>;
  /** The owner's coordinator conversation of this installation, if any. */
  ownerThread(): string | undefined;
  /** «Мой Telegram»: the conversation's Telegram caller (null — not bound to Telegram; throws — the bridge gave no answer). */
  callerOf(threadId: string): Promise<{ isOwner: boolean; chatKind?: "owner" | "person" | "group"; askedBy?: number[] } | null>;
  /** A line for the plugin's log: why reading stopped, and that it goes on. */
  log?(text: string): void;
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

/** A key without its value is not «no key»: the refusal names what is missing. */
const modeFlags = (argv: string[]) => ({ now: argv.includes("--now"), ...(argv.includes("--every") && { every: flag(argv, "--every") ?? "" }), ...(argv.includes("--at") && { at: flag(argv, "--at") ?? "" }) });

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

  /**
   * Telegram numbers private messages for each account by itself: a message the bot sent to a person has a number that is
   * nothing in the owner's own dialogue with them, and there it would make the whole old dialogue «new». Where the question
   * was asked is told by the bridge's record of the sending, not guessed by the number. The text says why no subscription
   * is made, or undefined — the message is the owner's dialogue's own.
   */
  async function notHere(w: Watch, after: number): Promise<string | undefined> {
    if (after === 0) {   // from the start of a dialogue: only of one that has no messages yet
      const first = await deps.reader.history(w, 1);
      return first.ok && first.messages.length ? "Переписка уже есть: назови `--after <№ отправленного вопроса>` или не указывай его — тогда с последнего сообщения сейчас." : undefined;
    }
    const byBot = await deps.sentByBot?.(w.creator, w.chat, after).catch(() => undefined);
    // The numbers of the two dialogues may coincide: then the last message now is the right place to start from.
    const own = " Если свой вопрос ты отправил от имени владельца и номер просто совпал — подпишись без `--after`.";
    if (byBot?.sent && (byBot.until || byBot.late))
      return `Подписка не нужна: вопрос №${after} отправил бот с \`--ask\`, ответ человека придёт сюда сам, отдельным ходом. ` +
        (byBot.until ? `Не ответит до ${when(byBot.until)} — узнаешь об этом один раз.` : "Срок ожидания уже прошёл.") + own;
    if (byBot?.sent && byBot.elsewhere)
      return `Подписка не поставлена: вопрос №${after} отправил бот с \`--ask\` из другого разговора, ответ придёт туда, а не сюда. ` +
        "Нужен ответ и здесь — задай свой вопрос с `--ask` или возьми ответ у того разговора." + own;
    if (byBot?.sent)
      return `Подписка не поставлена: сообщение №${after} отправил бот, без \`--ask\`, или вопрос уже закрыт. Ответ на него человек пишет боту, его примет разговор бота ` +
          "с этим человеком; личную переписку владельца для этого не читают. Вопрос, на который ждёшь ответа, отправляй `bb telegram-projects send --person … --ask --until 24h` — " +
          "ответ вернётся сам. Этот вопрос второй раз не отправляй и человека о переписках не спрашивай." + own;
    const at = await deps.reader.history(w, 1, after + 1);
    if (!at.ok) return at.fatal ? undefined   // the refusal to read this chat is told by the first look
      : `Сейчас не проверить, есть ли в этой переписке сообщение №${after}: ${at.message} (${at.code}).${passes(at.code) ? " Повтори команду через минуту." : ""}`;
    if (at.messages.some(m => m.id === after)) return;
    // Deleted since: the number still bounds the answer. Only when the bridge
    // said that the number is not the bot's.
    const last = byBot || !deps.sentByBot ? await deps.reader.history(w, 1) : undefined;
    if (last?.ok && (at.messages.length ? last.messages.some(m => m.id > after) : false)) return;
    return `Сообщения №${after} в личной переписке владельца с этим человеком нет, подписка не поставлена. Возьми номер, который вернула отправка вопроса, и другой не подбирай. ` +
      "Вопрос отправлял бот — ответ в эту переписку не придёт: такой вопрос отправляют с `--ask`, и ответ возвращается сам. Человека о переписках не спрашивай.";
  }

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
    let caller: Awaited<ReturnType<WatchDeps["callerOf"]>>;
    try { caller = await deps.callerOf(threadId); }
    catch { return { exitCode: 1, stderr: "Мост Telegram сейчас не отвечает, поэтому подписка не поставлена. Повтори ту же команду через минуту." }; }
    if (!caller) return { exitCode: 1, stderr: "Этот разговор не связан с Telegram: подписку ставит разговор, которому разрешено читать этот чат (тред проекта просит помощника)." };
    if (target !== threadId && !caller.isOwner && !(await deps.ancestors(target).catch(() => [])).includes(threadId))
      return { exitCode: 1, stderr: "Подписать можно себя или свой подтред." };
    if (!await deps.alive(target)) return { exitCode: 1, stderr: `Тред ${target} не найден или в архиве.` };

    const wakes = parseMode(modeFlags(argv), now(), until);
    if (typeof wakes === "string") return { exitCode: 2, stderr: wakes };
    const probe: Watch = {
      id: newId(), source: "telegram", mode, chat, ...(topic ? { topic } : {}), title: flag(argv, "--title") ?? `чат ${chat}`,
      after: after ?? 0, seen: after ?? 0, thread: target, creator: threadId, until,
      ...(caller.askedBy?.length ? { by: caller.askedBy } : {}),
      ...(flag(argv, "--case") ? { caseId: flag(argv, "--case") } : {}),
      ...(flag(argv, "--what") ? { what: flag(argv, "--what") } : {}), ...wakes,
      createdAt: now(), pending: [], answered: 0, files: 0, pendingFiles: 0, notices: 0, failures: 0,
    };
    if (chat > 0 && mode === "personal" && after !== undefined) {
      const refusal = await notHere(probe, after);
      if (refusal) return { exitCode: 1, stderr: refusal };
    }
    // The first look checks the right to read this chat now and fixes the window when --after is not given.
    const first = await deps.reader.poll(probe);
    if (!first.ok && passes(first.code)) return { exitCode: 1, stderr: `Подписка не поставлена, прочитать чат сейчас не удалось: ${first.message} (${first.code}). Повтори ту же команду через минуту.` };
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
      // Those standing now came before the subscription: replaced later, they are still not news.
      ...(first.reactions ? { reacted: Object.fromEntries(first.reactions.map(r => [reactionKey(r), r.sign])) } : {}),
    };
    await locked(async () => save([...(await load()), w]));
    wake();
    return { exitCode: 0, stdout: `${w.id}\nПодписка на ответ в «${w.title}»${chat > 0 && mode === "personal" ? " (личная переписка владельца, не чат бота)" : ""} после сообщения №${w.after}: тред ${w.thread} получит одно уведомление на серию ответов — через минуту тишины после последнего сообщения, не позже 2 минут от первого (следующее — после \`watch read\`), до ${new Date(w.until).toISOString().slice(0, 16).replace("T", " ")} UTC.${standingText(first.reactions)}` };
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

  /** How often a living subscription wakes: whoever may cancel it may change that. What has already come is not lost. */
  async function mode(argv: string[], threadId: string): Promise<Result> {
    const [id, ...rest] = argv, w = (await load()).find(x => x.id === id);
    if (!w || !await mayTouch(w, threadId)) return { exitCode: 1, stderr: `Подписки ${id ?? ""} нет среди твоих.` };
    const flags = modeFlags(rest), wakes = parseMode(flags, now(), w.until);
    if (rest.length !== (flags.now ? 1 : 2) || typeof wakes === "string" || !flags.now && !wakes.every && !wakes.at)
      return { exitCode: 2, stderr: typeof wakes === "string" ? wakes : "Нужно ровно одно: --now, --every 30m или --at <время с часовым поясом>." };
    await locked(async () => save((await load()).map(x => x.id === w.id ? { ...x, every: wakes.every, at: wakes.at } : x)));
    wake();
    return { exitCode: 0, stdout: `Подписка ${w.id} на «${w.title}» теперь будит: ${modeWords(wakes)}.` };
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
    await locked(async () => save((await load()).map(x => x.id === w.id ? readUpTo(x, upTo, res.reactions) : x)));
    return { exitCode: 0, stdout: [formatRead(w, res.messages, files, res.reactions), ...problems].join("\n") };
  }

  async function run(argv: string[], ctx: { threadId?: string }): Promise<Result> {
    if (!ctx.threadId) return { exitCode: 2, stderr: "Команда работает из треда BB." };
    const [sub, ...rest] = argv;
    if (sub === "add") return add(rest, ctx.threadId);
    if (sub === "list") return list(rest, ctx.threadId);
    if (sub === "cancel") return cancel(rest[0], ctx.threadId);
    if (sub === "read") return read(rest[0], ctx.threadId);
    if (sub === "mode") return mode(rest, ctx.threadId);
    return { exitCode: 2, stderr: WATCH_USAGE };
  }

  /**
   * The last or a warning message of a subscription: to its thread, and to the conversation that made it. Undefined —
   * everyone who can be told was told; otherwise who was, and the next pass repeats the rest.
   */
  async function tell(w: Watch, of: "trouble" | "end", text: string): Promise<Watch["told"]> {
    const told = w.told?.of === of ? [...w.told.threads] : [];
    let all = true;
    for (const threadId of new Set([w.thread, w.creator])) {
      if (told.includes(threadId)) continue;
      try {
        if (threadId === w.creator && threadId !== w.thread && !await deps.alive(threadId)) continue;
        await deps.send(threadId, threadId === w.thread ? text : `${text}\nПодписан тред ${w.thread}, ему сообщаю отдельно. Название переписки и причину в чат не пересказывай.`);
        told.push(threadId);
      } catch { all = false; }
    }
    return all ? undefined : { of, threads: told, text };
  }

  /** The end of a subscription: nothing is read any more, and it is dropped once that was told. */
  const ended = async (w: Watch, text: string): Promise<Watch | null> => {
    const told = await tell(w, "end", text);
    return told ? { ...w, told, lastError: w.lastError ?? "отправка не прошла" } : null;
  };

  /** A look failed. Only a clear refusal ends the subscription, and «not bound» only when the bridge keeps saying it. */
  async function failed(w: Watch, res: Extract<ReadResult, { ok: false }>, t: number): Promise<Watch | null> {
    const kind = res.code === NOT_BOUND ? "unbound" as const : "outage" as const;
    if (res.fatal && kind === "outage") {
      deps.log?.(`watch ${w.id}: ended, ${res.code}: ${res.message}`);
      return ended(w, endText(w, "failed", res.message));
    }
    const same = w.trouble?.kind === kind;
    if (!same) deps.log?.(`watch ${w.id}: ${res.code}: ${res.message}`);
    const failures = same ? w.failures + 1 : 1;
    const pause = kind === "unbound" ? RETRY_CAP_MS : Math.min(RETRY_CAP_MS, POLL_MS * 2 ** Math.min(failures - 1, 10));
    const since = same ? w.trouble!.since : t;
    const next: Watch = { ...w, failures, lastError: res.message, trouble: { kind, since, next: t + pause, ...(same && w.trouble!.told && { told: true as const }) } };
    if (kind === "unbound") {
      if (failures < 3 || t - since < UNBOUND_MS) return next;
      deps.log?.(`watch ${w.id}: ended, ${res.code} for ${Math.round((t - since) / 1000)} s`);
      return ended(next, endText(next, "failed", res.message));
    }
    if (next.trouble!.told || t - since < TROUBLE_TELL_MS) return next;
    const told = await tell(next, "trouble", troubleText(next, t));
    return told ? { ...next, told } : { ...next, told, trouble: { ...next.trouble!, told: true } };
  }

  /** One pass over the live subscriptions; the caller repeats it after `wait`. */
  async function tick(): Promise<void> {
    const snapshot = await load();
    if (!snapshot.length) return;
    const done = new Map<string, Watch | null>();
    for (const w of snapshot) {
      const t = now();
      if (!await deps.alive(w.thread).catch(() => true)) { done.set(w.id, null); continue; }
      if (t >= w.until + GIVE_UP_MS) {
        deps.log?.(`watch ${w.id}: dropped, its last message could not be sent for ${Math.round((t - w.until) / 60_000)} min after the term`);
        done.set(w.id, null);
        continue;
      }
      if (w.told?.of === "end") { done.set(w.id, await ended(w, w.told.text)); continue; }
      if (t >= w.until) {
        const sent = await deps.send(w.thread, endText(w, "expired")).then(() => true, () => false);
        if (sent) done.set(w.id, null);
        continue;
      }
      if (w.trouble && t < w.trouble.next) { done.set(w.id, await waiting(w, t)); continue; }
      const res: ReadResult = await deps.reader.poll(w)
        .catch(e => ({ ok: false as const, code: "read_failed", message: (e as Error).message, fatal: false }));
      if (!res.ok && isFloodWait(res.code)) {
        // Telegram asked the account to wait: the service sends nothing until then; the subscription just waits.
        done.set(w.id, await waiting({ ...w, failures: 0, trouble: undefined, lastError: res.message }, t));
        continue;
      }
      if (!res.ok) {
        const next = await failed(w, res, t);
        done.set(w.id, next && await waiting(next, t));
        continue;
      }
      if (w.trouble) deps.log?.(`watch ${w.id}: reads again after ${Math.round((t - w.trouble.since) / 1000)} s`);
      done.set(w.id, await announce({ ...w, told: undefined }, res.messages, t, res.reactions));
    }
    // Merge: a subscription cancelled or added while reading stays as the command left it.
    await locked(async () => {
      const current = await load();
      await save(current.flatMap(w => {
        const was = snapshot.find(x => x.id === w.id), next = done.get(w.id);
        if (next === undefined) return [w];
        // Read meanwhile: with the old «not read yet» kept nothing would wake the thread again. The next pass looks anew.
        if (next && was?.unread && !w.unread) return [w];
        return !next ? [] : was && (was.every !== w.every || was.at !== w.at) ? [{ ...next, every: w.every, at: w.at }] : [next];
      }));
    });
  }

  /** The last zone known stays: a bridge that is starting again does not change the clock of the notices. */
  let zoneKnown: string | undefined;
  const zoneNow = async () => zoneKnown = await deps.zone?.().catch(() => undefined) ?? zoneKnown;

  /** What was read, applied; a closed series goes to the thread as one notice. */
  async function announce(w: Watch, messages: WatchMessage[], t: number, reactions?: WatchReaction[]): Promise<Watch> {
    const { watch, notice } = step(w, messages, t, reactions);
    if (!notice) return watch;
    const zone = await zoneNow(), { text, service } = noticeText(watch, notice, t, zone);
    const sent = await deps.send(w.thread, text, service).then(() => true, () => false);
    return sent ? announced(watch, t, zone) : watch;
  }

  /** Nothing can be read now: what was read before is still announced in time (not when the conversation is said to be unbound). */
  const waiting = async (w: Watch, t: number): Promise<Watch> => w.trouble?.kind === "unbound" ? w
    : { ...await announce(w, [], t), trouble: w.trouble, failures: w.failures, lastError: w.lastError };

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
    // Already past: the pass before this wait could not announce it, so it is tried again after a pause, not at once.
    const soonest = due.length ? Math.min(...due) - now() : undefined;
    const dueIn = soonest === undefined ? undefined : soonest > 0 ? soonest : POLL_MS;
    // One that could not be read a moment ago is not looked at until its next attempt.
    const news = live.filter(w => w.told?.of !== "end" && !(w.trouble && w.trouble.next > now())).map(w => {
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
