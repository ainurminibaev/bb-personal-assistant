"""Router of the speech service (deploy/speech/voice-to-text): order, profiles, language, Codex login.

Fake Codex and local models run on loopback; the router is run as a program, like the bridge does.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1] / "deploy" / "speech" / "voice-to-text"


class Fake:
    """One loopback HTTP server: path -> (status, body); records the paths it was asked for."""

    def __init__(self, routes, timeline):
        self.routes, self.calls, self.names = routes, [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                fake.calls.append(path)
                timeline.append(path)
                m = __import__("re").search(rb'filename="([^"]+)"', raw)
                fake.names.append(m.group(1).decode() if m else None)
                route = fake.routes.get(path, (404, "no"))
                status, body, *delay = route.pop(0) if isinstance(route, list) else route
                if delay:
                    __import__("time").sleep(delay[0])
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RouterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.audio = d / "voice.ogg"
        self.audio.write_bytes(b"OggS fake")
        self.codex_home = d / "codex"
        self.codex_home.mkdir()
        (self.codex_home / "auth.json").write_text(json.dumps({"tokens": {"access_token": "t"}}))
        self.fakes = []
        self.timeline = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.tmp.cleanup()

    def fake(self, routes):
        f = Fake(routes, self.timeline)
        self.fakes.append(f)
        return f

    def run_router(self, codex=None, ru=None, multi=None, order="codex-first", profiles="ru,multi", lang=None,
                   login=True, source=None, extra_env=None):
        env = {**os.environ, "SPEECH_CONFIG": "/nonexistent", "SPEECH_CODEX_PAUSE_SEC": "0.1", "SPEECH_ORDER": order, "SPEECH_PROFILES": profiles,
               "SPEECH_LANG": "ru", "CODEX_HOME": str(self.codex_home if login else Path(self.tmp.name) / "none"),
               "CODEX_TRANSCRIBE_URL": (codex.url + "/transcribe") if codex else "http://127.0.0.1:9/transcribe",
               "SPEECH_RU_URL": ru.url if ru else "http://127.0.0.1:9", "SPEECH_MULTI_URL": multi.url if multi else "http://127.0.0.1:9"}
        env.pop("CODEX_AUTH_FILE", None)
        env["SPEECH_RU_MIN"] = "0.60"
        env.update(extra_env or {})
        args = [sys.executable, str(ROUTER), str(self.audio)] + (["--lang", lang] if lang else [])
        if source is not None:
            args.extend(["--source", source])
        p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout.strip(), p.stderr

    def models(self, lid_ru=0.9, code="ru", *, lid_response=None, multi_response=(200, "сәлам")):
        if lid_response is None:
            lid_response = (200, json.dumps({"language_code": code, "ru": lid_ru}))
        ru = self.fake({"/asr": (200, "привет"), "/detect-language": lid_response})
        multi = self.fake({"/asr": multi_response})
        return ru, multi

    def test_bb_codex_first_skips_lid(self):
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "из облака"}))})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, source="bb")
        self.assertEqual((rc, out), (0, "из облака"))
        self.assertIn("mode=bb route=codex", err)
        self.assertEqual(ru.calls + multi.calls, [])

    def test_bot_russian_checks_language_before_codex(self):
        codex = self.fake({"/transcribe": (200, "из облака")})
        ru, multi = self.models()
        # Matches the installed Telegram bridge's explicit --lang auto.
        rc, out, err = self.run_router(codex, ru, multi, lang="auto")
        self.assertEqual((rc, out), (0, "из облака"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe"])
        self.assertRegex(err, r"mode=bot lid=ru ru=0\.90 lid_time=\d+\.\d+s route=codex")

    def test_bot_tatar_checks_language_before_multi(self):
        codex = self.fake({"/transcribe": (200, "из облака")})
        ru, multi = self.models(lid_ru=0.01, code="tt")
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "сәлам"))
        self.assertEqual(self.timeline, ["/detect-language", "/asr"])
        self.assertIn("lid=tt", err)
        self.assertIn("route=multi", err)

    def test_bot_turkish_with_low_russian_uses_multi(self):
        codex = self.fake({"/transcribe": (200, "from the cloud")})
        ru, multi = self.models(lid_ru=0.59, code="tr")
        rc, out, _ = self.run_router(codex, ru, multi, source="bot")
        self.assertEqual((rc, out), (0, "сәлам"))
        self.assertEqual(self.timeline, ["/detect-language", "/asr"])

    def test_bot_turkish_at_russian_threshold_goes_to_codex(self):
        codex = self.fake({"/transcribe": (200, "from the cloud")})
        ru, multi = self.models(lid_ru=0.60, code="tr")
        rc, out, _ = self.run_router(codex, ru, multi, source="bot")
        self.assertEqual((rc, out), (0, "from the cloud"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe"])

    def test_bot_tatar_multi_failure_goes_to_codex_once(self):
        codex = self.fake({"/transcribe": (200, "Sälam")})
        ru, multi = self.models(lid_ru=0.01, code="tt", multi_response=(503, "down"))
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "Sälam"))
        self.assertEqual(self.timeline, ["/detect-language", "/asr", "/transcribe"])
        self.assertIn("route=codex reason='multi failed: http 503'", err)

    def test_bot_lid_failure_goes_to_codex(self):
        codex = self.fake({"/transcribe": (200, "из облака")})
        ru, multi = self.models(lid_response=(503, "down"))
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "из облака"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe"])
        self.assertRegex(err, r"mode=bot lid=failed lid_time=\d+\.\d+s lid_error='http 503' route=codex")

    def test_bot_bad_lid_response_goes_to_codex(self):
        codex = self.fake({"/transcribe": (200, "из облака")})
        ru, multi = self.models(lid_response=(200, '{"language_code": "tt"}'))
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "из облака"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe"])
        self.assertIn("lid_error='invalid LID response'", err)

    def test_bot_lid_failure_then_codex_failure_uses_bb_local_fallback(self):
        codex = self.fake({"/transcribe": (429, "limit")})
        ru, multi = self.models(lid_response=[
            (503, "down"), (200, '{"language_code": "ru", "ru": 0.95}'),
        ])
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "привет"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe", "/detect-language", "/asr"])
        self.assertIn("lid_error='http 503' fallback_lid=ru", err)
        self.assertIn("route=ru", err)

    def test_codex_server_error_is_retried_once(self):
        codex = self.fake({"/transcribe": [(500, "down"), (200, json.dumps({"text": "со второго раза"}))]})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "со второго раза"))
        self.assertEqual(codex.calls, ["/transcribe", "/transcribe"])
        self.assertIn("attempts=2", err)

    def test_codex_limit_goes_local_at_once(self):
        codex = self.fake({"/transcribe": [(429, "limit"), (200, json.dumps({"text": "не должно"}))]})
        ru, multi = self.models(lid_ru=0.95)
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "привет"))
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe", "/asr"])
        self.assertIn("codex failed: http 429", err)

    def test_telegram_oga_is_sent_as_ogg(self):
        self.audio = self.audio.with_name("file_14.oga")
        self.audio.write_bytes(b"OggS fake")
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "ок"}))})
        rc, out, _ = self.run_router(codex, None, None)
        self.assertEqual((rc, out, codex.names), (0, "ок", ["file_14.ogg"]))

    def test_codex_fails_then_local_russian(self):
        codex = self.fake({"/transcribe": (500, "down")})
        ru, multi = self.models(lid_ru=0.95)
        rc, out, err = self.run_router(codex, ru, multi, source="bb")
        self.assertEqual((rc, out), (0, "привет"))
        self.assertIn("codex failed: http 500", err)
        self.assertEqual(self.timeline, ["/transcribe", "/transcribe", "/detect-language", "/asr"])

    def test_bot_codex_fails_then_local_non_russian_reuses_lid(self):
        codex = self.fake({"/transcribe": (500, "down")})
        ru, multi = self.models(lid_ru=0.1, code="en")
        rc, out, err = self.run_router(codex, ru, multi)
        self.assertEqual((rc, out), (0, "сәлам"))
        self.assertIn("route=multi", err)
        self.assertEqual(self.timeline, ["/detect-language", "/transcribe", "/transcribe", "/asr"])
        self.assertEqual(multi.calls, ["/asr"])

    def test_latin_turkic_goes_to_multilingual(self):
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "Sälam, niček hälläreñ"}))})
        ru, multi = self.models()
        for source in ("bb", "bot"):
            with self.subTest(source=source):
                self.timeline.clear()
                rc, out, err = self.run_router(codex, ru, multi, source=source)
                self.assertEqual((rc, out), (0, "сәлам"))
                self.assertIn("Latin Turkic", err)
                expected = ["/detect-language"] if source == "bot" else []
                self.assertEqual(self.timeline, expected + ["/transcribe", "/asr"])

    def test_local_only_never_calls_codex(self):
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "из облака"}))})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, order="local-only")
        self.assertEqual((rc, out), (0, "привет"))
        self.assertEqual(self.timeline, ["/detect-language", "/asr"])
        self.assertRegex(err, r"mode=bot lid=ru ru=0\.90 lid_time=\d+\.\d+s route=ru")

    def test_no_codex_login_goes_local(self):
        ru, multi = self.models()
        rc, out, err = self.run_router(None, ru, multi, login=False)
        self.assertEqual((rc, out), (0, "привет"))
        self.assertIn("no codex login", err)

    def test_expired_codex_login_goes_local_without_sending_audio(self):
        import base64
        exp = base64.urlsafe_b64encode(json.dumps({"exp": 1}).encode()).decode().rstrip("=")
        (self.codex_home / "auth.json").write_text(json.dumps({"tokens": {"access_token": f"h.{exp}.s"}}))
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "из облака"}))})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, source="bb")
        self.assertEqual((rc, out), (0, "привет"))
        self.assertIn("codex login expired", err)
        self.assertEqual(codex.calls, [])

    def test_unexpired_codex_login_is_used(self):
        import base64
        exp = base64.urlsafe_b64encode(json.dumps({"exp": 4102444800}).encode()).decode().rstrip("=")
        (self.codex_home / "auth.json").write_text(json.dumps({"tokens": {"access_token": f"h.{exp}.s"}}))
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "из облака"}))})
        ru, multi = self.models()
        rc, out, _ = self.run_router(codex, ru, multi, source="bb")
        self.assertEqual((rc, out), (0, "из облака"))

    def long_recording(self, seconds=30):
        """A real (synthetic) Ogg Opus recording, so the router can measure and cut it."""
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg is needed")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"sine=frequency=300:duration={seconds}", "-ac", "1", "-c:a", "libopus", "-b:a", "64k",
                        "-y", str(self.audio)], check=True)

    PIECES = {"SPEECH_CODEX_WHOLE_MAX_SEC": "10", "SPEECH_CODEX_PIECE_SEC": "10", "SPEECH_CODEX_PARALLEL": "1",
              "SPEECH_QUIET_BUDGET_SEC": "0"}

    def test_long_recording_goes_to_codex_in_pieces_joined_in_order(self):
        self.long_recording()
        codex = self.fake({"/transcribe": [(200, json.dumps({"text": t})) for t in ("раз", "два", "три")]})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, source="bb", extra_env=self.PIECES)
        self.assertEqual((rc, out), (0, "раз два три"))
        self.assertEqual(codex.names, ["piece00.ogg", "piece01.ogg", "piece02.ogg"])
        self.assertIn("pieces=3", err)
        self.assertEqual(ru.calls, [])

    def test_a_failed_piece_sends_the_recording_to_the_local_model(self):
        self.long_recording()
        codex = self.fake({"/transcribe": [(200, json.dumps({"text": "раз"})), (429, "limit"), (429, "limit")]})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, source="bb", extra_env=self.PIECES)
        self.assertEqual((rc, out), (0, "привет"))
        self.assertIn("piece 2/3: http 429", err)
        self.assertEqual(ru.calls, ["/detect-language", "/asr"])

    def test_a_failed_piece_does_not_wait_for_a_slow_one(self):
        self.long_recording()
        codex = self.fake({"/transcribe": [(200, json.dumps({"text": "поздно"}), 5), (429, "limit"), (429, "limit")]})
        ru, multi = self.models()
        started = __import__("time").monotonic()
        rc, out, err = self.run_router(codex, ru, multi, source="bb",
                                       extra_env={**self.PIECES, "SPEECH_CODEX_PARALLEL": "3"})
        self.assertEqual((rc, out), (0, "привет"))
        self.assertLess(__import__("time").monotonic() - started, 4)
        self.assertIn("http 429", err)

    def test_short_recording_is_sent_whole(self):
        self.long_recording(5)
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "целиком"}))})
        rc, out, err = self.run_router(codex, source="bb", extra_env=self.PIECES)
        self.assertEqual((rc, out), (0, "целиком"))
        self.assertEqual(codex.calls, ["/transcribe"])
        self.assertNotIn("pieces=", err)

    def recording(self, source):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is needed")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", source, "-t", "3", "-ac", "1",
                        "-c:a", "libopus", "-y", str(self.audio)], check=True)

    def test_silent_recording_says_so_without_the_local_models(self):
        self.recording("anoisesrc=c=white:r=48000:a=0.0003")
        codex = self.fake({"/transcribe": (200, json.dumps({"text": ""}))})
        ru, multi = self.models()
        rc, out, err = self.run_router(codex, ru, multi, source="bb")
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("codex failed: empty", err)
        self.assertIn(" silent ", err)
        self.assertRegex(err.strip().splitlines()[-1], r"^NO_SPEECH: В записи тишина — микрофон не записал голос")
        self.assertEqual(ru.calls + multi.calls, [])

    def test_audible_recording_without_text_keeps_the_reason(self):
        self.recording("sine=frequency=440")
        codex = self.fake({"/transcribe": (200, json.dumps({"text": ""}))})
        ru = self.fake({"/asr": (200, ""), "/detect-language": (200, json.dumps({"language_code": "ru", "ru": 0.9}))})
        rc, out, err = self.run_router(codex, ru, source="bb", profiles="ru")
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("route=ru reason='codex failed: empty", err)
        self.assertIn("not silent", err)
        self.assertRegex(err.strip().splitlines()[-1], r"^NO_SPEECH: Речь в записи не распознана")

    def test_explicit_tatar(self):
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "из облака"}))})
        ru, multi = self.models()
        rc, out, _ = self.run_router(codex, ru, multi, lang="tt")
        self.assertEqual((rc, out), (0, "сәлам"))
        self.assertEqual(self.timeline, ["/asr"])

    def test_explicit_russian_skips_lid_and_keeps_codex_first(self):
        codex = self.fake({"/transcribe": (429, "limit")})
        ru, multi = self.models(lid_ru=0.01, code="tt")
        rc, out, _ = self.run_router(codex, ru, multi, lang="ru")
        self.assertEqual((rc, out), (0, "привет"))
        self.assertEqual(self.timeline, ["/transcribe", "/asr"])

    def test_bot_codex_first_with_one_profile(self):
        codex = self.fake({"/transcribe": (200, "из облака")})
        ru, _ = self.models()
        rc, out, _ = self.run_router(codex, ru, profiles="ru")
        self.assertEqual((rc, out), (0, "из облака"))
        self.assertEqual(self.timeline, ["/transcribe"])

    def test_only_ru_profile_skips_language_id(self):
        ru, _ = self.models()
        rc, out, _ = self.run_router(None, ru, None, order="local-only", profiles="ru")
        self.assertEqual((rc, out), (0, "привет"))
        self.assertEqual(ru.calls, ["/asr"])

    def test_all_engines_down(self):
        rc, out, err = self.run_router(None, None, None, order="local-only")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("all engines failed", err)

    def test_no_text_or_key_in_log(self):
        codex = self.fake({"/transcribe": (200, json.dumps({"text": "секретный текст"}))})
        rc, _, err = self.run_router(codex, None, None)
        self.assertEqual(rc, 0)
        self.assertNotIn("секретный", err)
        self.assertNotIn("Bearer", err)


if __name__ == "__main__":
    unittest.main()
