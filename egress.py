"""Network exit by country (С132): an optional setting of one installation.

The installation knows the country it works from and may name a fallback exit to the Internet with an address of
another country — the organization's own server or proxy. vallis-web and vallis-browser open a site directly; when
the site does not let this server in (an HTTP refusal, a block or captcha page, a dropped connection), they retry
through the exit and say so in their output. Without the setting everything works as before.

The setting is a file of the installation's account, ~/.config/vallis/egress.json:

    {"country": "DE", "exit": {"proxy": "socks5://127.0.0.1:1080", "country": "RU", "name": "office"}}

`exit` is optional: without it the tools only say honestly that a site did not let them in. The proxy is a SOCKS5
or HTTP address without credentials (Chromium cannot pass them; secrets do not belong in this file). How the exit is
reached — an SSH tunnel to the organization's server, a proxy — is the organization's own setup (docs/egress.md).

    tools.py egress                                  — the setting and whether the exit answers
    tools.py egress --country DE [--exit-proxy URL --exit-country RU --exit-name NAME]
    tools.py egress --off                            — remove the setting: everything as before
In an organization: `egress:` with the same fields in organization.yml (all employees) or employee.yml (one).
"""
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

COUNTRY = re.compile(r"^[A-Z]{2}$")
PROXY = re.compile(r"^(?:socks5|http)://[A-Za-z0-9.-]+:[0-9]{1,5}/?$")  # the same form the tools accept


def path(home):
    return Path(home) / ".config" / "vallis" / "egress.json"


def validate(settings):
    """The setting cleaned to its known fields, and the problems found (an empty list when it is usable)."""
    problems = []
    if not isinstance(settings, dict):
        return None, ["egress: a mapping with country and, optionally, exit"]
    clean = {}
    country = str(settings.get("country") or "").upper()
    if not COUNTRY.match(country):
        problems.append("egress country: the installation's country as two letters, for example RU or DE")
    clean["country"] = country
    for key in sorted(set(settings) - {"country", "exit"}):
        problems.append(f"egress {key}: unknown field")
    exit_ = settings.get("exit")
    if exit_ is not None:
        if not isinstance(exit_, dict):
            return clean, problems + ["egress exit: a mapping with proxy, country and name"]
        proxy = str(exit_.get("proxy") or "")
        if not PROXY.match(proxy) or not 0 < int(proxy.rstrip("/").rsplit(":", 1)[1]) < 65536:
            problems.append("egress exit proxy: socks5://HOST:PORT or http://HOST:PORT, without credentials")
        exit_country = str(exit_.get("country") or "").upper()
        if not COUNTRY.match(exit_country):
            problems.append("egress exit country: two letters, for example RU")
        elif exit_country == country:
            problems.append("egress exit country: the same as the installation's country — the exit would not help")
        name = str(exit_.get("name") or "").strip()
        if not name or len(name) > 40 or any(c in name for c in "\n\r\"'"):
            problems.append("egress exit name: a short name people know, for example the server's name")
        for key in sorted(set(exit_) - {"proxy", "country", "name"}):
            problems.append(f"egress exit {key}: unknown field")
        clean["exit"] = {"proxy": proxy, "country": exit_country, "name": name}
    return clean, problems


def read(home):
    """The installation's setting, or None when there is none (the default: everything as before)."""
    try:
        return json.loads(path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ValueError(f"{path(home)} is not valid JSON ({error}); set it again or remove it with --off") from None


def write(home, settings, give=None):
    clean, problems = validate(settings)
    if problems:
        raise ValueError("; ".join(problems))
    target = path(home)
    created = [p for p in (target.parent.parent, target.parent) if not p.exists()]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(clean, out, ensure_ascii=False)
        out.write("\n")
    os.replace(tmp, target)
    if give:
        for folder in created[:1] or [target.parent]:  # a folder made here belongs to the account, with its file
            give(folder)
    return clean


def remove(home):
    try:
        path(home).unlink()
        return True
    except FileNotFoundError:
        return False


def check_exit(proxy, timeout=5):
    """Whether the exit answers: a SOCKS5 greeting or a TCP connection to an HTTP proxy. (ok, detail)"""
    u = urlsplit(proxy)
    try:
        with socket.create_connection((u.hostname, u.port), timeout=timeout) as s:
            if u.scheme.startswith("socks5"):
                s.settimeout(timeout)
                s.sendall(b"\x05\x01\x00")
                if s.recv(2) != b"\x05\x00":
                    return False, "answers, but not as a SOCKS5 proxy without a password"
    except OSError as error:
        return False, f"does not answer ({error.__class__.__name__})"
    return True, "answers"


def describe(settings, check=check_exit):
    if settings is None:
        return ["Network exit by country: off (sites are opened from this server's address only)."]
    clean, problems = validate(settings)
    if clean is None:
        return ["Network exit by country: the setting is broken — " + "; ".join(problems)]
    lines = [f"Installation country: {clean.get('country') or '?'}."]
    exit_ = clean.get("exit")
    if exit_:
        ok, detail = check(exit_["proxy"]) if not problems else (False, "not checked")
        lines.append(f"Fallback exit: {exit_['name']} ({exit_['country']}), {exit_['proxy']} — {detail}.")
    else:
        lines.append("Fallback exit: none — a site that refuses this server is reported as not letting it in.")
    lines += [f"Problem: {p}" for p in problems]
    return lines


def described(description, employee):
    """The organization's setting for one employee: employee.yml egress wins over organization.yml egress."""
    for source in (employee or {}, description or {}):
        if "egress" in source:
            return source["egress"]
    return None
