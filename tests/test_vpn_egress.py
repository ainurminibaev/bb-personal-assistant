"""Server exit through a VPN subscription: reading the subscription, choosing servers, the exit's xray config."""
import base64
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("refresh", HERE / "deploy/vpn-egress/refresh.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

UUID = "11111111-2222-3333-4444-555555555555"


def line(host, name, security="reality", port=443):
    return (f"vless://{UUID}@{host}:{port}?type=tcp&security={security}&sni=www.example.com&fp=chrome"
            f"&pbk=PUBKEY&sid=ab12&flow=xtls-rprx-vision#{name}")


SUB = "\n".join([
    line("se.example.net", "%F0%9F%87%B8%F0%9F%87%AA%20PREMIUM-Sweden"),
    line("ru.example.net", "PREMIUM-Russia"),
    line("gb.example.net", "PREMIUM-England"),
    line("plain.example.net", "England-tls", security="tls"),
    "trojan://x@y:1#other",
])


class Subscription(unittest.TestCase):
    def test_plain_and_base64_give_the_same_reality_servers(self):
        plain = r.parse(SUB)
        packed = r.parse(base64.b64encode(SUB.encode()).decode().rstrip("="))
        self.assertEqual(plain, packed)
        self.assertEqual([x["host"] for x in plain], ["se.example.net", "ru.example.net", "gb.example.net"])
        self.assertEqual(plain[0]["name"], "🇸🇪 PREMIUM-Sweden")
        self.assertEqual(plain[2]["uuid"], UUID)
        self.assertEqual(plain[2]["flow"], "xtls-rprx-vision")

    def test_countries_are_an_order_of_preference_and_exclusions_win(self):
        s = dict(r.DEFAULTS, countries=["England", "Sweden"], exclude=["Russia"], name_marks=["PREMIUM"])
        self.assertEqual([x["host"] for x in r.wanted(r.parse(SUB), s)], ["gb.example.net", "se.example.net"])

    def test_without_filters_every_reality_server_fits(self):
        self.assertEqual(len(r.wanted(r.parse(SUB), dict(r.DEFAULTS))), 3)


class ExitConfig(unittest.TestCase):
    def setUp(self):
        self.x = r.parse(SUB)[2]

    def test_http_exit_with_reserve_keeps_the_proxy_credentials(self):
        s = dict(r.DEFAULTS, port=3128, inbound="http", fallback="http://127.0.0.1:3129")
        cfg = r.live_config(self.x, s, ("user", "secret"))
        inbound = cfg["inbounds"][0]
        self.assertEqual((inbound["listen"], inbound["port"], inbound["protocol"]), ("127.0.0.1", 3128, "http"))
        self.assertEqual(inbound["settings"]["accounts"], [{"user": "user", "pass": "secret"}])
        tags = [o["tag"] for o in cfg["outbounds"]]
        self.assertEqual(tags, ["vpn", "fallback", "block"])
        reserve = cfg["outbounds"][1]["settings"]["servers"][0]
        self.assertEqual((reserve["address"], reserve["port"], reserve["users"][0]["user"]), ("127.0.0.1", 3129, "user"))
        self.assertEqual(cfg["routing"]["balancers"][0]["fallbackTag"], "fallback")
        self.assertEqual(cfg["observatory"]["subjectSelector"], ["vpn"])
        self.assertEqual(cfg["routing"]["rules"][0], {"type": "field", "ip": ["geoip:private"], "outboundTag": "block"})
        self.assertEqual(cfg["log"]["access"], "none")

    def test_without_reserve_everything_goes_to_the_vpn(self):
        cfg = r.live_config(self.x, dict(r.DEFAULTS, inbound="socks"), None)
        self.assertNotIn("observatory", cfg)
        self.assertEqual(cfg["inbounds"][0]["settings"]["auth"], "noauth")
        self.assertEqual(cfg["routing"]["rules"][-1]["outboundTag"], "vpn")

    def test_reality_settings_come_from_the_subscription(self):
        out = r.vless_outbound(self.x)
        reality = out["streamSettings"]["realitySettings"]
        self.assertEqual((reality["serverName"], reality["publicKey"], reality["shortId"]), ("www.example.com", "PUBKEY", "ab12"))
        self.assertEqual(out["settings"]["vnext"][0]["users"][0]["id"], UUID)


class Main(unittest.TestCase):
    def test_no_link_on_stdin_is_a_failure_without_changes(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "s.json"
            settings.write_text(json.dumps({"live_config": str(Path(d) / "x.json"), "state": str(Path(d) / "cur")}))
            p = subprocess.run(["python3", str(HERE / "deploy/vpn-egress/refresh.py"), "--settings", str(settings)],
                               input="\n", capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("no subscription link", p.stdout)
            self.assertEqual(os.listdir(d), ["s.json"])

    def test_without_xray_it_says_so_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "s.json"
            settings.write_text(json.dumps({"live_config": str(Path(d) / "x.json"), "state": str(Path(d) / "cur"),
                                            "xray": str(Path(d) / "no-xray")}))
            p = subprocess.run(["python3", str(HERE / "deploy/vpn-egress/refresh.py"), "--settings", str(settings)],
                               input="https://example.invalid/sub\n", capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("xray is not found", p.stdout)
            self.assertEqual(os.listdir(d), ["s.json"])

    def test_installer_is_valid_bash(self):
        p = subprocess.run(["bash", "-n", str(HERE / "deploy/vpn-egress/install.sh")], capture_output=True)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()


class Probe(unittest.TestCase):
    """The completeness row finds the installed exit by its xray: the node file (host:port) is not a JSON state."""

    def test_the_row_checks_the_installed_xray_not_the_node_file(self):
        import sys
        import types
        from unittest.mock import patch
        sys.path.insert(0, str(HERE))
        import tools
        import yaml
        rows = yaml.safe_load((HERE / "tools.yml").read_text(encoding="utf-8"))
        row = (rows.get("tools") or rows)["vpn-egress"]
        self.assertNotIn("state_file", row)
        account = types.SimpleNamespace(which=lambda command: None)
        exists = Path.exists
        for have, state in ((False, "needs_setup"), (True, "installed")):
            with patch.object(Path, "exists", lambda path, _h=have: _h if str(path) in row["check_commands"] else exists(path)), \
                    patch("tools.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
                self.assertEqual(tools._service_state("vpn-egress", row, "server", account)["state"], state)
