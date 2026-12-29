"""С177: values of keys and passwords in a text that every conversation gets — the lines where something looks like one.

A value is known by its own look (a private key, a webhook address, a token of a known kind) or by the word before it: «пароль», «ключ»,
token… and then a sign, a table cell or, for a password, just a space. The name of a key, a variable, a path, a task or a version is no value.
Known limit: a value of letters only is not told from a word."""
import re

import rules_update

LOOKS = (re.compile(rules_update.SECRETS.pattern.decode()),
         re.compile(r"https?://\S{1,300}[?&](?:auth|sig|signature|code)=(?=[^\s&]*\d)[A-Za-z0-9_-]{8,}"), re.compile(r"https?://[^\s/]+/rest/\d+/[A-Za-z0-9]{8,}"), re.compile(r"://[^\s/:@<>{}$\[]+:[^\s/@<>{}$]{4,}@"),
         re.compile(r"\beyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{10,}|\bxox[abprs]-[A-Za-z0-9-]{12,}|\bAIza[A-Za-z0-9_-]{30,}|\bGOCSPX-[A-Za-z0-9_-]{16,}"))
PASSWORD = r"(?:(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{0,40}passw(?:or)?d|(?<![A-Za-z0-9])(?:[A-Za-z0-9]{1,20}_){0,3}pass|(?<!\w)парол(?:ь|я|и|ю|ем|ей|ями|ях|ям))"
KEY = (r"(?:(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{0,40}(?:token|secret|api[ _-]?key|_key)|(?<!\w)(?:токен|секрет|ключ)(?:а|у|е|ом|ем|ы|и|ов|ей|ами|ам|ах)?"
       r"|(?<!\w)(?:bearer|authorization))")
MARKS = "`*\"'«»“”„’‘"
SIGN = rf"[{MARKS}]*(?:[ \t]+[(]?[\w-]{{1,20}}[)]?){{0,3}}[{MARKS}]*[ \t]*(?:[:=|→]|->|[—–-](?=[ \t]))[ \t]*"
AFTER_SIGN = re.compile(rf"(?i)(?P<password>{PASSWORD})(?!\w){SIGN}(?P<rest>[^\n]{{0,200}})|(?P<key>{KEY})(?!\w){SIGN}(?P<other>[^\n]{{0,200}})")
AFTER_SPACE = re.compile(rf"(?i)(?:(?P<password>{PASSWORD}|bearer)|{KEY})(?!\w)[{MARKS}]*[ \t]+(?P<rest>\S{{1,200}})")
WORDS = re.compile(rf"(?i)(?:(?P<password>{PASSWORD})|{KEY})(?!\w)")
SPLIT = re.compile(rf"[\s{MARKS}<>()\[\],;…]+")
NO_VALUE = re.compile(
    r"[A-Z0-9]*_[A-Z0-9_]*"                                       # NAME_OF_A_VARIABLE
    r"|[~.{<].*|\$[A-Z_{(].*|--?[a-z].*|/[\w.-]+(?:/[\w.-]+)*/?|[^/]+://.*|(?:[A-Za-z0-9._-]+/)*[\w.-]+\.(?:env|json|md|ya?ml|toml|txt|pem|key|pub|py|sh|ts|js|git|ini|conf|pdf)"   # a path, an address
    r"|[a-z0-9._-]+(?:/[a-z0-9._-]+)+"                            # employees/one/keys2
    r"|[A-Za-z]{1,10}-\d+|#\d+|c-\d{8}-.*"                        # a task, a case
    r"|v?\d+(?:\.\d+)+[\w.-]*|\d[\d.:/-]*(?:[a-zA-Z]{1,3})?"      # a version, a date, a size
    r"|[a-z]+\d{0,5}(?:[-_.](?:[a-z]+\d{0,5}|\d{1,4}))+"          # crm-key-2, bot-ed25519
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")                             # a mail address
ORDINARY = re.compile(r"[a-z]{3,}\d{0,2}")                       # bitrix24: a name of a service after «ключ», a weak password after «пароль»


def is_value(word, password, least=8, digits=False):
    word = word.strip(".:!?|")
    if digits and re.fullmatch(r"\d{6,}", word):
        return True
    return (len(word) >= least and word.isascii() and bool(re.search(r"\d", word)) and bool(re.search(r"[A-Za-z]", word))
            and not NO_VALUE.fullmatch(word) and (password or not ORDINARY.fullmatch(word)))


def in_line(line):
    if any(look.search(line) for look in LOOKS):
        return True
    for start in [m.start() for m in WORDS.finditer(line)]:
        found = AFTER_SIGN.match(line, start)
        if found:
            password = bool(found["password"])
            words = [w for w in SPLIT.split((found["rest"] if password else found["other"]).split("|")[0]) if w][:3]
            if any(is_value(w, password, digits=password) for w in words):
                return True
        found = AFTER_SPACE.match(line, start)
        if found and any(is_value(w, bool(found["password"]), least=8 if found["password"] else 16) for w in SPLIT.split(found["rest"])[:2]):
            return True
    return False


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []


def lines(text):
    """Numbers of the lines, from 1. The columns of a table are known by its first row."""
    found, head = [], []
    for number, line in enumerate(text.splitlines(), 1):
        row = cells(line)
        if not row:
            head = []
        elif not head:
            head = [(bool(w), bool(w and w["password"])) for w in map(WORDS.search, row)]
        in_column = any(named and any(is_value(w, password, digits=password) for w in SPLIT.split(cell))
                        for (named, password), cell in zip(head, row))
        if in_column or in_line(line):
            found.append(number)
    return found
