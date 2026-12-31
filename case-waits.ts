import type { Card, SetArgs } from "./cases";

/**
 * A wait whose date has passed (С151): the agent reminds the person, raises it with who gave the case, records the
 * answer or closes the case. «Nothing new» on such a case is refused. Reminders are counted on the card, not in its
 * journal: the journal keeps ten lines and daily notes push them out.
 */
export const REMINDERS = 3;
const DAY = 86_400_000, RAISED_FOR = 7 * DAY;

/** An ISO date; without an hour it lasts through that day, without a zone it is Moscow's. Anything else is not a date here. */
export function backTime(back: string): number {
  const s = back.trim().replace(/^(\d{4}-\d{2}-\d{2}) (?=\d)/, "$1T");
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return new Date(`${s}T00:00:00+03:00`).getTime() + DAY;
  return /^\d{4}-\d{2}-\d{2}T/.test(s) ? new Date(/(Z|[+-]\d{2}:?\d{2})$/i.test(s) ? s : `${s}+03:00`).getTime() : NaN;
}

/** The question the giver has not answered yet. Without a wait there is none: a result or a closing settles it. */
export const raised = (c: Card) => c.waiting && c.raised && !c.raised.done ? c.raised : null;
/** The number of a message, or a link to a comment of the tracker. */
const message = (s: string) => /^#?\d+$|^https?:\/\/\S+$/.test(s.trim());
const number = (s: string | undefined) => (s ?? "").trim().replace(/^#/, "");
/** «Вера» and «Вера Т.» are one person, «Вера М.» and «Вера Т.» are two. */
export function samePerson(a: string | undefined, b: string | undefined): boolean {
  const words = (s: string | undefined) => (s ?? "").toLowerCase().replace(/ё/g, "е").split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const [x, y] = [words(a), words(b)].sort((p, q) => p.length - q.length);
  return x.length > 0 && x.every(w => y.includes(w));
}

/** A wait put on the card without the number of the question: an answer after the date would stay unnoticed, so the command says it at once. */
export const askMissing = (c: Card, a: { waitingWho?: string; waitingBack?: string }): string | undefined =>
  c.waiting?.back && !c.waiting.ask && c.state !== "closed" && (a.waitingWho !== undefined || a.waitingBack !== undefined)
    ? `Ждёшь ответа на вопрос, который задал в группе? Добавь его номер (ask из ответа send --ask): case set ${c.id} --waiting-ask <номер>, а если спросил в другой теме или группе — <номер>@<чат>:<тема>. Без номера платформа не заметит ответ, который придёт после срока.`
    : undefined;

/**
 * The question of the case has «nothing to tell» (the person asked not to say even that they answered). The words of the
 * step and of the wait are then the platform's: whoever reads the card later finds no «we wait for the date from …» in it.
 * The mark is on the wait, so a new date the giver has asked for keeps it; it goes with the wait, or with its person.
 */
export const nothingYet = (c: Card) => Boolean(c.waiting?.nothing);
/** What people may be told about such a case, right where the agent reads or writes it: its own words would name what is awaited. */
export const sayOnly = (c: Card): string | undefined => nothingYet(c) && c.state !== "closed"
  ? "Пока нового ответа, который можно передать, нет: людям о деле, и на «чего ждём?» и «какой статус?», — только: «По этому вопросу сообщить пока нечего» и, если назначена, время новой проверки. Чего и от кого ждали, не называй." : undefined;
const NOTHING = { next: "Сообщить пока нечего. Новая проверка — только если попросит поручивший", what: "новая проверка, если попросят" };
const AGAIN = { next: (back: string) => `Проверить ещё раз ${back}`, what: "новая проверка" };
const againWay = (id: string) => `case set ${id} --later <номер его сообщения> --waiting-back <срок> --note "<что попросил>"`;

/** While the mark stands, the step and the wait take no words of the agent: they would bring back what may be untrue. */
function ownWords(c: Card, a: SetArgs): void {
  const another = a.waitingWho && c.waiting?.who && !samePerson(a.waitingWho, c.waiting.who);
  if (!nothingYet(c) || a.noWaiting || a.state === "done_unverified" || another) return;
  const words = [["--next", a.next], ["--waiting-what", a.waitingWhat], ["--waiting-who", a.waitingWho]].filter(([, v]) => v !== undefined).map(([k]) => k);
  if (words.length) throw new Error(`${c.id}: сообщить пока нечего, и слова шага и ожидания пишет сама платформа — убери ${words.join(", ")}. Поручивший попросил проверить ещё раз — ${againWay(c.id)}; больше не ждём — case set ${c.id} --no-waiting --note "<почему>"`);
}

/** Reminders of the wait the card has now: those of an ended one do not count. */
const reminders = (c: Card) => c.waiting ? c.reminded?.count ?? 0 : 0;
/** Why the case is on the list: the date, or a week without the giver's decision. */
const passed = (c: Card) => raised(c) ? `вопрос поднят поручившему ${raised(c)!.at.slice(0, 10)}, неделю без решения` : `срок ожидания ${c.waiting?.back} прошёл`;

/** The date has passed and nobody has been told: a case raised less than a week ago waits for the giver's decision. */
export function waitOver(c: Card, now: Date): boolean {
  if (c.state === "closed" || c.state === "done_unverified") return false;
  const asked = raised(c);
  if (asked) return now.getTime() - new Date(asked.at).getTime() >= RAISED_FOR;
  return Boolean(c.waiting?.back) && backTime(c.waiting!.back!) < now.getTime();
}

/**
 * A case nobody recorded the writers of gets them when this one record writes the step and all of the wait anew, with a new
 * date ahead: nothing old is left in what its check goes by. Here for both: whether the record is taken and what it does.
 */
export function writtenAnew(c: Card, a: SetArgs, now: Date): boolean {
  return !c.hands?.length && !!a.writers?.length && !a.noWaiting && [a.next, a.waitingWho, a.waitingWhat, a.waitingBack].every(v => v?.trim())
    && backTime(a.waitingBack!) > now.getTime() && (!c.byId || Number.isSafeInteger(Number(c.byId)) && Number(c.byId) > 0);
}

/** What to do with such a case now: the record that will be taken. */
export function anewWay(c: Card, now: Date): string {
  const whole = `--next "…" --waiting-who "…" --waiting-what "…" --waiting-back <новый срок>`, asked = raised(c), later = nothingYet(c) ? againWay(c.id) : `case set ${c.id} --later <номер сообщения> ${whole} --note "<кто и что сказал>"`;
  if (nothingYet(c)) return `сообщить пока нечего; поручивший попросил проверить ещё раз — ${later}`;
  if (asked) return `вопрос поднят поручившему (сообщение ${asked.message}), жди решения; ответил — одной командой ${later}`;
  if (reminders(c) >= REMINDERS) return `напоминали ${reminders(c)} раза, больше не напоминай: подними вопрос поручившему там, где поручили (case set ${c.id} --raised <номер сообщения>); ответил — одной командой ${later}`;
  if (c.unsigned && (reminders(c) || waitOver(c, now))) return `одной командой вместе с шагом, который сделан: case set ${c.id} --reminded <номер сообщения> ${whole}, или ${later}`;
  return `одной командой case set ${c.id} ${whole}`;
}

const WAYS = "напомнил человеку — --reminded <номер сообщения> --waiting-back <новый срок>; "
  + "поднял поручившему — --raised <номер сообщения>; ответ пришёл или больше не ждём — --no-waiting --note \"<что ответили или почему>\"; "
  + "человек или поручивший назвал другой срок — --later <номер сообщения> --waiting-back <срок> --note \"<кто и что сказал>\"; либо case close с причиной";

/**
 * What this record does to the wait: `words` for the journal, or `refused` — with `act` (the installation works through
 * overdue waits) a record that only moves the date or says «nothing new» is not taken. Schedules, threads and links of
 * the same call are kept all the same: the caller drops only the words. A wrong step throws, nothing is written.
 */
export function waitStep(c: Card, a: SetArgs, now: Date): { words?: string; refused?: string } {
  const steps = [a.reminded, a.raised, a.later].filter(x => x !== undefined), asked = raised(c);
  if (a.waitingBack && !Number.isFinite(backTime(a.waitingBack))) throw new Error(`--waiting-back — дата, например ${now.toISOString().slice(0, 10)}T15:00:00+03:00`);
  ownWords(c, a);
  if (!steps.length) {
    if (!a.act || a.quiet) return {};
    // Once for a case: the date moves without a step, or its check would stay without rights for good. The reminders stay counted.
    if (writtenAnew(c, a, now) && !c.unsigned && !asked && reminders(c) < REMINDERS) return { words: "шаг и ожидание записаны заново" };
    const another = Boolean(a.waitingWho && c.waiting?.who && !samePerson(a.waitingWho, c.waiting.who));
    // An overdue wait, or one with reminders, ends or passes to another person, only with the reason: the count starts anew after it.
    if ((a.noWaiting || another) && (asked || reminders(c) || waitOver(c, now)) && !a.note?.trim())
      throw new Error("напиши в --note, что ответили или почему больше не ждём: счёт напоминаний начнётся заново");
    if (a.noWaiting || (another && a.waitingBack && backTime(a.waitingBack) > now.getTime() && a.note?.trim())) return {};
    if (!asked && a.waitingBack && reminders(c) && !another)
      throw new Error(`${c.id}: уже напоминали (${reminders(c)} из ${REMINDERS}), срок переносит только новый шаг. Что можно: ${WAYS}`);
    if (asked && a.waitingBack) throw new Error(`${c.id}: вопрос поднят поручившему (сообщение ${asked.message}); новый срок — по его ответу: --later <номер сообщения> --waiting-back <срок> --note "<что решил>"`);
    const says = a.note !== undefined || a.next !== undefined || a.state || a.waitingWho || a.waitingWhat || a.waitingBack;
    // The working subthread writes what it has done: the case stays on the list until somebody takes a step.
    const progress = a.progress && a.next !== undefined && !a.state && !a.waitingWho && !a.waitingWhat && !a.waitingBack;
    if (says && !progress && a.state !== "done_unverified" && waitOver(c, now))
      return { refused: `${c.id}: ${passed(c)}, запись без действия не принята. Что можно: ${WAYS}. Другие слова добавь к этому шагу в --note.` };
    return {};
  }
  if (steps.length > 1 || a.noWaiting) throw new Error("одно из: --reminded, --raised, --later, --no-waiting");
  if (!message(steps[0]!)) throw new Error("--reminded, --raised и --later — номер сообщения или ссылка на комментарий; слова — в --note");
  if (a.raised !== undefined) {
    // Raised already, and now there is nothing to tell: only the mark is put, the week goes on from the first message.
    if (a.nothing && sameRaise(c, a, now)) {
      if (a.waitingBack) throw new Error("новый срок — отдельной командой, когда его назовёт поручивший (--later)");
      return { words: `сообщение ${a.raised}: сообщить пока нечего` };
    }
    if (number(c.raised?.message) === number(a.raised)) throw new Error(`сообщение ${a.raised} уже записано: подними вопрос заново`);
    if (asked && now.getTime() - new Date(asked.at).getTime() < RAISED_FOR) throw new Error(`${c.id}: вопрос уже поднят (сообщение ${asked.message}), снова — не раньше чем через неделю`);
    if (a.waitingBack) throw new Error("поднятое дело ждёт решения поручившего: новый срок запиши после ответа (--later)");
    return { words: `поднято поручившему, сообщение ${a.raised}${a.nothing ? ". Сообщить пока нечего" : ""}` };
  }
  if (!c.waiting) throw new Error(`${c.id}: дело никого не ждёт`);
  if (a.waitingWho && c.waiting.who && !samePerson(a.waitingWho, c.waiting.who)) throw new Error("ждём уже другого человека — это новое ожидание: --no-waiting вместе с --waiting-who и --waiting-back");
  if (!a.waitingBack || backTime(a.waitingBack) <= now.getTime()) throw new Error("нужен новый срок в будущем: --waiting-back <дата>");
  if (a.later !== undefined) {
    if (!a.note?.trim()) throw new Error("--note — кто и что сказал о новом сроке");
    if (number(c.waiting.moved) === number(a.later)) throw new Error(`срок по сообщению ${a.later} уже переносили`);
    return { words: `срок перенесён на ${a.waitingBack}, сообщение ${a.later}` };
  }
  if (asked) throw new Error(`${c.id}: вопрос поднят поручившему (сообщение ${asked.message}) — сначала его решение (--later, --no-waiting или case close)`);
  const count = reminders(c);
  if (count && number(c.reminded!.message) === number(a.reminded)) throw new Error(`напоминание ${a.reminded} уже записано`);
  if (count >= REMINDERS) throw new Error(`${c.id}: напоминали ${count} раза без ответа — больше не напоминай: подними вопрос поручившему (--raised <номер сообщения>) или закрой дело`);
  return { words: `напоминание ${count + 1} из ${REMINDERS}, сообщение ${a.reminded}, новый срок ${a.waitingBack}` };
}

/** The question is with the giver already: raised less than a week ago, or by this very message. */
const sameRaise = (c: Card, a: SetArgs, now: Date) => {
  const asked = raised(c);
  return Boolean(asked && (number(asked.message) === number(a.raised) || now.getTime() - new Date(asked.at).getTime() < RAISED_FOR));
};

/** The card after the record; `had` — the wait before it. A settled question stays on the card as done: its day counts. */
export function applyWait(c: Card, a: SetArgs, had: Card["waiting"], now: Date, anew = false): void {
  const at = now.toISOString(), settle = () => {
    if (c.raised && !c.raised.done && c.state === "decision" && !a.state) c.state = c.waiting ? "waiting" : "open";
    if (c.raised) c.raised.done = true;
    c.reminded = null;
  };
  const another = a.waitingWho && had?.who && !samePerson(a.waitingWho, had.who);
  if (a.noWaiting || (c.waiting && !had) || another) {
    if (!anew || !had) settle();
    if (c.waiting) c.waiting.since = at;
  }
  if (a.reminded !== undefined) c.reminded = { count: (c.reminded?.count ?? 0) + 1, message: a.reminded, at };
  if (a.raised !== undefined) {
    if (a.nothing && sameRaise(c, a, now)) c.raised!.last = a.raised;
    else c.raised = { message: a.raised, at };
    // Nobody was awaited: now it is the giver, and the case comes back in a week.
    if (!c.waiting) c.reminded = null;
    c.waiting ??= { who: c.by || "поручивший", what: "решение", since: at, back: new Date(now.getTime() + RAISED_FOR).toISOString() };
    if (a.nothing) c.waiting.nothing = true;
    if (nothingYet(c)) { c.next = NOTHING.next; c.waiting.what = NOTHING.what; }
    if (c.state === "open" || c.state === "waiting") c.state = "decision";
  }
  if (a.later !== undefined && c.waiting) c.waiting.moved = a.later;
  if (c.waiting?.nothing && (another || c.state === "done_unverified")) delete c.waiting.nothing;
  if (nothingYet(c) && a.raised === undefined && a.waitingBack) { c.next = AGAIN.next(a.waitingBack); c.waiting!.what = AGAIN.what; }
  if (raised(c) && a.raised === undefined && a.waitingBack) settle();   // the giver has decided: a new round
}

export interface WaitView {
  act: boolean;
  /** Only the overdue waits are asked for; with `act` off they are a list for the coordinator. */
  list?: boolean;
  zone?: string;
  /** Cases of the whole installation, closed today too: a giver told today from another chat is not told again. */
  everywhere?: () => Card[];
  /** The case's task by the last known word of the tracker: closed, or its status is not known here. */
  task?: (c: Card) => "closed" | "unknown" | null;
}

export function local(at: Date, zone: string) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone: zone, weekday: "short", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23" })
    .formatToParts(at).map(x => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, short: `${p.day}.${p.month}`, hour: Number(p.hour), weekend: p.weekday === "Sat" || p.weekday === "Sun" };
}
export const usable = (zone: string | undefined) => { try { new Intl.DateTimeFormat("en", { timeZone: zone }); return zone || "Europe/Moscow"; } catch { return "Europe/Moscow"; } };

