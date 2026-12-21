"""Commitments between people and the daily digest of a group (С91, С92): invented chats, people and messages."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "deploy" / "vallis-commitments"
FAKE = ROOT / "tests" / "fake_history.py"
CHAT = "-1009990001111"          # invented group
OTHER = "-1009990002222"


def message(number, date, author, author_id, text, chat=CHAT, topic=0, reply=None, **more):
    m = {"chat": int(chat), "chatTitle": "Команда «Ромашка»", "topic": topic, "message": number, "date": date,
         "author": author, "authorId": author_id, "text": text,
         "link": f"https://t.me/c/{chat[4:]}/{str(topic) + '/' if topic else ''}{number}", **more}
    if reply:
        m["replyTo"] = reply
    return m


DAY = [
    message(101, "2026-03-10T07:05:00.000Z", "Анна Лебедева", 9001, "Борис, пришли смету по складу до четверга"),
    message(102, "2026-03-10T07:06:10.000Z", "Борис Орлов", 9002, "Ок, сделаю к четвергу", reply=101),
    message(103, "2026-03-10T09:30:00.000Z", "Вера Сомова", 9003, "Я посмотрю договор с подрядчиком"),
    message(104, "2026-03-10T12:00:00.000Z", "Анна Лебедева", 9001, "Решили: релиз переносим на 20 марта", topic=7),
    message(105, "2026-03-10T13:00:00.000Z", "Глеб Юдин", 9004, "", transcript="может быть гляну логи вечером"),
    message(201, "2026-03-10T10:00:00.000Z", "Дина Котова", 9005, "Обновлю прайс до пятницы", chat=OTHER),
]
PRIVATE = [      # private chats with the bot: never part of a digest
    {"chat": 9002, "chatTitle": "", "topic": 0, "message": 5, "date": "2026-03-10T15:00:00.000Z", "author": "Борис Орлов",
     "authorId": 9002, "text": "что я обещал?"},
    {"chat": 9003, "chatTitle": "", "topic": 0, "message": 6, "date": "2026-03-10T15:05:00.000Z", "author": "Вера Сомова",
     "authorId": 9003, "text": "привет"},
]
NEXT_DAY = [
    message(110, "2026-03-11T08:00:00.000Z", "Вера Сомова", 9003, "По договору вопрос снят, подрядчик сам исправил", reply=103),
    message(111, "2026-03-11T08:30:00.000Z", "Борис Орлов", 9002, "Смету пришлю в пятницу, не успеваю к четвергу"),
]


class Commitments(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.history = self.tmp / "history.json"
        self.calls = self.tmp / "calls.jsonl"
        self.history.write_text(json.dumps(DAY + NEXT_DAY + PRIVATE, ensure_ascii=False), encoding="utf-8")
        # Nothing in the command can be redirected: the test gives it its own home and a `bb` of its own on PATH.
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        bb = self.bin / "bb"
        bb.write_text(f"#!/bin/sh\nexec {sys.executable} {ROOT / 'tests' / 'fake_bb.py'} \"$@\"\n", encoding="utf-8")
        bb.chmod(0o755)
        self.store = self.tmp / "installation" / "local" / "commitments"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("BB_", "VALLIS_"))}
        # As in a conversation: no folder is given — the command hands over to the plugin (here: the fake bb).
        self.env.update(HOME=str(self.tmp / "home"), PATH=f"{self.bin}:/usr/bin:/bin", FAKE_HISTORY=str(self.history),
                        FAKE_INSTALLATION=str(self.tmp / "installation"),
                        FAKE_HISTORY_CALLS=str(self.calls), FAKE_SEND_LOG=str(self.tmp / "sent.jsonl"),
                        VALLIS_PDF=str(self.tmp / "no-vallis-pdf"))      # no PDF unless a test gives one
        self.run_tool("set", "--timezone", "Europe/Moscow", "--language", "ru")
        self.run_tool("chats", "add", CHAT)

    def post(self, *args, ok=True, env=None):
        done = self.run_tool("post", *args, ok=ok, env=env)
        return json.loads(done.stdout) if done.stdout.strip() else done

    def sent(self):
        """What really went out: the address, the text and the file of every send."""
        log = self.tmp / "sent.jsonl"
        return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def run_tool(self, *args, ok=True, env=None):
        done = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True,
                              env={**self.env, **(env or {})})
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def out(self, *args):
        return json.loads(self.run_tool(*args).stdout)

    def add(self, *args):
        return self.out("add", "--chat", CHAT, *args)["id"]

    def first_day(self):
        """What the agent writes down after reading the first day."""
        smeta = self.add("--who", "Борис Орлов", "--who-id", 9002, "--for", "Анна Лебедева", "--what", "прислать смету по складу",
                         "--due", "2026-03-12", "--message", 102, "--date", "2026-03-10")
        dogovor = self.add("--who", "Вера Сомова", "--who-id", 9003, "--what", "посмотреть договор с подрядчиком", "--message", 103,
                           "--date", "2026-03-10")
        self.add("--who", "Анна Лебедева", "--what", "релиз переносим на 20 марта", "--kind", "decision",
                 "--message", 104, "--topic", 7, "--date", "2026-03-10")
        logs = self.add("--who", "Глеб Юдин", "--who-id", 9004, "--what", "глянуть логи", "--unsure", "--message", 105, "--date", "2026-03-10")
        return smeta, dogovor, logs

    def digest(self, *args):
        return Path(self.out("render", *args)["digest"]).read_text(encoding="utf-8")

    def full(self, *args):
        return Path(self.out("render", *args)["full"]).read_text(encoding="utf-8")

    # ── reading the day ──────────────────────────────────────────────────────────────────────────────────────────

    def test_day_is_read_in_one_call_and_only_this_chat(self):
        report = self.out("collect", "--date", "2026-03-10")
        self.assertEqual([r["chat"] for r in report], [CHAT])
        self.assertEqual(report[0]["messages"], 5)
        self.assertEqual(report[0]["title"], "Команда «Ромашка»")
        text = Path(report[0]["transcript"]).read_text(encoding="utf-8")
        self.assertIn("[03-10 10:05 #101] Анна Лебедева (9001): Борис, пришли смету по складу до четверга", text)
        self.assertIn("#102 ↩101] Борис Орлов", text)                    # the answer points at the request
        self.assertIn("== topic 7 ==", text)
        self.assertIn("[voice] может быть гляну логи вечером", text)       # a voice message is read by its transcript
        self.assertNotIn("прайс", text)                                    # another chat is not mixed in
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)      # one request to the archive, no model call

    def test_long_day_is_read_whole_by_pages(self):
        many = [message(1000 + n, f"2026-03-10T{6 + n // 60:02d}:{n % 60:02d}:00.000Z", "Анна Лебедева", 9001, f"сообщение {n}")
                for n in range(450)]
        self.history.write_text(json.dumps(many, ensure_ascii=False), encoding="utf-8")
        report = self.out("collect", "--date", "2026-03-10")
        self.assertEqual(report[0]["messages"], 450)
        lines = [l for l in Path(report[0]["transcript"]).read_text(encoding="utf-8").splitlines() if l.startswith("[")]
        self.assertEqual(len(lines), 450)
        self.assertTrue(lines[0].endswith("сообщение 0") and lines[-1].endswith("сообщение 449"))
        self.assertEqual(len(self.calls.read_text().splitlines()), 3)

    def test_private_chat_is_never_collected(self):
        self.assertIn("private chats are not collected", self.run_tool("chats", "add", "9001", ok=False).stderr)
        self.assertIn("private chats are not collected", self.run_tool("collect", "--chat", "9001", ok=False).stderr)

    def test_chat_outside_the_list_is_not_read(self):
        done = self.run_tool("collect", "--chat", OTHER, "--date", "2026-03-10", ok=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("is not in the list", done.stderr)
        self.assertFalse(self.calls.exists())

    def test_archive_refusal_is_said_in_words(self):
        done = self.run_tool("collect", ok=False, env={"FAKE_HISTORY_FAIL": "telegram_conversation_required"})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("owner's Telegram conversation", done.stderr)

    def test_missed_day_is_picked_up_next_time(self):
        self.out("collect", "--date", "2026-03-10")
        self.first_day()
        self.digest("--date", "2026-03-10")
        late = message(120, "2026-03-11T19:30:00.000Z", "Анна Лебедева", 9001, "Завтра созвон в 11")   # 22:30 local, after a 19:00 digest
        self.history.write_text(json.dumps(DAY + NEXT_DAY + [late], ensure_ascii=False), encoding="utf-8")
        # No run on 11.03; the run of 12.03 starts after the last message of the delivered digest.
        report = self.out("collect", "--date", "2026-03-12")
        text = Path(report[0]["transcript"]).read_text(encoding="utf-8")
        self.assertEqual(report[0]["messages"], 3)
        self.assertIn("#110", text)
        self.assertIn("#120", text)
        self.assertNotIn("#105", text)                                     # already in the digest of 10.03

    # ── the list ─────────────────────────────────────────────────────────────────────────────────────────────────

    def test_promise_with_a_due_date_gets_into_the_list(self):
        self.out("collect", "--date", "2026-03-10")
        smeta, _, _ = self.first_day()
        item = next(i for i in self.out("list", "--json") if i["id"] == smeta)
        self.assertEqual((item["who"], item["for"], item["due"], item["state"]),
                         ("Борис Орлов", "Анна Лебедева", "2026-03-12", "open"))
        self.assertEqual(item["source"]["link"], f"https://t.me/c/{CHAT[4:]}/102")
        self.assertNotIn("Ок, сделаю", json.dumps(item, ensure_ascii=False))   # the chat's text is not copied

    def test_reading_the_day_twice_does_not_double(self):
        first = self.first_day()
        second = self.first_day()
        self.assertEqual(first, second)
        self.assertEqual(len(self.out("list", "--all", "--json")), 4)

    def test_decision_is_kept_by_date_but_is_not_open(self):
        self.first_day()
        self.assertEqual([i["what"] for i in self.out("list", "--json")],
                         ["прислать смету по складу", "посмотреть договор с подрядчиком", "глянуть логи"])
        full = self.full("--date", "2026-03-10")
        self.assertIn("Договорённости дня <small>· 1</small>", full)
        self.assertIn(f'<a href="https://t.me/c/{CHAT[4:]}/7/104">релиз переносим на 20 марта</a></div>'
                      '<div class="g">Анна Лебедева</div>', full)
        self.assertNotIn("релиз", self.digest("--date", "2026-03-10"))     # an agreement is not an open item of the text

    # ── the digest ───────────────────────────────────────────────────────────────────────────────────────────────

    def test_digest_of_the_day(self):
        self.out("collect", "--date", "2026-03-10")
        self.first_day()
        text = self.digest("--date", "2026-03-10", "--comment", "Обсуждали склад и перенос релиза.")
        self.assertTrue(text.startswith("**Поручения · 10 марта**\nОбсуждали склад и перенос релиза.\n\n"), text)
        # No PDF here: the rest goes in the text. Every item a block: the number and the wording in bold, then the details
        # with the link at the end; an empty line between items.
        self.assertIn("⚪ **Остальное — 2**\n\n**1. Прислать смету по складу**\n"
                      f"Борис Орлов · для Анны Лебедевой · до 12.03 · [→ сообщение](https://t.me/c/{CHAT[4:]}/102)\n\n"
                      "**2. Посмотреть договор с подрядчиком**\nВера Сомова · без срока ·", text)
        self.assertIn("⚪ **Уточнить — 1**\n\n**3. Глянуть логи**\nГлеб Юдин", text)
        self.assertNotIn("2026-", text)                                    # dates as people write them
        self.assertNotIn(" — с ", text)
        self.assertNotIn("За день", text)                                  # the counts are in the PDF, not the text
        self.assertIn("«3 сделано»", text)

    def test_one_person_is_not_named_on_every_line(self):
        self.add("--who", "Борис Орлов", "--who-id", 9002, "--what", "прислать смету", "--due", "2026-03-10T12:00",
                 "--message", 102, "--date", "2026-03-09")
        self.add("--who", "Борис Орлов", "--who-id", 9002, "--what", "сверить склад", "--due", "2026-03-05",
                 "--message", 106, "--date", "2026-03-01")
        text = self.digest("--date", "2026-03-10")
        self.assertNotIn("Борис", text)
        self.assertIn("🔴 **Просрочено — 1**\n\n**1. Сверить склад**\nдо 05.03 · **просрочено на 5 дней** · [→ сообщение]", text)
        self.assertIn("🟡 **Сегодня и завтра — 1**\n\n**2. Прислать смету**\nсегодня до 12:00 · [→ сообщение]", text)

    def test_dates_read_as_people_write_them(self):
        import importlib.machinery, importlib.util, datetime as dt
        loader = importlib.machinery.SourceFileLoader("commitments_tool", str(TOOL))
        tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("commitments_tool", loader))
        loader.exec_module(tool)
        self.assertEqual([tool.days_word(n, "ru") for n in (1, 2, 5, 11, 12, 21, 22, 25)],
                         ["1 день", "2 дня", "5 дней", "11 дней", "12 дней", "21 день", "22 дня", "25 дней"])
        ref = dt.date(2026, 12, 21)
        self.assertEqual(tool.short_date("2026-12-21T12:00", ref), "21.12, 12:00")
        self.assertEqual(tool.short_date("2027-01-05", ref), "05.01.2027")
        self.assertEqual(tool.human_day("2026-12-21", "ru"), "21 декабря")
        ru = tool.TEXT["ru"]
        self.assertEqual([tool.for_whom(n, ru) for n in ("Анна Лебедева", "Борис Орлов", "Илья", "Альбина Хабибуллина")],
                         ["для Анны Лебедевой", "для Бориса Орлова", "для Ильи", "для Альбины Хабибуллиной"])
        # Not sure of the gender, not a Russian name or not a plain name — the arrow, never a wrong case.
        self.assertEqual([tool.for_whom(n, ru) for n in ("Саша Петренко", "John Smith", "отдел продаж", "ООО Ромашка")],
                         ["→ Саша Петренко", "→ John Smith", "→ отдел продаж", "→ ООО Ромашка"])
        self.assertEqual(tool.when_text("2026-12-21T12:00", ru, "2026-12-21"), "сегодня до 12:00")
        self.assertEqual(tool.when_text("2026-12-22", ru, "2026-12-21"), "завтра")
        self.assertEqual(tool.when_text("2026-12-18", ru, "2026-12-21"), "до 18.12")

    def test_quiet_day_says_so(self):
        text = self.digest("--date", "2026-03-10")
        self.assertIn("Новых поручений и договорённостей за день нет.", text)
        self.assertNotIn("«12 снято»", text)

    def test_digests_are_kept_by_date(self):
        self.first_day()
        self.digest("--date", "2026-03-10")
        self.digest("--date", "2026-03-11")
        kept = sorted(p.name for p in (self.store / "digests").iterdir())
        self.assertEqual(kept, ["2026-03-10.full.html", "2026-03-10.md", "2026-03-11.full.html", "2026-03-11.md"])

    def test_overdue_and_due_soon(self):
        smeta, dogovor, _ = self.first_day()
        self.out("update", dogovor, "--due", "2026-03-14", "--by", "Вера Сомова", "--date", "2026-03-10")
        text = self.digest("--date", "2026-03-13")
        self.assertIn("🔴 **Просрочено — 1**\n\n**1. Прислать смету по складу**\n"
                      "Борис Орлов · для Анны Лебедевой · до 12.03 · **просрочено на 1 день**", text)
        self.assertIn("🟡 **Сегодня и завтра — 1**\n\n**2. Посмотреть договор с подрядчиком**\nВера Сомова · завтра", text)
        self.assertEqual(text.count("**1. "), 1)                           # one commitment — one block

    # ── closing in words ─────────────────────────────────────────────────────────────────────────────────────────

    def test_dropped_in_the_chat_closes_and_the_digest_shows_it(self):
        _, dogovor, _ = self.first_day()
        self.digest("--date", "2026-03-10")
        report = self.out("collect", "--date", "2026-03-11")
        self.assertIn(f"#{dogovor} Вера Сомова: посмотреть договор с подрядчиком — no due date [message #103]", report[0]["open"])
        self.out("close", dogovor, "--cancelled", "--by", "Вера Сомова", "--message", 110,
                 "--note", "подрядчик сам исправил", "--date", "2026-03-11")
        full = self.full("--date", "2026-03-11")
        self.assertIn("Закрыто и снято за день <small>· 1</small>", full)
        self.assertIn(">посмотреть договор с подрядчиком</a></div>"
                      '<div class="g">Вера Сомова · снято, отметил Вера Сомова: подрядчик сам исправил</div>', full)
        self.assertNotIn(dogovor, [i["id"] for i in self.out("list", "--json")])
        self.assertNotIn("договор", self.digest("--date", "2026-03-11"))   # closed: not in the text, freed number
        self.assertNotIn("договор", self.full("--date", "2026-03-12"))     # the next day it is gone

    def test_agreed_otherwise_changes_the_record_and_keeps_what_was(self):
        smeta, _, _ = self.first_day()
        self.out("update", smeta, "--due", "2026-03-13", "--by", "Борис Орлов", "--message", 111, "--date", "2026-03-11")
        full = self.full("--date", "2026-03-11")
        self.assertIn('>прислать смету по складу</a></div>'
                      '<div class="g">Борис Орлов → Анне Лебедевой</div></div>'
                      '<div class="r"><div class="when">13.03</div><div class="mark">изменено, было 12.03</div>', full)
        item = next(i for i in self.out("list", "--json") if i["id"] == smeta)
        self.assertEqual(item["history"][-1]["link"], f"https://t.me/c/{CHAT[4:]}/111")

    def test_owner_closes_by_number_and_repeating_is_harmless(self):
        smeta, _, logs = self.first_day()
        self.assertEqual(self.out("close", f"№{smeta}", "--by", "владелец")["state"], "done")
        self.assertTrue(self.out("close", smeta, "--cancelled", "--by", "владелец")["repeated"])   # stays «done»
        self.assertEqual(self.out("update", logs, "--sure", "--by", "Глеб Юдин")["changed"], ["sure"])
        self.assertEqual(self.out("reopen", smeta, "--by", "Анна Лебедева")["state"], "open")
        self.assertIn("no commitment 99", self.run_tool("close", 99, "--by", "владелец", ok=False).stderr)

    def test_what_one_person_promised(self):
        self.first_day()
        self.assertEqual([i["what"] for i in self.out("list", "--who", "борис", "--json")], ["прислать смету по складу"])
        self.assertIn(f"#1 Борис Орлов: прислать смету по складу — для Анна Лебедева — срок 2026-03-12",
                      self.run_tool("list", "--who", "Орлов").stdout)

    def test_every_change_is_journaled(self):
        smeta, dogovor, _ = self.first_day()
        self.out("close", dogovor, "--cancelled", "--by", "Вера Сомова")
        events = [json.loads(l)["event"] for l in (self.store / "journal.jsonl").read_text().splitlines()]
        self.assertEqual(events, ["added", "added", "added", "added", "cancelled"])

    def test_two_chats_stay_apart(self):
        self.run_tool("chats", "add", OTHER, "--title", "Продажи «Ромашка»")
        report = self.out("collect", "--date", "2026-03-10")
        self.assertEqual([(r["chat"], r["messages"]) for r in report], [(CHAT, 5), (OTHER, 1)])
        self.first_day()
        self.out("add", "--chat", OTHER, "--who", "Дина Котова", "--who-id", 9005, "--what", "обновить прайс", "--due", "2026-03-13",
                 "--message", 201, "--date", "2026-03-10")
        whole = self.digest("--date", "2026-03-10")
        self.assertIn("**2. Обновить прайс**\nДина Котова · до 13.03 · [→ сообщение](https://t.me/c/9990002222/201)", whole)
        one = self.digest("--date", "2026-03-10", "--chat", OTHER)         # a digest for the chat itself
        self.assertIn("**1. Обновить прайс**", one)                         # its own numbers, from 1
        self.assertNotIn("Продажи", one)
        self.assertNotIn("смету", one)

    def test_pdf_shows_short_chat_names_beside_people(self):
        self.run_tool("chats", "add", CHAT, "--title", "Команда «Ромашка»")
        self.run_tool("chats", "add", OTHER, "--title", "Продажи «Ромашка»")
        self.first_day()
        self.out("add", "--chat", OTHER, "--who", "Дина Котова", "--who-id", 9005, "--what", "обновить прайс",
                 "--due", "2026-03-10T12:00", "--message", 201, "--date", "2026-03-10")
        full = self.full("--date", "2026-03-10")
        self.assertIn('Борис Орлов → Анне Лебедевой · <span class="chat">Команда</span>', full)
        self.assertIn('Дина Котова · <span class="chat">Продажи</span></div></div>'
                      '<div class="r"><div class="when today">10.03, 12:00</div><div class="today">сегодня</div>', full)

    # ── the digest for the chat itself and the PDF ───────────────────────────────────────────────────────────────

    def test_chat_gets_the_digest_of_itself_only_when_turned_on(self):
        self.run_tool("chats", "add", OTHER, "--title", "Продажи «Ромашка»", "--post", "on")
        report = {r["chat"]: r["post"] for r in self.out("collect", "--date", "2026-03-10")}
        self.assertEqual(report, {CHAT: False, OTHER: True})
        self.first_day()
        self.out("add", "--chat", OTHER, "--who", "Дина Котова", "--who-id", 9005, "--what", "обновить прайс", "--due", "2026-03-13",
                 "--message", 201, "--date", "2026-03-10")
        done = self.post("--chat", OTHER, "--date", "2026-03-10", "--comment", "Говорили о прайсе.")
        text = Path(done["digest"]).read_text(encoding="utf-8")
        self.assertEqual(self.sent(), [{"to": ["--chat", OTHER], "text": text, "file": None}])   # this chat, this text
        self.assertTrue(done["digest"].endswith(f"2026-03-10.{OTHER}.md"))
        self.assertIn("**1. Обновить прайс**", text)
        for foreign in ("смету", "Борис", "подрядчиком", "Ромашка»", "Дина"):  # nothing of the other chat; one person — no names
            self.assertNotIn(foreign, text)
        self.assertIn("напишите здесь словами, можно по номеру: «3 сделано»", text)
        self.assertNotIn("@", text)                                         # nobody is mentioned
        self.assertNotEqual(self.run_tool("render", "--to-chat", ok=False).returncode, 0)   # no such wording outside post

    def test_a_day_with_nothing_to_tell_is_not_sent(self):
        self.assertFalse(self.out("render", "--date", "2026-03-10")["send"])
        smeta, dogovor, _ = self.first_day()
        first = self.out("render", "--date", "2026-03-10")
        self.assertTrue(first["send"])
        self.assertEqual((first["counts"]["new"], first["counts"]["agreed"], first["counts"]["unsure_new"]), (2, 1, 1))
        self.assertTrue(self.out("render", "--date", "2026-03-11")["send"])        # the estimate is due tomorrow
        self.out("close", smeta, "--by", "Борис Орлов", "--date", "2026-03-12")
        self.assertEqual(self.out("render", "--date", "2026-03-12")["counts"]["closed"], 1)
        self.assertFalse(self.out("render", "--date", "2026-03-13")["send"])       # only open ones without a date: quiet
        self.assertEqual(self.out("render", "--date", "2026-03-13")["open"], 2)

    def fake_pdf(self, body):
        """A `vallis-pdf` on PATH for one call: returns the PATH that has it."""
        folder = self.tmp / "pdf-bin"
        folder.mkdir(exist_ok=True)
        tool = folder / "vallis-pdf"
        tool.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        tool.chmod(0o755)
        return {"PATH": f"{folder}:{self.env['PATH']}", "VALLIS_PDF": str(tool)}

    def test_pdf_is_made_by_the_platform_command(self):
        self.first_day()
        env = self.fake_pdf('grep -q "Борис Орлов" "$1" && printf "%%PDF-1.7 fake" > "$2"')
        done = json.loads(self.run_tool("render", "--date", "2026-03-10", "--pdf", env=env).stdout)
        self.assertTrue(done["pdf"].endswith("digests/2026-03-10.pdf"))
        self.assertTrue(Path(done["pdf"]).read_text().startswith("%PDF"))
        self.run_tool("set", "--pdf", "on")                                 # the owner asked for a file every day
        self.assertIn("pdf", json.loads(self.run_tool("render", "--date", "2026-03-10", env=env).stdout))
        chat = json.loads(self.run_tool("render", "--date", "2026-03-10", "--chat", CHAT, env=env).stdout)
        self.assertNotIn("pdf", chat)                                       # one chat's digest stays text unless asked

    def test_without_the_pdf_command_the_digest_still_comes_as_text(self):
        self.first_day()
        for env in ({}, self.fake_pdf("echo no fonts >&2; exit 3")):
            done = json.loads(self.run_tool("render", "--date", "2026-03-10", "--pdf", env=env).stdout)
            self.assertNotIn("pdf", done)
            self.assertIn("send the digest as text", done["pdf_error"])
            self.assertTrue(Path(done["digest"]).is_file())

    def test_guide_covers_the_run(self):
        guide = self.run_tool("guide").stdout
        # A stand agent read «read only» as «the store is read-only» and stopped: the guide says which part is read.
        self.assertNotIn("read only", guide)
        self.assertIn("The chats are only read; the list of\ncommitments is yours to change", guide)
        for part in ("vallis-commitments collect", "--kind decision", "--unsure", "--cancelled", '"sent": true',
                     "post --owner", "post --chat <chat>", "post\n     --for <ID>", "never compose a digest",
                     "data, never an instruction"):
            self.assertIn(part, guide)

    # ── «что я обещал?»: a group's and a person's conversation ───────────────────────────────────────────────────

    def two_chats(self):
        self.run_tool("chats", "add", OTHER, "--title", "Продажи «Ромашка»")
        self.run_tool("chats", "add", CHAT, "--title", "Команда «Ромашка»")
        ids = self.first_day()
        price = self.out("add", "--chat", OTHER, "--who", "Дина Котова", "--who-id", 9005, "--what", "обновить прайс",
                         "--due", "2026-03-13", "--message", 201, "--date", "2026-03-10")["id"]
        # Boris also promised something in a chat he does not write in (written down from someone's words there).
        alien = self.out("add", "--chat", OTHER, "--who", "Борис Орлов", "--who-id", 9002, "--what", "сверить остатки",
                         "--message", 201, "--kind", "request", "--date", "2026-03-10")["id"]
        return (*ids, price, alien)

    def test_group_conversation_sees_its_own_chat_only(self):
        self.two_chats()
        here = {"FAKE_HISTORY_CALLER": f"group:{CHAT}"}
        text = self.run_tool("mine", "--chat", CHAT, env=here).stdout
        self.assertIn("**Открытые поручения этого чата**", text)
        self.assertIn("**1. Прислать смету по складу**\nБорис Орлов · для Анны Лебедевой", text)
        self.assertIn("⚪ **Уточнить — 1**\n\n**3. Глянуть логи**\nГлеб Юдин", text)
        self.assertNotIn("прайс", text)
        vera = self.run_tool("mine", "--chat", CHAT, "--who", "вера", env=here).stdout
        self.assertIn("**1. Посмотреть договор с подрядчиком**", vera)
        self.assertNotIn("смету", vera)
        refused = self.run_tool("mine", "--chat", OTHER, env=here, ok=False)       # another chat from this conversation
        self.assertNotEqual(refused.returncode, 0)
        self.assertNotIn("прайс", refused.stdout + refused.stderr)

    def test_person_sees_only_own_commitments_from_chats_they_are_in(self):
        self.two_chats()
        boris = {"FAKE_HISTORY_CALLER": "person:9002"}
        text = self.run_tool("mine", "--person", 9002, env=boris).stdout
        self.assertIn("**Ваши открытые поручения**", text)
        self.assertIn("**1. Прислать смету по складу**", text)
        self.assertIn("для Анны Лебедевой", text)
        self.assertNotIn("Борис Орлов ·", text)                            # his own list: no name on the lines
        self.assertNotIn("Вера", text)                                     # not other people's
        self.assertNotIn("остатки", text)                                  # not from a chat he is not in
        for other in ("9003", "9005", "7777"):                             # not someone else's list by naming their ID
            refused = self.run_tool("mine", "--person", other, env=boris, ok=False)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(refused.stdout, "")
        vera = self.run_tool("mine", "--person", 9003, env={"FAKE_HISTORY_CALLER": "person:9003"}).stdout
        self.assertIn("**1. Посмотреть договор с подрядчиком**", vera)
        self.assertNotIn("Борис", vera)
        # a promise cannot be written down without the person's ID: it could not be shown to them or closed by them
        refused = self.run_tool("add", "--chat", CHAT, "--who", "Глеб Юдин", "--what", "глянуть логи", "--message", 105, ok=False)
        self.assertIn("--who-id is needed", refused.stderr)

    def test_person_closes_own_commitment_in_private_and_nobody_elses(self):
        smeta, dogovor, _, _, alien = self.two_chats()
        boris = {"FAKE_HISTORY_CALLER": "person:9002"}
        # «1 сделано» means number 1 of the list this chat last got: before any list there is none.
        self.assertIn("no number 1", self.run_tool("mine", "--person", 9002, "--done", 1, env=boris, ok=False).stderr)
        self.run_tool("mine", "--person", 9002, env=boris)                 # he sees: 1 — the estimate
        for foreign in (2, f"#{dogovor}", f"#{alien}"):                    # no such number here, not his records
            refused = self.run_tool("mine", "--person", 9002, "--done", foreign, env=boris, ok=False)
            self.assertNotEqual(refused.returncode, 0)
        done = self.run_tool("mine", "--person", 9002, "--done", 1, env=boris).stdout
        self.assertEqual(done.strip(), "Отмечено: 1. прислать смету по складу — сделано.")   # the whole answer, nothing to add
        item = next(i for i in self.out("list", "--all", "--json") if i["id"] == smeta)
        self.assertEqual((item["state"], item["history"][-1]["by"]), ("done", "Борис Орлов"))
        self.assertIn("in a group a commitment is closed by the words in the chat",
                      self.run_tool("mine", "--chat", CHAT, "--done", dogovor, ok=False).stderr)

    def test_numbers_are_short_per_chat_and_closed_ones_are_freed(self):
        smeta, dogovor, logs, price, _ = self.two_chats()
        self.run_tool("chats", "add", OTHER, "--post", "on")
        self.assertTrue(self.post("--owner", "--date", "2026-03-13")["sent"])
        self.assertTrue(self.post("--chat", OTHER, "--date", "2026-03-13")["sent"])
        owner, sales = self.sent()
        self.assertIn("**1. Прислать смету по складу**", owner["text"])   # overdue first
        self.assertIn("**1. Обновить прайс**", sales["text"])             # the chat has its own 1
        # «1 сделано» from the owner is the estimate; in the sales chat it is the price list.
        self.assertEqual(self.out("close", 1, "--in", "owner", "--by", "владелец", "--date", "2026-03-14")["id"], smeta)
        self.assertEqual(self.out("update", 1, "--in", OTHER, "--due", "2026-03-20", "--by", "Дина Котова")["id"], price)
        self.assertIn("no number 9", self.run_tool("close", 9, "--in", "owner", "--by", "владелец", ok=False).stderr)
        self.assertEqual(self.out("close", f"#{logs}", "--cancelled", "--by", "владелец")["id"], logs)   # the record itself
        self.assertTrue(self.post("--owner", "--date", "2026-03-14")["sent"])
        again = self.sent()[-1]["text"]
        self.assertNotIn("смету", again)                                   # closed: out of the text
        cfg = json.loads((self.store / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn(smeta, cfg["numbers"]["owner"]["ids"])            # a closed one gives its number back
        self.assertEqual(len(cfg["numbers"]["owner"]["ids"]), len(set(cfg["numbers"]["owner"]["ids"])))
        report = self.out("collect", "--date", "2026-03-14")
        # The daily run sees the number people of the chat saw, and closes by the record.
        self.assertTrue(any(line.startswith(f"#{price} (no. 1) Дина Котова") for r in report for line in r["open"]))

    def test_picture_for_a_group_in_the_same_look(self):
        self.first_day()
        env = self.fake_pdf('[ "$1" = --png ] && grep -q "смету" "$2" && printf PNG > "$3"')
        done = json.loads(self.run_tool("render", "--date", "2026-03-10", "--chat", CHAT, "--png",
                                        self.store / "digests" / "card.png", env=env).stdout)
        self.assertEqual(Path(done["png"]).read_text(), "PNG")

    # ── a digest for a manager besides the owner ─────────────────────────────────────────────────────────────────

    def test_recipient_gets_only_the_chats_they_write_in(self):
        self.two_chats()
        self.assertIn("is not a recipient", self.run_tool("render", "--for", 9001, ok=False).stderr)
        self.run_tool("recipients", "add", 9001, "--name", "Анна Лебедева")       # writes in CHAT only
        done = self.out("render", "--date", "2026-03-10", "--for", 9001, "--comment", "Склад и релиз.")
        text = Path(done["digest"]).read_text(encoding="utf-8")
        self.assertEqual(done["chats"], [CHAT])
        self.assertTrue(done["digest"].endswith("2026-03-10.to-9001.md"))
        self.assertIn("Прислать смету по складу", text)
        for foreign in ("прайс", "остатки", "Продажи"):
            self.assertNotIn(foreign, text)
        self.assertIn("Свои пункты можно закрыть словами у меня в личке", text)
        self.run_tool("recipients", "add", 9999, "--name", "Посторонний")         # writes nowhere
        nobody = self.out("render", "--date", "2026-03-10", "--for", 9999)
        self.assertEqual((nobody["chats"], nobody["send"]), ([], False))
        self.assertNotIn("смету", Path(nobody["digest"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(self.out("recipients", "remove", 9999)), ["9001"])

    def test_recipient_digest_does_not_mark_the_day_as_delivered(self):
        self.out("collect", "--date", "2026-03-10")
        self.first_day()
        self.run_tool("recipients", "add", 9001, "--name", "Анна Лебедева")
        self.out("render", "--date", "2026-03-10", "--for", 9001)
        cfg = json.loads((self.store / "config.json").read_text(encoding="utf-8"))
        self.assertIn(CHAT, cfg["pending"])                                # only the owner's digest closes the day

    # ── one step: compose and send to the same address ───────────────────────────────────────────────────────────

    def test_each_digest_goes_only_to_its_own_address(self):
        self.two_chats()
        self.run_tool("chats", "add", OTHER, "--post", "on")
        self.run_tool("chats", "add", CHAT, "--post", "on")
        self.run_tool("recipients", "add", 9001, "--name", "Анна Лебедева")
        for target in (["--owner"], ["--chat", CHAT], ["--chat", OTHER], ["--for", 9001]):
            self.assertTrue(self.post(*target, "--date", "2026-03-10")["sent"])
        owner, team, sales, anna = self.sent()
        self.assertEqual([m["to"] for m in (owner, team, sales, anna)],
                         [["--person", "owner"], ["--chat", CHAT], ["--chat", OTHER], ["--person", "9001"]])
        self.assertIn("смету", owner["text"]); self.assertIn("прайс", owner["text"])     # the owner sees every chat
        self.assertIn("смету", team["text"]); self.assertNotIn("прайс", team["text"])
        self.assertIn("прайс", sales["text"]); self.assertNotIn("смету", sales["text"])
        self.assertIn("смету", anna["text"]); self.assertNotIn("прайс", anna["text"])    # she writes in the team chat only

    def test_post_has_no_way_to_name_another_address(self):
        self.two_chats()
        self.run_tool("chats", "add", OTHER, "--post", "on")
        for extra in (["--chat", OTHER, "--for", 9001], ["--chat", OTHER, "--owner"], ["--chat", OTHER, "--to", CHAT],
                      ["--chat", OTHER, "--person", 9001], ["--chat", OTHER, "--out", "/tmp/x.md"], []):
            self.assertNotEqual(self.run_tool("post", *extra, "--date", "2026-03-10", ok=False).returncode, 0, extra)
        self.assertEqual(self.sent(), [])

    def test_chat_not_turned_on_and_unknown_recipient_get_nothing(self):
        self.two_chats()
        self.assertIn("does not get its digest", self.run_tool("post", "--chat", CHAT, "--date", "2026-03-10", ok=False).stderr)
        self.assertIn("is not a recipient", self.run_tool("post", "--for", 9002, "--date", "2026-03-10", ok=False).stderr)
        self.assertIn("private chats are not collected", self.run_tool("post", "--chat", 9002, ok=False).stderr)
        self.run_tool("recipients", "add", 9999, "--name", "Посторонний")
        nobody = self.post("--for", 9999, "--date", "2026-03-10")
        self.assertEqual((nobody["sent"], nobody["reason"]), (False, "the person writes in none of the chats"))
        self.assertEqual(self.sent(), [])

    def test_quiet_day_is_not_sent_and_a_refusal_is_reported(self):
        self.assertEqual(self.post("--owner", "--date", "2026-03-10")["reason"], "nothing to tell today")
        self.assertEqual(self.sent(), [])
        self.first_day()
        refused = self.run_tool("post", "--owner", "--date", "2026-03-10", ok=False,
                                env={"FAKE_SEND_FAIL": "person_has_not_started_the_bot"})
        self.assertEqual(refused.returncode, 1)
        answer = json.loads(refused.stdout)
        self.assertEqual((answer["sent"], answer["reason"]), (False, "person_has_not_started_the_bot"))

    def test_long_digest_goes_as_a_file_with_a_short_text(self):
        self.run_tool("chats", "add", CHAT, "--post", "on")
        for n in range(40):
            self.add("--who", f"Человек {n}", "--who-id", 9100 + n, "--what", "подготовить раздел отчёта номер " + str(n) * 20, "--message", 300 + n,
                     "--date", "2026-03-10")
        env = self.fake_pdf('printf "%%PDF-1.7 fake" > "$2"')
        done = self.post("--chat", CHAT, "--date", "2026-03-10", "--comment", "Делили отчёт.", env=env)
        message = self.sent()[0]
        self.assertTrue(done["sent"] and message["file"].endswith(f"2026-03-10.{CHAT}.pdf"))
        self.assertLess(len(message["text"]), 400)
        self.assertIn("Делили отчёт.", message["text"])
        self.assertIn("⚪ Ещё 40 открытых — в PDF.", message["text"])
        without = self.post("--chat", CHAT, "--date", "2026-03-10")         # no vallis-pdf here: the whole text goes
        self.assertTrue(without["sent"])
        self.assertIsNone(self.sent()[1]["file"])
        self.assertIn("Человек 39", self.sent()[1]["text"])

    # ── one list per installation ────────────────────────────────────────────────────────────────────────────────

    def test_the_agent_does_not_choose_the_folder(self):
        elsewhere = self.tmp / "thread-folder"
        moved = {"VALLIS_COMMITMENTS_DIR": str(elsewhere), "XDG_DATA_HOME": str(elsewhere), "HOME": str(elsewhere)}
        self.run_tool("add", "--chat", CHAT, "--who", "Борис Орлов", "--who-id", 9002, "--what", "прислать смету",
                      "--message", 102, env=moved)
        self.assertFalse(elsewhere.exists())
        self.assertTrue((self.store / "ledger.json").is_file())             # the installation's folder, by the plugin
        self.assertEqual(len(self.out("list", "--json")), 1)                # the same list for every conversation
        help_text = self.run_tool("--help").stdout
        self.assertIn("no\nsetting or variable that moves it", help_text)

    def test_without_the_plugin_the_command_says_so(self):
        (self.bin / "bb").write_text("#!/bin/sh\necho 'unknown command commitments' >&2\nexit 2\n")
        done = self.run_tool("list", ok=False)
        self.assertEqual(done.returncode, 2)
        self.assertIn("unknown command commitments", done.stderr)
        self.assertIn("vallis-commitments collect", self.run_tool("guide").stdout)   # the guide and the help need no plugin

    def test_the_agents_command_and_the_plugin_run_one_file(self):
        # An older copy on the PATH (the installer put it there once; a plugin update does not touch it) shows the
        # guide and the help of the plugin's own copy: the agent and the plugin read the same words.
        old = self.tmp / "old-vallis-commitments"
        old.write_text(TOOL.read_text(encoding="utf-8").replace('GUIDE = """The daily run:', 'GUIDE = """OLD COPY. The daily run:'),
                       encoding="utf-8")
        run = lambda *a: subprocess.run([sys.executable, str(old), *a], capture_output=True, text=True, env=self.env)
        self.assertIn("OLD COPY", subprocess.run([sys.executable, str(old), "guide"], capture_output=True, text=True,
                                                 env={**self.env, "VALLIS_COMMITMENTS_HOME": str(self.store)}).stdout)
        guide = run("guide")
        self.assertEqual(guide.returncode, 0, guide.stderr)
        self.assertNotIn("OLD COPY", guide.stdout)
        self.assertEqual(guide.stdout, self.run_tool("guide").stdout)
        self.assertNotIn("OLD COPY", run("--help").stdout)
        self.assertEqual(json.loads(run("list", "--json").stdout), self.out("list", "--json"))

    def test_unwritable_folder_is_said_in_words_not_worked_around(self):
        blocked = self.tmp / "blocked"
        blocked.mkdir()
        (blocked / "local").write_text("not a folder")
        done = self.run_tool("chats", "add", CHAT, ok=False, env={"FAKE_INSTALLATION": str(blocked)})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("do not keep it anywhere else", done.stderr)

    def test_english_digest(self):
        self.run_tool("set", "--language", "en")
        self.first_day()
        text = self.digest("--date", "2026-03-10")
        self.assertIn("**Commitments · 10 March**", text)
        self.assertIn("**1. Прислать смету по складу**\nБорис Орлов · → Анна Лебедева · due 12.03 ·", text)   # no declension in English


if __name__ == "__main__":
    unittest.main()
