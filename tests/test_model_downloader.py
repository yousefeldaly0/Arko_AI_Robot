"""Offline unit tests for shared/model_downloader.py (zero network calls)."""
import json
import os
import tempfile
import unittest

from shared.model_downloader import (
    _ollama_has_model,
    ensure_kokoro_models,
    ensure_ollama_model,
)


class _FakeResponse:
    def __init__(self, status_code=200, body=b"", headers=None, lines=None, json_data=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {"content-length": str(len(body))}
        self._lines = lines or []
        self._json = json_data
        self.text = body.decode("utf-8", errors="replace")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, chunk_size=1024):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]

    def iter_lines(self, decode_unicode=True):
        for line in self._lines:
            yield line if decode_unicode else line.encode("utf-8")

    def json(self):
        return self._json


class _FakeSession:
    def __init__(self, get_handler=None, post_handler=None):
        self._get = get_handler
        self._post = post_handler
        self.get_urls = []
        self.post_calls = []

    def get(self, url, **kwargs):
        self.get_urls.append(url)
        return self._get(url, **kwargs)

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs.get("json")))
        return self._post(url, **kwargs)


class ModelDownloaderTests(unittest.TestCase):
    def test_kokoro_skips_when_already_present(self):
        with tempfile.TemporaryDirectory() as d:
            m = os.path.join(d, "kokoro-v1.0.onnx")
            v = os.path.join(d, "voices-v1.0.bin")
            with open(m, "wb") as f:
                f.write(b"x" * 128)
            with open(v, "wb") as f:
                f.write(b"y" * 128)
            sess = _FakeSession(get_handler=lambda *a, **k: self.fail("should not download"))
            err = ensure_kokoro_models(m, v, http=sess, min_bytes=64)
            self.assertIsNone(err)
            self.assertEqual(sess.get_urls, [])

    def test_kokoro_downloads_missing_with_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            m = os.path.join(d, "kokoro", "kokoro-v1.0.onnx")
            v = os.path.join(d, "kokoro", "voices-v1.0.bin")

            def fake_get(url, **kwargs):
                if "model-files-v1.0/kokoro" in url:
                    return _FakeResponse(status_code=404, body=b"not found")
                return _FakeResponse(status_code=200, body=b"A" * 200)

            sess = _FakeSession(get_handler=fake_get)
            err = ensure_kokoro_models(m, v, http=sess, min_bytes=64)
            self.assertIsNone(err)
            self.assertTrue(os.path.exists(m))
            self.assertTrue(os.path.exists(v))
            self.assertFalse(os.path.exists(m + ".part"))
            self.assertEqual(os.path.getsize(m), 200)
            self.assertEqual(len(sess.get_urls), 3)  # 404 v1.0 model -> 200 v1.1 model -> 200 v1.0 voices

    def test_ollama_has_model_matching(self):
        tags = {"models": [{"name": "gemma3:4b"}, {"name": "qwen2.5:latest"}]}
        self.assertTrue(_ollama_has_model(tags, "gemma3:4b"))
        self.assertTrue(_ollama_has_model(tags, "qwen2.5"))
        self.assertFalse(_ollama_has_model(tags, "llama3:8b"))

    def test_ollama_auto_pulls_only_when_missing(self):
        # Present -> no pull
        sess_ok = _FakeSession(
            get_handler=lambda u, **k: _FakeResponse(200, json_data={"models": [{"name": "gemma3:4b"}]}),
            post_handler=lambda *a, **k: self.fail("should not pull when present"),
        )
        self.assertIsNone(ensure_ollama_model("http://127.0.0.1:11434", "gemma3:4b", http=sess_ok))
        self.assertEqual(sess_ok.post_calls, [])

        # Missing -> triggers /api/pull
        pull_stream = [
            json.dumps({"status": "pulling", "completed": 50, "total": 100}),
            json.dumps({"status": "success"}),
        ]
        sess_pull = _FakeSession(
            get_handler=lambda u, **k: _FakeResponse(200, json_data={"models": []}),
            post_handler=lambda u, **k: _FakeResponse(200, lines=pull_stream),
        )
        self.assertIsNone(ensure_ollama_model("http://127.0.0.1:11434", "gemma3:4b", http=sess_pull))
        self.assertEqual(len(sess_pull.post_calls), 1)
        self.assertEqual(sess_pull.post_calls[0][0], "http://127.0.0.1:11434/api/pull")
        self.assertEqual(sess_pull.post_calls[0][1]["name"], "gemma3:4b")


if __name__ == "__main__":
    unittest.main()
