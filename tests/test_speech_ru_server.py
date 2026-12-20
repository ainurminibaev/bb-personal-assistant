"""Russian model server of the speech service (deploy/speech/ru_server.py): long recordings and retries.

Needs numpy and ffmpeg (the service's own environment: /opt/bb-speech/ru/venv/bin/python -m unittest ...);
skipped where they are missing. The models are replaced by fakes: what is checked is decoding, memory layout,
language ID on the first seconds only, and that a retry of the same audio never starts a second recognition.
"""
import importlib.util
import json
import shutil
import subprocess
import threading
import time
import unittest
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

try:
    import numpy as np
except ImportError:  # the system python of the test runner; the service has its own environment
    np = None

SERVER = Path(__file__).resolve().parents[1] / "deploy" / "speech" / "ru_server.py"
READY = np is not None and shutil.which("ffmpeg") is not None


def load():
    spec = importlib.util.spec_from_file_location("ru_server_under_test", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tone(seconds, fmt="ogg"):
    """A short synthetic recording (no speech, no personal data)."""
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-f", fmt, "pipe:1"],
        capture_output=True, check=True).stdout


def multipart(data):
    b = uuid.uuid4().hex
    body = (f'--{b}\r\nContent-Disposition: form-data; name="audio_file"; filename="voice.webm"\r\n'
            f"Content-Type: audio/webm\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
    return body, f"multipart/form-data; boundary={b}"


@unittest.skipUnless(READY, "numpy and ffmpeg are needed (run with the service's python)")
class DecodeTest(unittest.TestCase):
    def setUp(self):
        self.s = load()

    def test_samples_stay_16_bit_and_chunks_are_float(self):
        x = self.s.decode_audio(tone(3))
        self.assertEqual(x.dtype, np.int16)
        self.assertAlmostEqual(len(x) / self.s.SR, 3.0, delta=0.05)
        f = self.s.as_float(x[:100])
        self.assertEqual(f.dtype, np.float32)
        self.assertLessEqual(float(np.abs(f).max()), 1.0)

    def test_language_id_decodes_only_the_first_seconds(self):
        x = self.s.decode_audio(tone(6), seconds=2)
        self.assertAlmostEqual(len(x) / self.s.SR, 2.0, delta=0.05)

    def test_cut_points_do_not_depend_on_the_sample_type(self):
        rng = np.random.default_rng(1)
        x16 = (rng.standard_normal(self.s.SR * 75) * 3000).astype(np.int16)
        x16[self.s.SR * 17: self.s.SR * 18] = 0          # a pause the cut should find
        self.assertEqual(self.s.split_points(x16), self.s.split_points(x16.astype(np.float32) / 32768.0))
        spans = self.s.split_points(x16)
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(x16))
        self.assertTrue(all(b - a <= self.s.CHUNK_SEC * self.s.SR for a, b in spans))

    def test_thirty_minutes_fit_in_little_memory(self):
        # 30 min at 16 kHz in int16 is 58 MB; the old float32 copy of the whole recording alone was 115 MB
        self.assertEqual(np.dtype(np.int16).itemsize * self.s.SR * 1800, 57_600_000)


@unittest.skipUnless(np is not None, "numpy is needed (run with the service's python)")
class JobsTest(unittest.TestCase):
    def setUp(self):
        self.s = load()

    def test_same_audio_while_running_joins_the_job(self):
        calls, started, release = [], threading.Event(), threading.Event()

        def work():
            calls.append(1)
            started.set()
            release.wait(5)
            return {"text": "привет"}

        results = []
        first = threading.Thread(target=lambda: results.append(self.s.Jobs.run("k", work)))
        first.start()
        started.wait(5)
        second = threading.Thread(target=lambda: results.append(self.s.Jobs.run("k", work)))
        second.start()
        time.sleep(0.2)
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(how for _, how in results), ["joined", "new"])
        self.assertEqual(self.s.Jobs.run("k", work), ({"text": "привет"}, "cached"))
        self.assertEqual(len(calls), 1)

    def test_failure_is_not_kept(self):
        calls = []

        def broken():
            calls.append(1)
            raise RuntimeError("boom")

        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.s.Jobs.run("bad", broken)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("bad", self.s.Jobs.running)

    def test_result_expires_and_the_number_kept_is_bounded(self):
        self.s.RESULT_TTL_SEC = 0.1
        self.s.Jobs.run("old", lambda: 1)
        time.sleep(0.2)
        self.assertEqual(self.s.Jobs.run("old", lambda: 2), (2, "new"))
        self.s.RESULT_TTL_SEC = 60
        for i in range(self.s.RESULT_MAX + 3):
            self.s.Jobs.run(f"k{i}", lambda: i)
        self.assertEqual(len(self.s.Jobs.done), self.s.RESULT_MAX)


@unittest.skipUnless(READY, "numpy and ffmpeg are needed (run with the service's python)")
class HttpTest(unittest.TestCase):
    """The HTTP contract with fake models: a caller that times out and sends the same audio again."""

    def setUp(self):
        s = self.s = load()
        self.calls = []
        self.release = threading.Event()

        def fake_transcribe(x):
            self.calls.append(len(x) / s.SR)
            self.release.wait(5)
            return "текст записи"

        s.transcribe_ru = fake_transcribe
        s.detect = lambda x: (self.calls.append(("lid", len(x) / s.SR)) or
                              {"language_code": "ru", "confidence": 1.0, "ru": 1.0, "top": [["ru", 1.0]]})
        s.State.gigaam = object()
        s.State.loaded.set()
        s.LID_SEC = 2
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()

    def post(self, path, data, timeout=10):
        body, ctype = multipart(data)
        req = urllib.request.Request(self.url + path, data=body, headers={"Content-Type": ctype}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode(), r.headers

    def test_retry_after_a_timeout_gets_the_first_result_without_a_second_recognition(self):
        audio = tone(4, "webm")
        with self.assertRaises(Exception):            # the caller gives up (BB: 70 s); the server keeps working
            self.post("/asr?language=ru", audio, timeout=0.5)
        got = []
        retry = threading.Thread(target=lambda: got.append(self.post("/asr?language=ru", audio)))
        retry.start()
        time.sleep(0.3)
        self.release.set()
        retry.join(10)
        text, headers = got[0]
        self.assertEqual(text.strip(), "текст записи")
        self.assertEqual(headers["X-Result"], "joined")
        self.assertEqual(len(self.calls), 1)
        text, headers = self.post("/asr?language=ru", audio)      # later: from memory
        self.assertEqual(headers["X-Result"], "cached")
        self.assertEqual(len(self.calls), 1)

    def test_other_audio_is_recognised_separately(self):
        self.release.set()
        self.post("/asr?language=ru", tone(2, "webm"))
        self.post("/asr?language=ru", tone(3, "webm"))
        self.assertEqual(len(self.calls), 2)

    def test_language_id_looks_at_the_first_seconds_only(self):
        raw, _ = self.post("/detect-language", tone(6, "webm"))
        self.assertEqual(json.loads(raw)["language_code"], "ru")
        self.assertAlmostEqual(self.calls[0][1], 2.0, delta=0.1)

    def test_not_audio_is_a_bad_request(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post("/asr?language=ru", b"not audio at all")
        self.assertEqual(e.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
