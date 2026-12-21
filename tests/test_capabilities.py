"""С136: the agent's abilities for its introduction — the installed modules' lines plus the employee's own."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capabilities  # noqa: E402
import organization  # noqa: E402
import tools  # noqa: E402

REGISTRY = {
    "commitments": {"capabilities": [{"id": "commitments", "title": "Контроль договорённостей",
                                      "text": "записываю обещания", "on_request": True}]},
    "image-gen": {"capabilities": [{"id": "pictures", "title": "Картинки", "text": "нарисую"}]},
    "speech": {},
}


class CapabilitiesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="capabilities-test-")
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def own(self, text):
        (self.folder / capabilities.OWN_FILE).write_text(text, encoding="utf-8")

    def collect(self, decisions=None):
        decisions = decisions or {"commitments": (True, "required", ""), "image-gen": (True, "required", ""),
                                  "speech": (True, "required", "")}
        return capabilities.collect(REGISTRY, decisions, self.folder, organization.load_yaml)

    def test_only_installed_modules_give_their_abilities(self):
        lines, problems = self.collect({"commitments": (True, "", ""), "image-gen": (False, "", "excluded")})
        self.assertEqual([line["id"] for line in lines], ["commitments"])
        self.assertEqual(lines[0]["chats"], list(capabilities.CHATS))        # absent chats — everywhere
        self.assertTrue(lines[0]["on_request"])
        self.assertEqual(problems, [])

    def test_the_employee_lines_come_first_replace_and_remove_module_lines(self):
        self.own("""capabilities:
  - id: tracker
    title: Задачи в трекере
    text: заведу задачу и пришлю ссылку
    example: «заведи задачу на Олега»
    chats: [internal, insiders]
  - id: commitments
    title: Контроль договорённостей с поставщиками
    text: записываю обещания поставщиков
    on_request: true
  - id: pictures
    hidden: true
""")
        lines, problems = self.collect()
        self.assertEqual([line["id"] for line in lines], ["tracker", "commitments"])
        self.assertEqual(lines[0]["chats"], ["internal", "insiders"])
        self.assertEqual(lines[1]["title"], "Контроль договорённостей с поставщиками")
        self.assertEqual(problems, [])

    def test_the_agent_names_itself_by_capabilities_yml_else_by_the_passport(self):
        passport = {"name": "Вероника", "position": "цифровой сотрудник"}
        self.assertEqual(capabilities.heading(self.folder, passport, organization.load_yaml),
                         ("Вероника", "цифровой сотрудник"))
        self.own("name: Ника\nabout: ИИ-помощница отдела\ncapabilities: []\n")
        self.assertEqual(capabilities.heading(self.folder, passport, organization.load_yaml),
                         ("Ника", "ИИ-помощница отдела"))

    def test_wrong_lines_are_said_and_skipped(self):
        self.own("""colour: blue
capabilities:
  - id: one
    title: Одна
    chats: [internal, everyone]
    colour: red
  - title: Без имени
  - id: one
    title: Ещё раз
""")
        lines, problems = self.collect({"speech": (True, "", "")})
        self.assertEqual([(line["id"], line["chats"]) for line in lines], [("one", ["internal"])])
        text = "\n".join(problems)
        self.assertIn("one.chats: everyone", text)
        self.assertIn("one.colour: unknown field", text)
        self.assertIn("needs id and title", text)
        self.assertIn("ability one: named twice", text)
        self.assertIn("capabilities.yml colour: unknown field", text)

    def test_write_gives_the_bridge_file_and_the_pdf(self):
        lines, _ = self.collect()
        calls = []

        def run(command, **_):
            calls.append(Path(command[1]).read_text(encoding="utf-8"))
            Path(command[2]).write_bytes(b"%PDF-1.4")
            return subprocess.CompletedProcess(command, 0, "", "")

        presentation = self.folder / "presentation"
        original = capabilities.pdf_command
        capabilities.pdf_command = lambda: "vallis-pdf"
        try:
            note = capabilities.write(presentation, "Ника", "помощник отдела закупок", lines, run)
        finally:
            capabilities.pdf_command = original
        data = json.loads((presentation / capabilities.OUT_FILE).read_text(encoding="utf-8"))
        self.assertEqual((data["name"], data["about"]), ("Ника", "помощник отдела закупок"))
        self.assertEqual([c["id"] for c in data["capabilities"]], ["commitments", "pictures"])
        self.assertIn("PDF «Что я умею» собран", note)
        self.assertTrue((presentation / capabilities.PDF_FILE).is_file())
        self.assertFalse((presentation / "what-i-can-auto.md").exists())   # the PDF's source is not left behind
        self.assertIn("### Контроль договорённостей (включается по просьбе)", calls[0])
        self.assertIn("Где: везде.", calls[0])

    def test_no_abilities_remove_what_an_earlier_install_wrote(self):
        presentation = self.folder / "presentation"
        presentation.mkdir()
        for name in (capabilities.OUT_FILE, capabilities.PDF_FILE):
            (presentation / name).write_text("old", encoding="utf-8")
        note = capabilities.write(presentation, "", "", [])
        self.assertIn("не описаны", note)
        self.assertEqual(sorted(p.name for p in presentation.iterdir()), [])

    def test_the_platform_list_describes_its_abilities_correctly(self):
        lines, problems = capabilities.collect(tools.load(), {name: (True, "", "") for name in tools.load()},
                                               self.folder, organization.load_yaml)
        self.assertEqual(problems, [])
        self.assertIn("commitments", [line["id"] for line in lines])

    def test_generated_files_stay_out_of_the_organization_repository(self):
        self.assertIn("presentation/capabilities.json", organization.INSTALLATION_FILES)
        self.assertIn("presentation/what-i-can-auto.pdf", organization.INSTALLATION_FILES)


if __name__ == "__main__":
    unittest.main()
