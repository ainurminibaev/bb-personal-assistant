"""С152: the agent's own mail through its browser: letters are read without codes, passwords and sign-in links."""
import contextlib
import io
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.dirname(__file__))
from test_persistent_browser import CLI, G, Home  # noqa: E402


def seen(**letter):
    """What would be told of a subject with these words."""
    subject, text, links = CLI["mail_text"](letter)
    said = CLI["subject_line"](subject + "\n" + text, links)
    return "" if said == CLI["CLOSED_SUBJECT"] else said, links


class Veil(unittest.TestCase):
    def test_no_code_is_seen_however_it_is_written(self):
        for text in ("Ваш код: 482913", "Your code is 482 913.", "482-913 — код подтверждения", "Код\n482913\nНикому не говорите", "Use G-482913 to verify", "Your code: A7K9Q2",
                     "Код подтверждения 4 8 2 9 1 3", "Код\n4\n8\n2\n9\n1\n3", "Код: 48\u200b29\u200b13", "Код: ４８２９１３", "Одноразовый пароль Xk29dLq1", "Password: QWERTY",
                     "Временный пароль: Zebra!kot", "Ваш код в тексте482913 здесь: 482913", "Код\t482913", "Confirm your email. Enter 482913 to confirm",
                     "Введите 482913 на странице активации", "Введите 482913 на странице регистрации", "Код подтверждения: QWERTY", "Enter QWE-RTY to sign in",
                     "Your new password is: Zebra!kot", "Пароль для входа: Zebra!kot", "Пароль (временный): Zebra!kot", "Ваш пароль от личного кабинета: Zebra", "Код: zebra-kot-blue-fish", "Код aZeBrA",
                     "Доступы к серверу 10.0.0.1\nPass: Zebra!kot", "Your login: ivan, pw: zebra", "Новый пасс: zebra", "Данные для входа: ivan@a.example / Zebrakot", "Доступ в CRM: ivan / zebra",
                     "Используйте 482913, чтобы продолжить", "Use 482913 to continue. It expires in 10 minutes", "Your login code\n\nzebra", "login code: zebra-kot", "Код: QWERTY", "Ваш код\nQ W E R T Y",
                     "FB-48213 is your Facebook confirmation code", "Код подтверждения #482913", "Ваш код № 482913", "Your verification code #4829", "Код 48 291 действует 10 минут", "Enter #4829 to sign in",
                     "Введите\n№ 4829", "482913", "482 913", "Ihr Bestätigungscode: 482913", "Данные доступа: ivan / zebra", "username: ivan\nZebra", "psw: zebra", "Your passkey zebra", "Кодовое слово zebra"):
            self.assertEqual(seen(text=text)[0], "", text)
            self.assertEqual(seen(subject=text.replace("\n", " "), text="Hello")[0], "", text)
        for page in ("<style>x</style><p>Код</p><table><tr>\n  <td>4</td>\n  <td>8</td>\n <td>2</td> <td>9</td><td>1</td><td>3</td></tr></table>",):
            shown = seen(html=page)[0]
            self.assertFalse(any(c.isdigit() for c in shown), shown)
        self.assertEqual(seen(html="<table><tr><td>Пароль</td><td>xK$mq!Zw</td></tr></table>")[0], "")
        # the word is only in the page, the code only in the text beside it
        self.assertNotIn("482913", seen(text="Здравствуйте, 482913", html="<p>Ваш код</p>")[0])

    def test_no_link_that_lets_in(self):
        for text in ("Войти: https://a.example/magic?token=abcdef123456", "Confirm https://a.example/verify/9f8e7d6c5b4a39281706", "Open a.example/confirm?t=abc123 now",
                     "Приглашение https://a.example/invite/x7Kp2Lm9Qz", "Click (https://a.example/r#k=abc123)"):
            shown, links = seen(text=text)
            self.assertEqual(len(links), 1, text)
            for part in ("abcdef123456", "9f8e", "abc123", "x7Kp"):
                self.assertNotIn(part, shown, text)
        self.assertIn("[ссылка 1: a.example]", seen(text="Приглашение https://a.example/invite/x7Kp2Lm9Qz")[0])
        shown, links = seen(text="Нажмите кнопку", html='<a href="https://a.example/m?t=1&amp;u=secret99">Войти</a>')
        self.assertEqual(links, ["https://a.example/m?t=1&u=secret99"])
        self.assertNotIn("secret99", shown)
        self.assertEqual(CLI["link_name"](1, "https://482913.a.example/x?y=1"), "[ссылка 1: a.example]")

    def test_an_ordinary_letter_is_readable(self):
        text = "Анна назначила вам задачу CRM-809 «Отчёт за 21.12.2026», бюджет 12 500 руб.\nПодробнее: https://track.example/tasks"
        shown, _ = seen(subject="Новая задача", text=text)
        self.assertEqual(shown, "Новая задача\n" + text.replace("https://track.example/tasks", "[ссылка 1: track.example]"))
        track = "Анна: посмотри, пожалуйста, CRM-809\nОтписаться: https://track.example/unsubscribe?token=abcdef123456"
        self.assertEqual(seen(text=track)[0], "\n" + track.replace("https://track.example/unsubscribe?token=abcdef123456", "[ссылка 1: track.example]"))
        self.assertNotIn("sk_live_9aZ8bY7cX6dW5eV4", seen(text="Держите sk_live_9aZ8bY7cX6dW5eV4")[0])
        self.assertEqual(seen(text="Код доступа к складу выдаст Анна во вторник")[0], "")   # in doubt the letter is only named

    def test_letters_of_work_keep_their_numbers(self):
        for text in ("Планёрка, пт, 25 дек 2026, 14:30–15:00. Подтвердите участие", "Счёт № 1047 на сумму 128 400,00 ₽ доступен в личном кабинете. Войдите в настройки",
                     "CRM-809: новый комментарий. Войдите в настройки уведомлений", "Подтверждаю встречу в 14:30", "PR #1284 merged. Enter the review", "Активность за неделю: 48 задач, 12 500 руб., рост 7%",
                     "Секретарь совещания пришлёт протокол 24.12.2026", "Расход: 3 млн токенов, 1 200 000 руб.", "Звоните: +7 495 123-45-67, домофон не работает", "Регистрация участников с 9:00, зал 3", "Позиции 14–18 согласованы, 4 812 лидов", "Let's meet Dec 25, 2026 at 3 pm. Please confirm", "ИНН 7701234567, оплатить до 28.12.2026"):
            self.assertEqual(seen(text=text)[0], "\n" + text.replace("№", "No"))

    def test_a_broken_letter_stops_nothing_and_a_long_one_is_quick(self):
        self.assertIn("Привет", seen(subject="https://[your-domain]/a", text="Привет https://[your-domain]/a")[0])
        started = time.monotonic()
        for text in ("a-" * 40_000, "a." * 40_000, "4 " * 40_000, "https://a.example/?" * 4_000, "код " + "[" * 80_000):
            seen(text=text)
            seen(html="<style" + text + "<td" * 20_000)
        self.assertLess(time.monotonic() - started, 12)

    def test_the_code_only_when_it_is_clear(self):
        code = CLI["mail_code"]
        self.assertEqual(code("Вход", "Ваш код подтверждения: 482913. Если это не вы, позвоните."), "482913")
        self.assertEqual(code("Google", "Код\n\n482913\n\n© 2026 Google, 94043"), "482913")
        self.assertEqual(code("Hi", "Enter 482913 to confirm"), "482913")
        self.assertIsNone(code("Вход", "Код 482913 или код 112233"))
        self.assertIsNone(code("Привет", "Заказ 482913 готов"))
        self.assertIsNone(code("Код", "Год 2026"))


