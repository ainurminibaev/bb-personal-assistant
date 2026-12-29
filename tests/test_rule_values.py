"""С177: a value of a key or a password in the rules is found by its kind; the name of one is not. Every value here is invented."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rule_values  # noqa: E402

VALUES = (
    "пароль — Qwerty12345",
    "ключ API — 8f14e45fceea167a5a36dedd4bea2543",
    "| пароль | Qwerty12345 |",
    "пароль: «Qwerty12345»",
    "пароль: P@ssw0rd12",
    "пароль: Qw12/erty99",
    "ключ: q83vEjRWeJCrze8SNFZ4kA==",
    "ключ: q83v/jRWeJC+ze8SNFZ4kA==",
    "логин admin, пароль Qwerty12345",
    "Authorization: Bearer abc123def456ghi7",
    "pass: Qwerty12345",
    "пароль: 12345678",
    "| Пароль | 123456 |",
    "Вебхук: https://crm.example.org/rest/17/ab12cd34ef56gh78/",
    "password: Qwerty12345",
    "пароль `Zx9-kLm42q`",
    "Пароля: Zx9kLm42q",
    "token=abc123def456",
    "https://bot:s3cretpw@git.example.org/x.git",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
    "ключ: a1b2c3d4e5f6",
    "CRM_API_KEY=abcd1234efgh",
    "ключ от CRM: a1b2c3d4e5f6",
    "**Пароль:** `Qwerty12345`",
    "токен 8f14e45fceea167a5a36dedd4bea2543",
    "пароль: qwerty12",
    "DB_PASS=Qwerty12345",
    "https://x.example.org/a?token=abc123def456",
    "ПАРОЛЬ: Qwerty12345",
    "пароль - Qwerty12345",
    "| admin | пароль | Qwerty12345 |",
    "секрет: Ab12Cd34Ef56",
    "ключ: /9kQab+c0dE1f2G3h4==",
    "пароль: $ecretP4ss",
    "Пароль (временный): Qwerty12345",
    "Пароль→Qwerty12345",
    "https://x.example.org/hook?auth=ab12cd34ef56",
)

NAMES = (
    "| ключ | `server-agents-ed25519` (+ `.pub`) |",
    "Ключ лежит в хранилище: vallis-secret get crm-key",
    "пароль не пиши в чат",
    "token — в `.env.crm`",
    "ключ: ~/.config/vallis/keys/crm.env",
    "https://crm.example.org/company/user/17/tasks/task/view/12345/",
    "API key: `CRM_API_KEY2`.",
    "токен: спроси владельца",
    "ssh://git@git.example.org:2222/x.git",
    "ключ: crm-webhook",
    "ключ — задача CRM-12345",
    "ключ: employees/one/keys2/crm",
    "пароль меняли 28.12.2026",
    "ключ bitrix24 — в хранилище",
    "ключ: bitrix24",
    "токен: tracker-2026",
    "пароль: в vallis-secret, название crm-key-2",
    "ключи — с 01.12.2026 у владельца",
    "| Ключ | `CRM_API_KEY2` |",
    "ключ доступа: employees/bot/.env.crm2",
    "пароль: почта bot@example.org",
    "токен: версия v0.4.66-rc1",
    "Ключевые задачи: 12345678",
    "задача 12345678, пароль спроси у владельца",
    "ключ: SHA256 у администратора",
    "http://[user:password@]host:8080",
    "ключ: $CRM_KEY2",
    "ключ: --key-file2",
    "пароль: <8 знаков, буквы и цифры>",
)


class RuleValues(unittest.TestCase):
    def test_every_kind_of_a_value(self):
        for line in VALUES:
            with self.subTest(line):
                self.assertEqual(rule_values.lines(f"# Правила\n{line}\nдальше"), [2])

    def test_a_long_line_does_not_hold_the_acceptance(self):
        started = time.monotonic()
        for piece in ("aB3", "a1-", "key", "token_", "Ab12/", "пароль ", "ключ: a1.", "://a", "pass_", "https://a"):
            rule_values.lines(piece * (120_000 // len(piece)))
        self.assertLess(time.monotonic() - started, 20)

    def test_names_paths_tasks_and_dates_are_no_values(self):
        for line in NAMES:
            with self.subTest(line):
                self.assertEqual(rule_values.lines(f"# Правила\n{line}\nдальше"), [])

    def test_a_column_of_a_table_is_known_by_its_first_row(self):
        table = "| Где | Логин | Пароль |\n|---|---|---|\n| CRM | admin | Qwerty12345 |\n| Почта | bot | в хранилище |\n| Вики | a | 12345678 |"
        self.assertEqual(rule_values.lines(table), [3, 5])
        self.assertEqual(rule_values.lines("| Где | Ключ |\n|---|---|\n| CRM | `crm-key-2` |\n| Git | 8f14e45fceea167a5a36dedd4bea2543 |"), [4])
        self.assertEqual(rule_values.lines("| Где | Ключ |\n|---|---|\n| CRM | есть |\n\n| Где | Номер |\n|---|---|\n| CRM | Ab12Cd34Ef56 |"), [])


if __name__ == "__main__":
    unittest.main()
