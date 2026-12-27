import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from evaluate_memory_answers import is_correct, load  # noqa: E402
from surge_adapter.long_term_memory import (  # noqa: E402
    EmbeddingIndex, LongTermMemory, _numbers_are_in, answer, open_store)
from surge_adapter.memory_cli import main  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

NOTES = [{"date": "2026-01-10", "text": "移転先は品川のビルに決まった。"},
         {"date": "2026-01-11", "text": "歯の詰め物が取れたので、歯科に行く。"},
         {"date": "2026-01-12", "text": "経費精算の締め日は毎月25日。"}]
TOPICS = ("移転", "歯", "経費")


def vector(text):
    return [1.0 if topic in text else 0.1 for topic in TOPICS]


class FakeEmbedder:
    name = "fake"

    def __init__(self):
        self.embedded = []

    def documents(self, texts):
        self.embedded += texts
        return [vector(t) for t in texts]

    def query(self, text):
        return vector(text)


class LongTermMemoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.store = self.folder / "memory.journal"

    def test_notes_survive_restart_and_repeats_are_ignored(self):
        with SemanticCoreBridge(self.store) as core:
            self.assertEqual(LongTermMemory(core).add_records(NOTES + NOTES[:1]), 3)
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            self.assertEqual(memory.add_records(NOTES), 0)
            self.assertEqual(memory.search("経費の締め日")[0]["text"], NOTES[2]["text"])

    def test_more_notes_than_one_core_transaction(self):
        with SemanticCoreBridge(self.store) as core:
            notes = [{"date": "2026-01-01", "text": f"メモ{n}"} for n in range(5001)]
            self.assertEqual(LongTermMemory(core).add_records(notes), 5001)
        with SemanticCoreBridge(self.store) as core:
            self.assertEqual(len(LongTermMemory(core).records), 5001)

    def test_simultaneous_adds_are_all_kept(self):
        commands = [subprocess.Popen(
            [sys.executable, "-m", "surge_adapter.memory_cli", "--store", str(self.store), "add", f"メモ{n}"],
            cwd=ROOT, stdout=subprocess.DEVNULL) for n in range(8)]
        self.assertEqual([c.wait(timeout=60) for c in commands], [0] * 8)
        with open_store(self.store) as core:
            self.assertEqual(len(LongTermMemory(core).records), 8)

    def test_store_in_use_is_reported_after_waiting(self):
        with SemanticCoreBridge(self.store):
            with self.assertRaisesRegex(TimeoutError, "使用中"):
                open_store(self.store, wait=0.1)

    def test_invalid_notes_store_nothing(self):
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            for bad in ({"date": "2026-01-01", "text": " \n"}, {"date": "1月1日", "text": "x"}):
                with self.assertRaises(ValueError):
                    memory.add_records([NOTES[0], bad])
            self.assertEqual(memory.records, {})

    def test_embeddings_are_cached_across_restarts(self):
        cache = self.folder / "vectors.sqlite"
        for expected in (3, 0):
            embedder = FakeEmbedder()
            index = EmbeddingIndex(embedder, cache)
            with SemanticCoreBridge(self.store) as core:
                memory = LongTermMemory(core, index)
                memory.add_records(NOTES)
                self.assertEqual(memory.search("歯医者", 1)[0]["text"], NOTES[1]["text"])
            index.close()
            self.assertEqual(len(embedder.embedded), expected)

    def test_vectors_from_another_model_are_not_reused(self):
        cache = self.folder / "vectors.sqlite"
        for name in ("a", "b"):
            embedder = FakeEmbedder()
            embedder.name = name
            index = EmbeddingIndex(embedder, cache)
            index.add("k", "歯")
            index.rank("歯")
            index.close()
            self.assertEqual(embedder.embedded, ["歯"])


class ModelServer(BaseHTTPRequestHandler):
    prompts = []

    def reply(self, value):
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply({"data": [{"id": "ruri"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/embeddings":
            rows = [{"index": n, "embedding": vector(t)} for n, t in enumerate(body["input"])]
            return self.reply({"data": rows[::-1]})
        prompt = body["messages"][-1]["content"]
        self.prompts.append(prompt)
        value = {"asked": "場所", "note": int("品川" in prompt), "answer": "品川"}
        self.reply({"choices": [{"message": {"content": json.dumps(value)}}]})

    def log_message(self, *args):
        pass


class MemoryCommandTest(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), ModelServer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        ModelServer.prompts.clear()

    def command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--store", str(self.folder / "notes" / "m.journal"), *args])
        return code, out.getvalue() + err.getvalue()

    def test_add_then_ask_uses_only_related_notes(self):
        source = self.folder / "notes.txt"
        source.write_text("\n\n".join(n["text"] for n in NOTES), encoding="utf-8")
        self.assertIn("3件を保存", self.command("add", "--file", str(source))[1])
        urls = ["--embedding-url", self.url, "--chat-url", self.url, "--limit", "1"]
        code, text = self.command("ask", "移転先はどこ？", *urls)
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("品川"))
        self.assertNotIn("歯", ModelServer.prompts[0])
        self.assertIn("見つかりませんでした", self.command("ask", "歯はどうした？", *urls)[1])

    def test_missing_server_is_reported_and_lexical_search_still_works(self):
        self.command("add", NOTES[0]["text"])
        code, text = self.command("search", "移転先", "--embedding-url", "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertIn("エラー", text)
        self.assertIn("品川", self.command("search", "移転先", "--lexical")[1])

    def test_answer_names_the_note_it_came_from(self):
        reply = answer("移転先はどこ？", NOTES[:2], self.url)
        self.assertEqual(reply, {"found": True, "answer": "品川", "source": NOTES[0]})

    def test_numbers_missing_from_the_note_are_not_answered(self):
        note = "締め日は毎月２５日、上限は12,000円。"
        self.assertTrue(_numbers_are_in("25日、12000円", note))
        self.assertFalse(_numbers_are_in("2026-04-03", note))
        self.assertTrue(_numbers_are_in("3回", "三回まで。"))

    def test_notes_reach_the_model_oldest_first_without_dates(self):
        answer("移転先はどこ？", NOTES[::-1], self.url)
        prompt = ModelServer.prompts[0]
        self.assertLess(prompt.index("品川"), prompt.index("経費"))
        self.assertNotIn("2026", prompt)


class QuestionFixtureTest(unittest.TestCase):
    def test_answers_come_from_existing_notes(self):
        notes, cases = load()
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        for case in cases:
            self.assertEqual(case["kind"] == "none", not case["notes"] and not case["accept"])
            for key in case["notes"]:
                self.assertIn(key, notes)

    def test_scoring_requires_found(self):
        case = {"kind": "wording", "accept": ["3名"]}
        self.assertTrue(is_correct(case, {"found": True, "answer": "３ 名です"}))
        self.assertFalse(is_correct(case, {"found": False, "answer": "3名"}))
        self.assertTrue(is_correct({**case, "accept": ["12000"]}, {"found": True, "answer": "12,000円"}))
        self.assertTrue(is_correct({"kind": "none", "accept": []}, {"found": False, "answer": ""}))


if __name__ == "__main__":
    unittest.main()
