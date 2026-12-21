"""С136: what the agent can do, for its introduction in a chat.

The platform's own abilities are described in the module list (tools.yml, field `capabilities` of the line that gives
them): a module installed here — its abilities are in the list. The employee's own abilities (its tracker, its
analytics) are in the organization repository, employees/<name>/capabilities.yml. The installer writes them together
into the employee's presentation folder: capabilities.json, which the bridge reads when it introduces the agent, and the
«Что я умею» PDF made from it (what-i-can-auto.pdf). Both are installation files, kept out of git.

One ability (capabilities.yml has them under `capabilities:`):
    - id: commitments
      title: Контроль договорённостей
      text: записываю, кто что пообещал и к какому сроку, напоминаю и присылаю сводку открытых дел
      example: «следи за обещаниями в этом чате»
      chats: [internal, insiders, chat]   # the chat's data access values where it is offered; absent — everywhere
      on_request: true                    # switched on by a request in the chat
An employee line with the id of a module line replaces it; `hidden: true` removes it. `name` and `about` at the top of
capabilities.yml say how the agent names itself («Я **Ника** — ИИ-помощница отдела»); without them — the passport's
`name` and `position`.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

CHATS = ("internal", "insiders", "chat")
FIELDS = {"id", "title", "text", "example", "chats", "on_request", "hidden"}
OWN_FILE = "capabilities.yml"
OUT_FILE = "capabilities.json"
PDF_FILE = "what-i-can-auto.pdf"
CHAT_TITLES = {"internal": "«Только свои»", "insiders": "«Есть внешние: своим — всё»",
               "chat": "«Есть внешние: только этот чат»"}
LIMITS = {"title": 80, "text": 400, "example": 200}


def _line(item, where, problems):
    """One ability as the bridge reads it, or None with a problem said."""
    if not isinstance(item, dict):
        problems.append(f"{where}: an ability is a mapping with id and title")
        return None
    for key in sorted(set(item) - FIELDS):
        problems.append(f"{where} {item.get('id', '?')}.{key}: unknown field, not used")
    ident, title = str(item.get("id") or "").strip(), str(item.get("title") or "").strip()
    if not ident or (not title and not item.get("hidden")):
        problems.append(f"{where}: an ability needs id and title")
        return None
    chats = item.get("chats")
    chats = list(CHATS) if chats is None else [str(c) for c in (chats if isinstance(chats, list) else [chats])]
    wrong = [c for c in chats if c not in CHATS]
    if wrong:
        problems.append(f"{where} {ident}.chats: {', '.join(wrong)} — one of {', '.join(CHATS)}")
        chats = [c for c in chats if c in CHATS]
    line = {"id": ident, "title": title, "chats": chats, "on_request": item.get("on_request") is True}
    for key in ("text", "example"):
        if item.get(key):
            line[key] = " ".join(str(item[key]).split())
    for key, limit in LIMITS.items():
        if len(line.get(key, "")) > limit:
            problems.append(f"{where} {ident}.{key}: longer than {limit} characters, cut")
            line[key] = line[key][:limit]
    if item.get("hidden"):
        line["hidden"] = True
    return line


def _own(folder, load_yaml):
    path = Path(folder) / OWN_FILE
    data = load_yaml(path) if path.is_file() else None
    return data if isinstance(data, dict) else ({} if data is None else {"capabilities": None})


def heading(folder, passport, load_yaml):
    """How the agent names itself: capabilities.yml name/about, else the passport's name/position."""
    own = _own(folder, load_yaml)
    name = str(own.get("name") or (passport or {}).get("name") or "").strip()
    about = str(own.get("about") or (passport or {}).get("position") or "").strip()
    return name[:60], about[:200]


def collect(registry, decisions, folder, load_yaml):
    """The abilities of this installation: the employee's own first, then those of the installed modules.
    registry — tools.yml lines; decisions — tools.select (name → (selected, level, reason)); folder — the employee's."""
    problems, own = [], []
    if (Path(folder) / OWN_FILE).is_file():
        data = _own(folder, load_yaml)
        for key in sorted(set(data) - {"name", "about", "capabilities"}):
            problems.append(f"{OWN_FILE} {key}: unknown field, not used")
        items = data.get("capabilities")
        if not isinstance(items, list):
            problems.append(f"{OWN_FILE}: capabilities: with a list of abilities")
            items = []
        own = [line for line in (_line(i, OWN_FILE, problems) for i in items) if line]
    platform = []
    for name, tool in registry.items():
        if not (decisions.get(name) or (False,))[0]:
            continue
        for item in tool.get("capabilities") or []:
            line = _line(item, f"tools.yml {name}", problems)
            if line:
                platform.append(line)
    replaced = {line["id"] for line in own}
    lines, seen = [], set()
    for line in own + [p for p in platform if p["id"] not in replaced]:
        if line["id"] in seen:
            problems.append(f"ability {line['id']}: named twice, the first one is used")
            continue
        seen.add(line["id"])
        if not line.get("hidden"):
            lines.append(line)
    return lines, problems


def _sentence(text):
    text = text.strip().rstrip(".")
    return text[:1].upper() + text[1:] + "." if text else ""


def markdown(name, about, lines):
    """The «Что я умею» PDF text: each ability, what it is, an example and in which chats it is offered."""
    head = f"# {name}" if name else "# Что я умею"
    parts = [head, "", _sentence(about), "", "## Что я умею", ""]
    for line in lines:
        where = ("везде" if len(line["chats"]) == len(CHATS)
                 else "в чатах " + ", ".join(CHAT_TITLES[c] for c in line["chats"]))
        parts.append(f"### {line['title']}" + (" (включается по просьбе)" if line["on_request"] else ""))
        parts.append("")
        if line.get("text"):
            parts += [_sentence(line["text"]), ""]
        if line.get("example"):
            parts += [f"Например: {line['example']}", ""]
        parts += [f"Где: {where}.", ""]
    return "\n".join(parts).replace("\n\n\n", "\n\n").strip() + "\n"


def pdf_command():
    return shutil.which("vallis-pdf") or next((p for p in ("/usr/local/bin/vallis-pdf",) if os.access(p, os.X_OK)), None)


def write(presentation, name, about, lines, run=subprocess.run):
    """capabilities.json and the PDF into the presentation folder. Returns one readiness line."""
    folder = Path(presentation)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / OUT_FILE
    if not lines:
        target.unlink(missing_ok=True)
        (folder / PDF_FILE).unlink(missing_ok=True)
        return "Возможности агента: не описаны — в представлении агент скажет о себе своими словами."
    data = {"name": name, "about": about,
            "capabilities": [{k: v for k, v in line.items() if k != "hidden"} for line in lines]}
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    note = f"Возможности агента: {len(lines)} в {target}"
    command = pdf_command()
    if not command:
        return note + "; PDF «Что я умею» не собран — нет vallis-pdf."
    text = folder / "what-i-can-auto.md"
    text.write_text(markdown(name, about, lines), encoding="utf-8")
    try:
        done = run([command, str(text), str(folder / PDF_FILE)], capture_output=True, text=True, timeout=300)
        failed = done.returncode or not (folder / PDF_FILE).is_file()
    except (OSError, subprocess.TimeoutExpired) as error:
        failed, done = True, error
    finally:
        text.unlink(missing_ok=True)
    if failed:
        return note + "; PDF «Что я умею» не собран — vallis-pdf не справился."
    return note + "; PDF «Что я умею» собран."
