/** The daily review's message to the owner's conversation; the same text tells its turn from any other (writersOf). */
export const DAILY_ASK = (problems: number, worked: number) => `[ежедневная сверка дел] Замечаний по делам: ${problems}; программ по расписанию, у которых была работа: ${worked}. `
  + "Выполни `bb personal-assistant case check --all`, пройди замечания и раздел «Результаты программ»: открой сами результаты, а не журнал; порядок — навык task-tracking, «Is the result there». "
  + "Чего не хватает — доделай и почини. Человеку пиши, только когда ему есть что узнать или решить; иначе ответь ровно NO_REPLY.";

/** The whole text and nothing beside it: only the two numbers differ. */
export function isDailyAsk(text: unknown): boolean {
  const n = typeof text === "string" ? /^\[[^\]]+\] [^:]+: (\d{1,6}); [^:]+: (\d{1,6})\. /.exec(text) : null;
  return Boolean(n) && text === DAILY_ASK(Number(n![1]), Number(n![2]));
}
