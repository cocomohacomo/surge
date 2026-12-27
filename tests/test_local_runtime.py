import contextlib
import hashlib
import io
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from surge_adapter import local_runtime  # noqa: E402
from surge_adapter.local_runtime import Asset, LocalRuntimeError  # noqa: E402
from surge_adapter.memory_cli import main  # noqa: E402

CONTENT = bytes(range(256)) * 20

FAKE_SERVER = """#!{python}
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
args = dict(zip(sys.argv[1:], sys.argv[2:]))
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({{"data": [{{"id": args["--alias"]}}]}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *_): pass
HTTPServer((args["--host"], int(args["--port"])), Handler).serve_forever()
"""


class FileHandler(BaseHTTPRequestHandler):
    ranges = []

    def do_GET(self):
        start = self.headers.get("Range")
        self.ranges.append(start)
        offset = int(start.split("=")[1].rstrip("-")) if start else 0
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(CONTENT) - offset))
        self.end_headers()
        self.wfile.write(CONTENT[offset:])

    def log_message(self, *_):
        pass


class LocalRuntimeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name) / "山田 太郎"
        environment = patch.dict(os.environ, {"SURGE_HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("LLAMA_SERVER", None)
        server = HTTPServer(("127.0.0.1", 0), FileHandler)
        FileHandler.ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.asset = Asset("model.gguf", f"http://127.0.0.1:{server.server_port}/model.gguf",
                           hashlib.sha256(CONTENT).hexdigest(), len(CONTENT))

    def test_interrupted_download_continues(self):
        part = self.home / "downloads" / "model.gguf.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(CONTENT[:1000])
        self.assertEqual(local_runtime.download(self.asset).read_bytes(), CONTENT)
        self.assertEqual(FileHandler.ranges, ["bytes=1000-"])
        self.assertFalse(part.exists())
        local_runtime.download(self.asset)
        self.assertEqual(len(FileHandler.ranges), 1)

    def test_wrong_content_is_never_kept(self):
        wrong = Asset("model.gguf", self.asset.url, "0" * 64, len(CONTENT))
        with self.assertRaisesRegex(LocalRuntimeError, "想定と異なる"):
            local_runtime.download(wrong)
        self.assertEqual(list((self.home / "downloads").iterdir()), [])

    def test_blocked_download_tells_where_to_put_the_file(self):
        blocked = Asset("model.gguf", "http://127.0.0.1:1/model.gguf", self.asset.sha256, len(CONTENT))
        with self.assertRaises(LocalRuntimeError) as caught:
            local_runtime.download(blocked)
        self.assertIn(str(self.home / "downloads" / "model.gguf"), str(caught.exception))

    def test_chat_model_fits_the_memory_unless_chosen(self):
        small, large = local_runtime.SMALL_CHAT_MODEL, local_runtime.LARGE_CHAT_MODEL
        for total, expected in ((7_900, small), (16_100, large), (None, small)):
            with patch.object(local_runtime, "_memory_mib", return_value=total and (total, 1_000)):
                self.assertEqual(local_runtime.pinned_model("chat"), expected)
                with patch.dict(os.environ, {"SURGE_CHAT_MODEL": "2B"}):
                    self.assertEqual(local_runtime.model_path("chat").name, small.filename)
                with patch.dict(os.environ, {"SURGE_CHAT_MODEL": "4B"}):
                    self.assertEqual(local_runtime.model_path("chat").name, large.filename)

    def test_ask_before_setup_points_to_setup(self):
        errors = io.StringIO()
        with patch.object(local_runtime, "server_command", return_value=None), \
                contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            code = main(["--store", str(self.home / "m.journal"), "search", "締め日"])
        self.assertEqual(code, 1)
        self.assertIn("surge-memory setup", errors.getvalue())

    @unittest.skipIf(sys.platform == "win32", "the fake server is a script; Windows CI runs the real one")
    def test_server_is_reused_and_stopped(self):
        fake = self.home / "llama-server"
        fake.parent.mkdir(parents=True)
        fake.write_text(FAKE_SERVER.format(python=sys.executable))
        fake.chmod(0o755)
        with patch.dict(os.environ, {"LLAMA_SERVER": str(fake)}), \
                patch.object(local_runtime, "pinned_model", lambda role: self.asset), contextlib.redirect_stderr(io.StringIO()):
            local_runtime.setup()
            self.addCleanup(local_runtime.stop)
            url = local_runtime.ensure("chat")
            self.assertEqual(local_runtime.ensure("chat"), url)
            self.assertIsNone(local_runtime.running("embedding"))
            self.assertGreater(local_runtime.peak_memory_mib(local_runtime.running("chat")["pid"]), 0)
            first = local_runtime.running("chat")["pid"]
            with patch.dict(os.environ, {"SURGE_CHAT_MODEL": str(local_runtime.asset_path(self.asset))}):
                local_runtime.ensure("chat")  # a different choice replaces the running model
                self.assertIsNone(local_runtime.peak_memory_mib(first))
            self.assertEqual(local_runtime.stop(), 1)
            self.assertIsNone(local_runtime.running("chat", any_model=True))

    def test_damaged_notes_are_explained_in_japanese(self):
        store = self.home / "m.journal"
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--store", str(store), "add", "締め日は25日"]), 0)
            damaged = bytearray(store.read_bytes())
            damaged[12] ^= 1
            store.write_bytes(damaged)
            self.assertEqual(main(["--store", str(store), "search", "--lexical", "締め日"]), 1)
        self.assertIn("壊れています", errors.getvalue())
        self.assertEqual(store.read_bytes(), damaged)

    @unittest.skipIf(sys.platform == "win32", "uses a shell script")
    def test_failed_start_is_reported(self):
        fake = self.home / "llama-server"
        fake.parent.mkdir(parents=True)
        fake.write_text("#!/bin/sh\nexit 3\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"LLAMA_SERVER": str(fake)}), \
                patch.object(local_runtime, "pinned_model", lambda role: self.asset), contextlib.redirect_stderr(io.StringIO()):
            local_runtime.setup()
            with self.assertRaisesRegex(LocalRuntimeError, "終了コード 3"):
                local_runtime.ensure("chat")


if __name__ == "__main__":
    unittest.main()
