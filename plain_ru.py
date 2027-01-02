"""What setup says to a person who installs a new assistant in Russian. The lines are written in English where they are
made and are told here in plain words; a line that is not known is printed as it is."""
import re

LINES = [(re.compile(pattern, re.S), said) for pattern, said in (
    (r"Guest thread guard installed\.", "Защита разговоров поставлена."),
    (r"Conversations begun before the guard: (\d+)\. Restart this agent's BB.*", r"Разговоров, начатых до защиты: \1. Перезапустите BB этого агента, после этого она подействует и в них."),
    (r"Guest thread guard installed and allowed in Codex\.", "Защита разговоров поставлена и разрешена в Codex."),
    (r"Guest thread guard installed; the guard must be allowed in Codex\..*", "Защита разговоров поставлена. В Codex её надо разрешить: что сделать, сказано в конце."),
    (r"\S+: checking the browser on this server.*", "Проверяю браузер агента. В первый раз он скачивается, это несколько минут."),
    (r"Codex ChatGPT apps (already off|turned off.*)\.", "Приложения ChatGPT в Codex выключены: расписания ставит только BB."),
    (r"Workspace registered as BB project (\S+)\.", r"Папка помощника – проект BB \1."),
    (r"Owner chat: binds itself to project \S+ when the owner pairs the bot\.", "Личка: подключится сама, когда вы привяжете бота к себе."),
    (r"Owner chat: bound to project \S+; the owner's first message starts the conversation\.", "Личка подключена: разговор начнёт ваше первое сообщение."),
    (r"Owner chat: bound, the agent answers in it\.", "Личка подключена, помощник в ней отвечает."),
    (r"Owner: the pairing code is good for .+ only\.", "Код привязки сработает только у вас."),
    (r"Daily check of cases: set, every day at (\S+);.*", r"Ежедневная проверка дел включена, в \1. Если дел нет, она ничего не тратит."),
    (r"Daily check of cases: set\.", "Ежедневная проверка дел включена."),
    (r"Files in chats: accepted\.", "Файлы в чате принимаются."),
    (r"The private chat and assistant instructions are bound to the coordinator\.", "Личка и правила помощника подключены к его разговору."),
    (r"(\S+): .*\. Setup goes on; the tools list at the end says what to do\.", r"\1: не встало. Причина и что сделать – в конце."),
    (r"No change: Codex is not installed for this account\.", "Codex здесь не стоит, его настройки не нужны."),
    (r".*Codex does not know this folder yet: .+", "Codex пока не знает папку помощника. Сначала напишите боту первое сообщение (шаг 4 README), потом повторите эту команду."),
    (r".*Codex marks this folder untrusted .+?: (.+)\. Remove the mark.*", r"В настройках Codex папка \1 помечена недоверенной, поэтому защиту он не читает. Уберите эту пометку в ~/.codex/config.toml и повторите команду."),
    (r"Agent check started in thread (\S+)\.", r"Проверяю агента: короткий разговор \1 в BB."),
)]
NOTES = re.compile(r"\s*\((?:[^()]*\bС\d+[^()]*)\)")   # numbers of our own requirements mean nothing to a stranger


def say(text):
    for pattern, said in LINES:
        if pattern.fullmatch(str(text)):
            return pattern.sub(said, str(text))
    return text


def what(tool):
    return NOTES.sub("", str(tool.get("what") or "")).strip()
