import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup

PLUGINS = {n: t for n, t in setup.REGISTRY.items() if t["kind"] == "plugin"}


class SetupLanguageTest(unittest.TestCase):
    def test_first_install_and_rerun(self):
        for requested, expected in (([], "en"), (["--language", "ru"], "ru")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as work:
                plugins = {}
                settings = {}

                def cli(*args):
                    if args == ("machine", "list"):
                        return [{"id": "host", "status": "connected"}]
                    if args == ("plugin", "list"):
                        return {"plugins": list(plugins.values())}
                    own = next((k for k, t in PLUGINS.items() if t.get("subdirectory", "").startswith("plugins/")
                                and t["subdirectory"] in args), None)
                    if args[:2] == ("plugin", "install") and own:
                        # A module from a folder of the platform release: same tags, no tag prefix.
                        self.assertEqual(args[2:5], (setup.REGISTRY[own]["source"], "--subdirectory",
                                                     PLUGINS[own]["subdirectory"]))
                        plugins[own] = dict(id=own, source=args[2], enabled=True, version="0.2.8")
                    elif args[:2] == ("plugin", "install"):
                        key = next(k for k, t in PLUGINS.items() if t["source"] == args[2] and k != "knowledge-base")
                        if PLUGINS[key].get("subdirectory"):
                            self.assertEqual(args[3:7], ("--subdirectory", PLUGINS[key]["subdirectory"],
                                                         "--tag-prefix", PLUGINS[key]["tag_prefix"]))
                        key = setup.tools.plugin_id(key, PLUGINS[key])
                        plugins[key] = dict(id=key, source=args[2], enabled=True,
                                            version="0.9.22" if key == "telegram-projects" else "0.2.5")
                    elif args[:4] == ("plugin", "config", "telegram-projects", "set"):
                        settings[args[4]] = args[5]
                    elif args == ("plugin", "config", "telegram-projects"):
                        return {"values": dict(settings)}
                    elif args == ("status",):
                        return {"dataDir": str(Path(work) / "bb-data")}
                    elif args == ("project", "list"):
                        return [{"id": "project", "sources": [{"hostId": "host", "path": str((Path(work) / "ws").resolve())}]}]
                    elif args[-1] == "status":
                        return {"chatBindings": []}
                    elif args[0] == "automation":   # the one daily check of the cases
                        return []
                    elif args[-1] == "preferences":
                        return {"tokenPresent": False}
                    else:
                        self.fail(args)

                argv = ["setup.py", "--workspace", str(Path(work) / "ws"), "--machine", "host", "--yes", *requested]
                # Account tools (context-mode, skills, hooks) are tested in test_tools.py without a network.
                browsers = []
                # С139: the installer edits the account's Codex config; here it is a folder of the test, never the real one.
                codex_home = Path(work) / "codex-home"
                with patch.object(sys, "argv", argv), patch.object(setup, "bb", cli), \
                        patch.object(setup, "REGISTRY", PLUGINS), \
                        patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}), \
                        patch.object(setup.shutil, "which", lambda name, *a, **k: f"/usr/bin/{name}"), \
                        patch.object(setup.tools, "access_rows", lambda *a, **k: []), \
                        patch.object(setup.tools, "install_browser", lambda tool, data: browsers.append(data)):
                    setup.main()
                    self.assertIn("apps = false", (codex_home / "config.toml").read_text())
                    # The browser is put into the data folder of this BB, also when the plugin came with BB.
                    self.assertEqual(browsers[-1], Path(work) / "bb-data")
                    self.assertIn("knowledge-base", plugins)
                    self.assertIn("image-gen", plugins)  # general plugins of the list come with the first run
                    custom = Path(work) / "ws" / "local" / "agents-custom.md"
                    self.assertEqual(custom.read_bytes(), b"")
                    custom.write_bytes(b"local rule\n")
                    self.assertEqual(settings["language"], expected)
                    self.assertEqual(settings["installKind"], "assistant")
                    self.assertEqual(settings["telegramInboxRoot"], str((Path(work) / "telegram-inbox").resolve()))
                    settings["language"] = "ru" if expected == "en" else "en"
                    setup.main()
                    self.assertEqual(custom.read_bytes(), b"local rule\n")
                    self.assertNotEqual(settings["language"], expected)
                    # The guard: the project folder of an assistant, the whole account of an employee, also without an organization.
                    for kind, whole in (("assistant", False), ("employee", True)):
                        with patch.object(sys, "argv", [*argv, "--kind", kind]), \
                                patch.object(setup, "install_guest_guard", side_effect=KeyboardInterrupt) as guard, \
                                patch.object(setup, "configure_idle_sessions"), \
                                self.assertRaises(KeyboardInterrupt):
                            setup.main()
                        self.assertIs(guard.call_args.kwargs["user_level"], whole)
