/**
 * `bb personal-assistant recall "<question>"` — reread a topic across every place the agent works in (mycelium, step 1).
 *
 * The conversation asks; a separate reading turn — a subthread of that conversation, started by the platform and never
 * by the conversation itself — reads and returns a short result. The bridge alone gives the reading turn its right
 * (`readerStart`) and takes it away by itself when the turn ends; nothing here opens anything. A subthread of a guest
 * conversation without the bridge's record is an ordinary guest thread, so every failure on the way closes.
 *
 * In a conversation that is not the owner's, no «ok» from the bridge — no reading: the subthread is stopped and
 * archived at once. The owner's conversation already sees every place; its subthread reads with or without the record.
 *
 * A reading is one job from its start to the archive of its subthread. The command waits for the job as long as an
 * agent's shell lets a command live; past that it answers «ещё читаю» and the same job brings the result to the
 * conversation by itself. Every reading is written to the plugin's storage first, so a restart of the plugin goes on
 * with it or says honestly that it did not work out.
 */

type Result = { exitCode: number; stdout?: string; stderr?: string };

export type ReaderStart = { ok: true; until?: string } | { ok: false; reason: string };
export type ReaderVerdict = { ok: true } | { ok: false; reason: string; count?: number };
/** The bridge has no such method, did not answer in time or failed. */
export const UNAVAILABLE = Symbol("unavailable");
type Unavailable = typeof UNAVAILABLE;

export interface RecallCaller {
  /** The conversation's own thread (a subthread names its conversation here). */
  rootThreadId: string;
  chatKind: "owner" | "person" | "group";
}

export interface ConversationThread {
  projectId: string;
  environmentId?: string | null;
  providerId?: string;
  model?: string;
}

export interface TurnEnd { seq?: string; status?: string }

/** A reading that goes on: what a restarted plugin needs to finish it. */
export interface Pending {
  reader: string;
  conversation: string;
  projectId?: string;
  question: string;
  /** The moment the reading is given up. */
  until: number;
  /** The owner's conversation: it may hear its places' words and reads without the bridge's record. */
  own: boolean;
  /** The bridge recorded the subthread as reading: its result passes the bridge's look. */
  recorded: boolean;
}

interface Kv {
  get<T>(key: string): Promise<T | undefined>;
  set(key: string, value: unknown): Promise<void>;
}

export interface RecallDeps {
  /** The reading rules (`.bb/skills/recall-topic/reader.md`): one text for the reading turn and for the skill. */
  rules: string;
  kv: Kv;
  /** The installation's owner conversation. */
  isOwner(projectId: string | undefined, threadId: string): boolean;
  /** The bridge's word on whose conversation a thread is; null — not a chat's thread; throws — the bridge gave no answer. */
  callerOf(threadId: string): Promise<RecallCaller | null>;
  thread(threadId: string): Promise<ConversationThread | null>;
  /** Starts the reading subthread; returns its id. */
  spawn(args: { projectId: string; parentThreadId: string; environmentId?: string | null; providerId?: string; model?: string; title: string; prompt: string }): Promise<string>;
  /** The bridge itself counts who asked in the conversation's running turn and checks their access. */
  readerStart(input: { thread: string; conversation: string }): Promise<ReaderStart | Unavailable>;
  readerVerdict(input: { thread: string; text: string }): Promise<ReaderVerdict | Unavailable>;
  /** The end of the thread's next turn after `afterSeq`; null — not within `ms`. */
  turnEnd(threadId: string, afterSeq: string | undefined, ms: number): Promise<TurnEnd | null>;
  output(threadId: string): Promise<string | null>;
  /** A message into a thread: a new turn of the reading subthread, or the late result for the conversation. */
  send(threadId: string, text: string): Promise<void>;
  stop(threadId: string): Promise<void>;
  archive(threadId: string): Promise<void>;
  /** The thread is there and not archived. */
  alive(threadId: string): Promise<boolean>;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  /** Runs what goes on after the command has answered (tests await it). */
  later?: (work: () => Promise<void>) => void;
}

/** The pauses before the bridge is asked again where a finished reading goes: about ten minutes in all. */
export const ASK_AGAIN_MS = [5_000, 15_000, 30_000, 60_000, 120_000, 180_000, 180_000];

export const RECALL_USAGE = 'bb personal-assistant recall "<вопрос целиком: кто спрашивает, о чём, что нужно>" [--wait СЕКУНД]';