/** At night (21:00–09:00) and at the weekend people are not reminded: when the next hour for it comes, or null — now. */
export function quietUntil(now: Date, zone?: string): string | null {
  const z = usable(zone), closed = (t: Date) => { const l = local(t, z); return l.weekend || l.hour < 9 || l.hour >= 21; };
  if (!closed(now)) return null;
  let t = new Date(Math.ceil(now.getTime() / 1_800_000) * 1_800_000);
  while (closed(t)) t = new Date(t.getTime() + 1_800_000);
  return `${local(t, z).short} 09:00`;
}

/** The overdue waits of these cases as one list by who gave them: one message a day to each, for all of their cases. */
export function overdueReport(cards: Card[], now: Date, v: WaitView): string[] {
  const late = cards.filter(c => waitOver(c, now)), advise = v.act;
  if (!late.length) return [];
  if (!v.act && !v.list) return late.map(c => `${c.id} «${c.title}»: ${passed(c)} — ${raised(c) ? `спроси поручившего один раз: «спросить ещё, закрыть или передать?» — и запиши: case set ${c.id} --raised <номер сообщения>, тогда строка вернётся через неделю` : "напомни или реши"}`);
  const z = usable(v.zone), today = local(now, z).day, all = v.everywhere?.() ?? cards;
  const name = (c: Card) => (c.by ?? "").trim().toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ");
  // A card without the giver's id belongs to the only person of that very name who has one.
  const ids = (n: string) => [...new Set(all.concat(cards).filter(c => c.byId && name(c) === n).map(c => c.byId!))];
  const giver = (c: Card) => c.byId || (name(c) && ids(name(c)).length === 1 ? ids(name(c))[0]! : name(c) || "?");
  const day = (iso: string) => Number.isFinite(new Date(iso).getTime()) ? local(new Date(iso), z).short : iso;
  const quiet = quietUntil(now, z);
  const out = [advise
    ? `Срок ожидания прошёл — ${late.length}. Запись «нового нет» по ним не принимается. Что можно: ${WAYS}. `
      + "Поручившему — одно сообщение в день на все его дела: «жду … от … с …: спросить ещё, закрыть, передать?»."
      + (quiet ? ` Сейчас ночь или выходной: людям не напоминай, ближайшее время — ${quiet}.` : "")
    : `Срок ожидания прошёл — ${late.length}. Это список для координатора: по нему пока никому не пиши и дела не меняй.`];
  for (const key of new Set(late.map(giver))) {
    const theirs = late.filter(c => giver(c) === key);
    const told = all.some(c => giver(c) === key && c.raised && local(new Date(c.raised.at), z).day === today);
    out.push(`Поручил ${theirs[0]!.by || "неизвестно кто"} — ${theirs.length}`
      + (advise && told ? " (сегодня ему уже писали: поднимай не раньше завтра)" : "") + ":");
    for (const c of theirs) {
      const w = c.waiting!, n = reminders(c), task = v.task?.(c);
      out.push(`- ${c.id} «${c.title}»: ${passed(c)}; ${nothingYet(c) ? w.what : `ждём ${w.what ? `${w.what} ` : ""}от ${w.who ?? "?"}${w.since ? ` с ${day(w.since)}` : ""}`}; напоминали ${n} из ${REMINDERS}`
        + (c.raised && !raised(c) ? `; поднимали ${day(c.raised.at)}` : "")
        + (task === "closed" ? "; задача в трекере закрыта — никому не пиши, предложи поручившему закрыть дело"
          : task === "unknown" ? "; сначала сверь статус задачи в трекере"
          : advise && raised(c) ? "; напиши только поручившему, одно короткое сообщение: «спросить ещё, закрыть или передать?»"
          : n >= REMINDERS ? "; только поднять или закрыть" : ""));
    }
  }
  return out;
}
