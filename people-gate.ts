import { closeSync, constants, fstatSync, openSync, readSync, realpathSync } from "node:fs";
import { isAbsolute } from "node:path";
import { z } from "zod";

/** С188: may this installation work with people besides its owner? The record setup writes (first_install.py) says it; this
 * is the platform's memory that there was one, and its answer to the bridge.
 *
 * required — setup recorded the installation as new, before the bot had an owner: the bridge remembers it for good and from then on lets people in on "open" only.
 * state — "closed": people are refused now; "broken": the record is lost, broken or says another thing than was remembered:
 * people stay as they were, the record has to be put back; "unknown": it cannot be told yet (for a later release).
 * missing — what keeps people out: "record" — it was here and is lost or broken; "release" — this version does not open people
 * of a new installation yet. A later release puts its own conditions there, and the record stays the same. */
export const peopleGateRpc = {
  peopleGate: {
    input: z.object({}).strict(),
    output: z.object({ required: z.boolean(), state: z.enum(["open", "closed", "broken", "unknown"]),
      missing: z.array(z.string()), unsure: z.array(z.string()) }),
  },
  // Setup says where the record is, before the bot has an owner: the coordinator project is not in the settings yet.
  installationRecorded: {
    input: z.object({ folder: z.string().min(1) }).strict(),
    output: z.object({ required: z.boolean() }),
  },
};
export type Gate = z.infer<typeof peopleGateRpc.peopleGate.output>;

type Kv = { get: <T>(key: string) => Promise<T | undefined | null>; set: (key: string, value: never) => Promise<unknown> };
type Seen = { folder: string; first: boolean };
const SEEN = "installation:recorded", LARGEST = 4096;
const OPEN: Gate = { required: false, state: "open", missing: [], unsure: [] };

/** The record of a workspace: is it a first installation? undefined — lost, broken or not a record. */
export function recordedFirst(folder: string): boolean | undefined {
  let fd: number | undefined;
  try {
    fd = openSync(`${folder}/local/installation.json`, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const info = fstatSync(fd);
    if (!info.isFile() || info.size > LARGEST) return undefined;
    const text = Buffer.alloc(LARGEST);
    const record = JSON.parse(text.toString("utf8", 0, readSync(fd, text, 0, LARGEST, 0)));
    return record?.schema === 1 && typeof record.first === "boolean" ? record.first : undefined;
  } catch { return undefined; }
  finally { if (fd !== undefined) closeSync(fd); }
}

const real = (folder: string) => { try { return realpathSync(folder); } catch { return folder; } };

/** For the owner, in doctor. */
export function gateLine(gate: Gate | undefined): string {
  if (!gate) return "Другие люди: узнать, закрыты ли они, не удалось — повторите команду.";
  return [gate.required ? "Другие люди закрыты: новый помощник отвечает только владельцу в личке. Открыть его другим людям можно будет в следующей версии." : "",
    gate.missing.includes("record") ? "Запись об установке local/installation.json пропала, испорчена или изменена. Верните её из копии." : ""].filter(Boolean).join("\n");
}

export function peopleGate(kv: Kv, projectFolders: () => Promise<Iterable<string>>) {
  let known: Seen | undefined;
  /** undefined — no record was ever here. Not read — an error: the bridge gets no answer and goes by what it remembers. */
  const seen = async (): Promise<Seen | undefined> => {
    if (known) return known;
    const kept = await kv.get<Seen>(SEEN);
    if (kept === undefined || kept === null) return undefined;
    if (typeof kept.folder !== "string" || typeof kept.first !== "boolean") throw new Error("what is remembered of the record does not read");
    return known = { folder: kept.folder, first: kept.first };
  };
  return {
    async gate(): Promise<Gate> {
      const was = await seen();
      if (!was) return OPEN;
      const required = was.first, wrong = recordedFirst(was.folder) !== was.first;   // the memory decides, the file is only compared
      return { required, state: required ? "closed" : wrong ? "broken" : "open",
        missing: [...wrong ? ["record"] : [], ...required ? ["release"] : []], unsure: [] };
    },
    async recorded(folder: string): Promise<{ required: boolean }> {
      if (!isAbsolute(folder) || ![...await projectFolders()].some(one => real(one) === real(folder))) throw new Error("not a folder of a project of this BB");
      const first = recordedFirst(folder);
      if (first === undefined) throw new Error("no record of the installation in this folder");
      const next = { folder, first: first || (await seen())?.first === true };   // once new, never carried over later
      await kv.set(SEEN, next as never);
      known = undefined;
      const kept = await seen();
      if (kept?.folder !== next.folder || kept.first !== next.first) throw new Error("the record was not remembered");
      return { required: kept.first };
    },
  };
}