/** How long the command waits, the retelling included: an agent's shell ends a command after two minutes. */
export const WAIT_DEFAULT_S = 100;
const WAIT_MIN_S = 10, WAIT_MAX_S = 110;
/** How long a reading lives at most, from its start: past it the subthread is stopped. */
export const READING_MS = 10 * 60_000;
/** One more turn of the reading subthread, when the bridge found another place's words in the result. */
export const RETELL_MS = 60_000;
/** Readings at once in one installation: employees share their servers. */
export const READINGS_AT_ONCE = 2;
const QUESTION_MAX = 2000;
const KEY = "recall:pending";

/** The bridge's refusals in words for the conversation: what to tell the person and what to do instead. */
const REFUSALS: Record<string, string> = {
  chat_only: "У этого чата настройка «только этот чат»: по другим местам не читаю. Ответь по переписке этого чата.",
  outsiders_in_chat: "В этом чате есть внешние: по другим местам здесь не читаю. Ответь по переписке этого чата.",
  asker_without_access: "У спросившего нет доступа к агенту: по другим местам для него не читаю. Ответь как человеку без доступа.",
  asker_unknown: "Мост не видит, кто спросил в этом ходе: по другим местам не читаю. Ответь по переписке этого чата.",
  unknown_conversation: "Мост не знает этот разговор: по другим местам не читаю.",
  not_enabled: "Чтение по другим местам для людей и групп на этой установке не включено. Ответь по переписке этого чата.",
  not_a_subthread: "Мост не признал читающий ход подтредом этого разговора: чтение не начато.",
};
const BRIDGE_OFF = "Мост старый или недоступен: перечитать всю переписку сейчас нельзя, чтение не начато. " +
  "Скажи об этом человеку прямо и не отвечай по одному отрывку как по всей переписке.";
export const STILL_READING = "Ещё читаю: итог придёт в этот разговор отдельным сообщением. Скажи человеку одной строкой, что дочитываешь, и закончи ход.";
export const ALREADY_READING = "В этом разговоре уже идёт чтение по прошлому вопросу: второе не начинаю. Дождись его итога, он придёт сюда.";
export const BUSY = `Сейчас идут ${READINGS_AT_ONCE} чтения в других разговорах: новое не начинаю. Скажи человеку, что ответишь чуть позже, и повтори через пару минут.`;
const NO_RESULT = "Скажи человеку, что перечитать переписку сейчас не вышло.";
const VERBATIM = "В итоге остались дословные куски переписки из других мест, он не отдан. " +
  "Скажи человеку, что ответить сейчас не можешь, и назови, у кого спросить.";
/** The bridge could not look at a result that was read under its record: the text stays with the reading turn. */
const UNCHECKED = "Мост не проверил итог чтения, он не отдан. Скажи человеку, что перечитать переписку сейчас не вышло.";
/** The bridge's reading right ends with the first turn: the second one only rewrites what the first has found. */
const RETELL = "В итоге есть дословные куски переписки из других мест. Перескажи итог своими словами, без цитат, в той же форме из трёх строк. " +
  "Заново ничего не ищи: чтение закончено, перепиши то, что уже нашёл.";
/** A turn started by the platform is not an answer to a Telegram message: the agent sends its answer by the command. */
const LATE_ANSWER = "Человек ждёт этот ответ. Ответь ему в этом чате по навыку recall-topic: отправь ответ командой " +
  "`bb telegram-projects send --text \"…\"`, итог хода — NO_REPLY.";

const PLACE: Record<RecallCaller["chatKind"], string> = {
  owner: "свой разговор владельца",
  group: "рабочая группа «Только свои»: ответ увидят все её участники",
  person: "личная переписка с человеком, у которого есть доступ",
};

/** The reading turn's whole task: the question, who hears the answer, the rules. */
export function readerPrompt(rules: string, question: string, place: RecallCaller["chatKind"], today: string): string {
  return [
    "Ты — читающий ход: отдельный ход того же сотрудника, запущенный, чтобы перечитать тему и вернуть короткий итог. " +
      "Людям ты не пишешь; твой итог прочтёт разговор, который спросил, и сам ответит человеку.",
    `Сегодня: ${today}.`,
    `Где спросили: ${PLACE[place]}.`,
    `Вопрос: ${question}`,
    rules.trim(),
  ].join("\n\n");
}

function parse(argv: string[]): { question: string; waitMs: number } | string {
  const words: string[] = [];
  let wait = WAIT_DEFAULT_S;
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--wait") {
      const n = argv[++i];
      if (!n || !/^\d+$/.test(n) || Number(n) < WAIT_MIN_S || Number(n) > WAIT_MAX_S)
        return `--wait: от ${WAIT_MIN_S} до ${WAIT_MAX_S} секунд.`;
      wait = Number(n);
    } else if (argv[i].startsWith("--")) return `Неизвестный ключ ${argv[i]}.`;
    else words.push(argv[i]);
  }
  const question = words.join(" ").trim();
  if (!question) return "Нужен вопрос.";
  if (question.length > QUESTION_MAX) return `Вопрос длиннее ${QUESTION_MAX} знаков: оставь, кто спрашивает, о чём и что нужно.`;
  return { question, waitMs: wait * 1000 };
}

