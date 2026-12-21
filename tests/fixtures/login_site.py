#!/usr/bin/env python3
"""A tiny local site for checking an agent's own browser (С133): register, sign in, personal page, and
«log everyone out» on the site's side. No external services, data only in memory.

  python3 -I login_site.py [--port 18133]        — serve on 127.0.0.1
  POST /admin/logout-all                          — the site drops every session (from the same machine)
  GET /about                                      — blocks that only a script makes clickable (no button, no link)

The session cookie has no expiry (a browser-session cookie): the hardest case for keeping a sign-in.
"""
import argparse
import hashlib
import html
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

USERS = {}      # email -> (salt, hash, name)
SESSIONS = {}   # token -> email


def page(title, body):
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
            f"<body><h1>{html.escape(title)}</h1>{body}</body></html>").encode()


def digest(salt, password):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 50_000)


class Site(BaseHTTPRequestHandler):
    def user(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "sid" and value in SESSIONS:
                return SESSIONS[value]
        return None

    def reply(self, status, body, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, where, headers=()):
        self.reply(303, b"", [("Location", where), *headers])

    def form(self):
        size = min(int(self.headers.get("Content-Length") or 0), 10_000)
        return {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode()).items()}

    def do_GET(self):
        who = self.user()
        if self.path in ("/", "/account"):
            if not who:
                return self.redirect("/login")
            name = html.escape(USERS[who][2])
            return self.reply(200, page("Личный кабинет", f"<p id='who'>Вы вошли как {html.escape(who)} ({name})</p>"
                                        "<form method='post' action='/logout'><button>Выйти</button></form>"))
        if self.path == "/about":
            # like a profile block «Обо мне»: a div with a handler added by a script, the pointer cursor and upper case
            # by CSS; a span with onclick; nothing here is a button or a link
            return self.reply(200, page("Профиль", "<div id='about' style='cursor:pointer;text-transform:uppercase'>"
                                        "<span>Рассказать о себе</span></div>"
                                        "<div style='cursor:pointer'><p>Длинный текст карточки профиля, который не помещается в одну строку списка элементов снимка</p>"
                                        "<span id='more'>Подробнее</span></div>"
                                        "<span onclick=\"document.getElementById('out').textContent='Второй блок открыт'\">"
                                        "Изменить фото</span><p id='out'></p>"
                                        "<script>document.getElementById('about').addEventListener('click', () => {"
                                        "document.getElementById('out').textContent = 'Форма «О себе» открыта'; });"
                                        "document.getElementById('more').addEventListener('click', () => {"
                                        "document.getElementById('out').textContent = 'Внутренняя кнопка'; });</script>"))
        if self.path == "/login":
            return self.reply(200, page("Вход", "<form method='post' action='/login'>"
                                        "<label>Почта <input type='email' name='email' autocomplete='username'></label>"
                                        "<label>Пароль <input type='password' name='password' autocomplete='current-password'></label>"
                                        "<button type='submit'>Войти</button></form><a href='/register'>Регистрация</a>"))
        if self.path == "/register":
            return self.reply(200, page("Регистрация", "<form method='post' action='/register'>"
                                        "<label>Имя <input name='name'></label>"
                                        "<label>Почта <input type='email' name='email'></label>"
                                        "<label>Пароль <input type='password' name='password' autocomplete='new-password'></label>"
                                        "<button type='submit'>Зарегистрироваться</button></form>"))
        self.reply(404, page("Нет такой страницы", ""))

    def do_POST(self):
        f = self.form()
        if self.path == "/register":
            email, password = f.get("email", "").strip().lower(), f.get("password", "")
            if not email or len(password) < 8 or email in USERS:
                return self.reply(400, page("Регистрация не прошла", "<p>Почта занята или пароль короче 8 знаков</p>"
                                            "<a href='/register'>Назад</a>"))
            salt = secrets.token_bytes(16)
            USERS[email] = (salt, digest(salt, password), f.get("name", "").strip() or email)
            return self.redirect("/login")
        if self.path == "/login":
            email, password = f.get("email", "").strip().lower(), f.get("password", "")
            known = USERS.get(email)
            if not known or not secrets.compare_digest(known[1], digest(known[0], password)):
                return self.reply(401, page("Вход", "<p>Неверная почта или пароль</p><a href='/login'>Ещё раз</a>"))
            token = secrets.token_urlsafe(24)
            SESSIONS[token] = email
            return self.redirect("/account", [("Set-Cookie", f"sid={token}; Path=/; HttpOnly; SameSite=Lax")])
        if self.path == "/logout":
            who = self.user()
            for token in [t for t, e in SESSIONS.items() if e == who]:
                SESSIONS.pop(token)
            return self.redirect("/login", [("Set-Cookie", "sid=; Path=/; Max-Age=0")])
        if self.path == "/admin/logout-all" and self.client_address[0] == "127.0.0.1":
            count = len(SESSIONS)
            SESSIONS.clear()
            return self.reply(200, f"dropped {count}\n".encode())
        self.reply(404, page("Нет такой страницы", ""))

    def log_message(self, fmt, *args):  # no form data or cookies in any log
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18133)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Site).serve_forever()


if __name__ == "__main__":
    main()
