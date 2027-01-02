# Contributing to Vallis

English · [Русский](#участие-в-разработке)

Vallis is the platform for personal assistants and digital employees on a self-hosted BB. This repository holds the platform; the [Telegram bridge](https://github.com/ainurminibaev/bb-plugin-telegram-projects) is a separate one.

## Before a change

- Open an issue that says what should work and how to check it. A pull request is accepted only after the owner's explicit yes.
- Put into the platform what any installation needs. Roles, team rules and connections belong to the organization's own repository.
- Use invented names, IDs and chats in code, tests and texts. Never commit tokens, keys, databases or messages.

## Tests

You need Python 3, Node 22 or later and the `bb` CLI. From the repository root:

```sh
npm ci
bb plugin build .
node --experimental-strip-types --test tests/*.test.mjs
python3 -m unittest discover -s tests -t .
```

The same set several times faster, files side by side: `python3 tests/run.py -j 4 --node`. `--only guard` takes the files with that word in the name, `--record` saves their times to `tests/durations.json`.

Build first: some Node tests read the built `dist/server.js`. `tests.test_telegram_disconnect` needs the `fastapi` package and fails to load without it. To check one area, name its file: `node --experimental-strip-types --test tests/cases.test.mjs` or `python3 -m unittest tests.test_updates_skills`.

## Pull request

Say what changes for people, how you checked it and how to go back. Add a line to `CHANGELOG.md`. Released tags and the history of `main` are never rewritten; a mistake is corrected by the next version.

By contributing you agree that your work is released under the [MIT License](LICENSE).

---

# Участие в разработке

Vallis — платформа для личных помощников и цифровых сотрудников на собственном BB. Здесь лежит сама платформа, [мост с Telegram](https://github.com/ainurminibaev/bb-plugin-telegram-projects) живёт в отдельном репозитории.

- **До правки** открой issue: что должно работать и как это проверить. Pull request принимается только после явного «да» владельца.
- **В платформу** идёт то, что нужно любой установке. Роли, правила команды и подключения остаются в репозитории организации.
- **В коде, тестах и текстах** имена, номера и чаты вымышленные. Токены, ключи, базы и переписку не коммить.
- **Тесты** запускаются четырьмя командами из раздела Tests выше. Сначала сборка: часть тестов читает готовый `dist/server.js`.
- **В описании правки** напиши, что меняется для людей, как проверено и как откатить, и добавь строку в `CHANGELOG.md`. Выпущенные метки и историю `main` не переписываем, ошибку исправляет следующая версия.

Присылая правку, ты соглашаешься выпустить её под [лицензией MIT](LICENSE).