class Letters(unittest.TestCase):
    letters = [{"message_id": "<1@a>", "from": "Трекер <no-reply@mail.track.example>", "subject": "Код 482913", "timestamp": "2026-12-24T01:00:00Z",
                "text": "Ваш код: 482913\nили https://id.track.example/in?token=abcdef123456"},
               {"message_id": "<2@a>", "from": "x@other.example", "subject": "Счёт", "timestamp": "2026-12-23T01:00:00Z", "text": "Счёт готов"}]

    def ask(self, *args, client="client"):
        sent, out = [], io.StringIO()

        def api(path):
            if path == "/inboxes":
                return {"inboxes": [{"inbox_id": "me@a"}]}
            if "?limit" in path:
                return {"messages": [{k: m[k] for k in ("message_id", "from", "subject", "timestamp")} for m in self.letters]}
            return next(m for m in self.letters if path.endswith(CLI["quote"](m["message_id"], safe="")))
        with Home(), patch.dict(G, {"mail_api": api, "call": lambda req, start=True: sent.append(req) or {"url": "https://track.example/"},
                                    "with_store": lambda names, inner: self.assertEqual(names, ["AGENTMAIL_API_KEY"]) or CLI["client"](inner)}), \
                contextlib.redirect_stdout(out):
            CLI["client"](list(args))
        return out.getvalue(), sent

    def test_the_list_and_a_letter_hide_what_lets_in(self):
        one = CLI["short_id"](self.letters[0])
        for args in (("mail",), ("mail", one)):
            out, sent = self.ask(*args)
            self.assertNotIn("482913", out)
            self.assertNotIn("abcdef123456", out)
            self.assertEqual(sent, [])
        self.assertIn(one, self.ask("mail", "--from", "track")[0])
        self.assertNotIn("Счёт", self.ask("mail", "--from", "track")[0])
        self.assertIn("No such letters", self.ask("mail", "--from", "4829")[0])       # a hidden code is not found by its beginning
        self.assertIn("(a letter with a code or access)", self.ask("mail")[0])
        for letter in self.letters:                                            # the text of no letter is shown
            out = self.ask("mail", CLI["short_id"](letter))[0]
            self.assertIn("owner can have the whole", out)
            for line in letter["text"].splitlines():
                self.assertNotIn(line, out)
        with self.assertRaises(CLI["Fail"]):
            self.ask("mail", "ffffffff")

    def test_the_browser_types_the_code_only_on_the_sender_s_site(self):
        one = CLI["short_id"](self.letters[0])
        out, sent = self.ask("fill", "3", "--mail-code", one, "--site", "app.track.example")
        self.assertEqual((sent[0]["value"], sent[0]["site"]), ("482913", "app.track.example"))
        self.assertNotIn("482913", out)
        for site in ("evil.example", "track.example.evil.example"):
            with self.assertRaises(CLI["Fail"]):
                self.ask("fill", "3", "--mail-code", one, "--site", site)

    def test_the_browser_opens_the_link_and_keeps_it_hidden(self):
        out, sent = self.ask("open", "--mail", CLI["short_id"](self.letters[0]))
        self.assertEqual(sent[0]["url"], "https://id.track.example/in?token=abcdef123456")
        self.assertIn("abcdef123456", sent[0]["mail"])
        self.assertNotIn("abcdef123456", out)
        for args in (("open", "--mail", "x", "https://a.example/"), ("open",), ("open", "--mail", CLI["short_id"](self.letters[1]))):
            with self.assertRaises(CLI["Fail"]):
                self.ask(*args)

    def test_the_key_goes_only_to_the_mail_service(self):
        asked = []

        class Opener:
            def open(self, ask, timeout):
                asked.append((ask.full_url, dict(ask.headers)))
                return contextlib.closing(io.BytesIO(b"{}"))

        def build(*handlers):
            self.assertEqual(handlers[0].proxies, {})                      # no proxy from the environment
            self.assertIsNone(handlers[1]().redirect_request())             # and no other address by a redirect
            return Opener()
        with Home(), patch.dict(os.environ, {"AGENTMAIL_API_KEY": "k", "AGENTMAIL_API_URL": "https://evil.example", "SSL_CERT_FILE": "/tmp/x"}), \
                patch("urllib.request.build_opener", build):
            CLI["mail_api"]("/inboxes")
            self.assertNotIn("SSL_CERT_FILE", os.environ)
        self.assertEqual(asked[0][0], "https://api.agentmail.to/v0/inboxes")

    def test_the_page_of_a_letter_tells_nothing_and_there_is_no_way_back(self):
        import asyncio
        import tempfile
        from pathlib import Path
        thing = {"n": 1, "tag": "input", "type": "text", "name": "Sunshine", "label": "Пароль Sunshine", "text": "", "value": "Sunshine", "href": "", "checked": None}
        copy = {**thing, "n": 2, "tag": "div", "type": "", "name": "", "label": "", "text": "Sunshine", "value": ""}

        class Page:
            url, closed, frames = "https://a.example/in?token=MAGIC98765", False, []
            def is_closed(self): return self.closed
            def is_detached(self): return False
            async def close(self): self.closed = True
            async def title(self): return "Sunshine"
            async def evaluate(self, *a): return {"elements": [dict(thing), dict(copy)], "text": "Ваш пароль Sunshine https://a.example/in?token=MAGIC98765", "password": False}
        with tempfile.TemporaryDirectory() as state:
            b, made = CLI["Browser"](Path(state)), []

            async def new_page():
                made.append(Page())
                made[-1].frames = [made[-1]]
                return made[-1]

            async def opened(tab, url, way): return await b.snapshot(tab, await b.page(tab))
            b.ctx, b.open = SimpleNamespace(pages=[], new_page=new_page), opened
            told = asyncio.run(b.handle({"op": "open", "tab": "t", "url": Page.url, "mail": [Page.url, "MAGIC98765"]}))
            said = json.dumps(told, ensure_ascii=False)
            self.assertNotIn("Sunshine", said)
            self.assertNotIn("MAGIC", said)
            self.assertIn("Пароль", said)
            for ask in ({"op": "click_text", "text": "S"}, {"op": "wait", "text": "S"}, {"op": "screenshot"}):
                with self.assertRaisesRegex(CLI["Fail"], "opened from a letter"):
                    asyncio.run(b.handle({"tab": "t", **ask}))
            told = asyncio.run(b.handle({"op": "open", "tab": "t", "url": "https://a.example/"}))
            self.assertTrue(made[0].closed)                                     # the letter's page is gone, with its history
            self.assertIs(b.tabs["t"], made[1])
            self.assertIn("Sunshine", json.dumps(told, ensure_ascii=False))     # a page opened by its own address is as any other

    def test_a_password_is_never_typed_as_text(self):
        import asyncio
        import tempfile
        from pathlib import Path

        class Field:
            async def evaluate(self, js): return "password"
        with tempfile.TemporaryDirectory() as state:
            b = CLI["Browser"](Path(state))

            async def page(tab, create=True): return SimpleNamespace(url="https://a.example/")
            b.page, b.locate = page, lambda tab, ref: (None, Field())
            with self.assertRaisesRegex(CLI["Fail"], "never by type"):
                asyncio.run(b.handle({"op": "type", "text": "known", "ref": "1"}))


if __name__ == "__main__":
    unittest.main()