const realSleep = (ms: number) => new Promise<void>(resolve => { setTimeout(resolve, ms).unref?.(); });

export function recalls(deps: RecallDeps) {
  const now = () => (deps.now ?? Date.now)();
  const sleep = deps.sleep ?? realSleep;
  const later = deps.later ?? (work => { void work().catch(() => undefined); });
  let lock: Promise<unknown> = Promise.resolve();
  const locked = <T>(fn: () => Promise<T>): Promise<T> => {
    const run = lock.then(fn, fn);
    lock = run.catch(() => undefined);
    return run;
  };
  const load = async () => (await deps.kv.get<Pending[]>(KEY)) ?? [];
  const forget = (reader: string) => locked(async () => deps.kv.set(KEY, (await load()).filter(p => p.reader !== reader)));
  const drop = async (reader: string) => { await deps.stop(reader).catch(() => undefined); await deps.archive(reader).catch(() => undefined); };

  /** The reading turn's result through the bridge's look; a refused text is never the result. */
  async function read(p: Pending): Promise<Result> {
    const left = () => Math.max(0, p.until - now());
    let end = await deps.turnEnd(p.reader, undefined, left());
    if (!end) return { exitCode: 1, stderr: `Читающий ход не уложился в отведённое время и остановлен: итога нет. ${NO_RESULT}` };
    for (let attempt = 0; ; attempt++) {
      if (end.status && end.status !== "completed") return { exitCode: 1, stderr: `Читающий ход оборвался: итога нет. ${NO_RESULT}` };
      const text = (await deps.output(p.reader).catch(() => null))?.trim() ?? "";
      if (!text) return { exitCode: 1, stderr: attempt ? VERBATIM : `Читающий ход не дал итога. ${NO_RESULT}` };
      // Without the bridge's record only the owner's subthread has read anything: nobody else's text is a result.
      if (!p.recorded) return p.own ? { exitCode: 0, stdout: text } : { exitCode: 1, stderr: BRIDGE_OFF };
      const verdict = await deps.readerVerdict({ thread: p.reader, text }).catch(() => UNAVAILABLE);
      if (verdict !== UNAVAILABLE && verdict.ok) return { exitCode: 0, stdout: text };
      // The owner's own conversation may hear its places' words; elsewhere an unchecked result is not given.
      // So is a refusal that is not about the words: the bridge has lost the record or cannot open its archive.
      if (verdict === UNAVAILABLE || verdict.reason !== "verbatim")
        return p.own ? { exitCode: 0, stdout: text } : { exitCode: 1, stderr: UNCHECKED };
      if (attempt > 0) return { exitCode: 1, stderr: VERBATIM };
      await deps.send(p.reader, RETELL);
      end = await deps.turnEnd(p.reader, end.seq, Math.min(RETELL_MS, left()));
      if (!end) return { exitCode: 1, stderr: VERBATIM };
    }
  }

  /** The whole job: the result, then the subthread to the archive (after the bridge's last look). The reading stays in
   * the list until its result has reached the command or the conversation: a restart in between does not lose it. */
  async function finish(p: Pending): Promise<Result> {
    const out = await read(p).catch((): Result => ({ exitCode: 1, stderr: `Читающий ход оборвался: итога нет. ${NO_RESULT}` }));
    await drop(p.reader);
    return out;
  }

  /** The result that the command did not wait for: to the same living conversation, with how to answer the person. */
  async function deliver(p: Pending, out: Result): Promise<void> {
    // The conversation may have been archived or replaced by another thread meanwhile: then the result has nowhere to go.
    // No answer about that is not «no»: it is asked again for a while, and without a clear «yes» nothing is sent.
    let still = false;
    for (let i = 0; ; i++) {
      try {
        still = await deps.alive(p.conversation) && (p.own ? deps.isOwner(p.projectId, p.conversation)
          : (await deps.callerOf(p.conversation))?.rootThreadId === p.conversation);
        break;
      } catch { if (i >= ASK_AGAIN_MS.length) return; await sleep(ASK_AGAIN_MS[i]); }
    }
    if (!still) return;
    await deps.send(p.conversation, out.exitCode === 0
      ? `Итог чтения по вопросу «${p.question}»:\n\n${out.stdout}\n\n${LATE_ANSWER}`
      : `Чтение по вопросу «${p.question}» не удалось. ${out.stderr}\n\n${LATE_ANSWER}`);
  }

  async function run(argv: string[], ctx: { threadId?: string; projectId?: string }): Promise<Result> {
    const began = now();
    const args = parse(argv);
    if (typeof args === "string") return { exitCode: 2, stderr: `${args}\nUsage: ${RECALL_USAGE}` };
    const conversation = ctx.threadId;
    if (!conversation) return { exitCode: 1, stderr: "Команду запускает разговор: вне треда читать некому." };

    const own = deps.isOwner(ctx.projectId, conversation);
    const caller = await deps.callerOf(conversation).catch(() => null);
    if (!own) {
      // Whose conversation this is, only the bridge says; without its word nothing starts.
      if (!caller) return { exitCode: 1, stderr: BRIDGE_OFF };
      if (caller.rootThreadId !== conversation)
        return { exitCode: 1, stderr: "Перечитать тему просит сам разговор, а не его подтред: верни вопрос в разговор." };
      if (caller.chatKind === "owner") return { exitCode: 1, stderr: REFUSALS.unknown_conversation };
    }
    const place: RecallCaller["chatKind"] = own ? "owner" : caller!.chatKind;
    const thread = await deps.thread(conversation).catch(() => null);
    if (!thread?.projectId) return { exitCode: 1, stderr: "Разговор не найден: чтение не начато." };

    // One reading per conversation and a few per installation; the place is taken together with the start.
    const taken = await locked(async (): Promise<Pending | Result> => {
      const list = await load();
      const going = list.filter(p => p.until > now());
      if (going.some(p => p.conversation === conversation)) return { exitCode: 1, stderr: ALREADY_READING };
      if (going.length >= READINGS_AT_ONCE) return { exitCode: 1, stderr: BUSY };
      let reader: string;
      try {
        reader = await deps.spawn({
          projectId: thread.projectId, parentThreadId: conversation, environmentId: thread.environmentId,
          providerId: thread.providerId, model: thread.model, title: "Перечитываю тему",
          prompt: readerPrompt(deps.rules, args.question, place, new Date(now()).toISOString().slice(0, 10)),
        });
      } catch (error) {
        const why = String((error as Error)?.message ?? error).split("\n")[0].slice(0, 160);
        return { exitCode: 1, stderr: `Читающий ход не запустился (${why}): чтение не начато. ${NO_RESULT}` };
      }
      const p: Pending = { reader, conversation, projectId: ctx.projectId, question: args.question, until: now() + READING_MS, own, recorded: false };
      await deps.kv.set(KEY, [...list, p]);
      return p;
    });
    if ("exitCode" in taken) return taken;
    const p = taken;

    // The right to read is the bridge's record. The owner's subthread reads without it too; anyone else's does not start.
    const started = await deps.readerStart({ thread: p.reader, conversation }).catch(() => UNAVAILABLE);
    p.recorded = started !== UNAVAILABLE && started.ok;
    if (!p.recorded && !own) {
      await drop(p.reader);
      await forget(p.reader).catch(() => undefined);
      if (started === UNAVAILABLE) return { exitCode: 1, stderr: BRIDGE_OFF };
      const reason = (started as { reason: string }).reason;
      return { exitCode: 1, stderr: REFUSALS[reason] ?? `Мост отказал читающему ходу (${reason}): чтение не начато.` };
    }
    if (p.recorded) await locked(async () => deps.kv.set(KEY, (await load()).map(x => x.reader === p.reader ? p : x))).catch(() => undefined);

    // The command waits as long as a shell lets it live; the job itself goes on to its end either way.
    const job = finish(p);
    // The time counts from the command's start: the subthread's start and the bridge's record are part of it.
    const first = await Promise.race([job, sleep(Math.max(0, args.waitMs - (now() - began))).then(() => null)]);
    if (first) { await forget(p.reader).catch(() => undefined); return first; }
    later(async () => { await deliver(p, await job); await forget(p.reader).catch(() => undefined); });
    return { exitCode: 0, stdout: STILL_READING };
  }

  /** After a restart of the plugin: every reading that was going on is finished or honestly given up. */
  async function resume(): Promise<number> {
    const list = await locked(load);
    for (const p of list) {
      later(async () => {
        if (p.until <= now()) {
          // Given up for good: it leaves the list whether or not the conversation could be told.
          await drop(p.reader);
          await deliver(p, { exitCode: 1, stderr: `Читающий ход прервался и не дочитал: итога нет. ${NO_RESULT}` })
            .finally(() => forget(p.reader).catch(() => undefined));
          return;
        }
        await deliver(p, await finish(p));
        await forget(p.reader).catch(() => undefined);
      });
    }
    return list.length;
  }

  return { run, resume };
}
