import http.server
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from surge_adapter.prepared_thoughts import PreparedLoop  # noqa: E402
from surge_adapter.resident_mind import Interrupted, InterruptibleChatModel, ResidentMind  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import HAPPENED, KIND, READ, REPHRASE  # noqa: E402
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402

RECORDS = [
    {"date": "2026-01-10", "text": "「倉庫」の責任者は佐藤さんに決まった。"},
    {"date": "2026-01-12", "text": "「店舗」の責任者は鈴木さんに決まった。"},
    {"date": "2026-02-02", "text": "鈴木さんの内線番号は2222。"},
    {"date": "2026-02-03", "text": "佐藤さんの内線番号は1111。お客様の昼食。"},
]
CHANGE = {"date": "2026-03-10", "text": "「店舗」の責任者は今日から佐藤さんが引き継ぐ。"}
VALUES = {"責任者|佐藤さんに決まった": "佐藤さん", "責任者|鈴木さんに決まった": "鈴木さん", "責任者|引き継ぐ": "佐藤さん",
          "内線|番号は2222": "2222", "内線|番号は1111": "1111"}


class Model:
    """Reads by cues. A question about the extension goes through the person in charge."""

    def __init__(self):
        self.calls = []

    def seen(self, prompt):
        return [user for asked, user in self.calls if asked is prompt]

    def complete(self, prompt, user):
        self.calls.append((prompt, user))
        if prompt is KIND:
            name = next(n for n in ("倉庫", "店舗", "鈴木さん", "佐藤さん") if n in user)
            if "内線" not in user:
                return {"path": [name, "責任者"], "form": "人", "pick": "最新"}
            return {"path": [name, "内線"] if name.endswith("さん") else [name, "責任者", "内線"],
                    "form": "番号", "pick": "最新"}
        if prompt is REPHRASE:
            return {"words": []}
        return {"answer": next((v for cue, v in VALUES.items() if all(c in user for c in cue.split("|"))), "なし")}


def think_through(loop):
    done = []
    while (thought := loop.next_thought()) is not None:
        loop.think(thought)
        done.append(thought.question)
    return done


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = pathlib.Path(folder.name) / "memory.sgj"


class PreparedLoopTests(Folder):
    def open(self, model):
        core = SemanticCoreBridge(self.journal)
        self.addCleanup(core.close)
        memory = ThoughtMemory(core)
        memory.add_records(RECORDS)
        return core, PreparedLoop(model, memory)

    def test_nothing_is_prepared_before_the_first_question(self):
        _, loop = self.open(Model())
        self.assertIsNone(loop.next_thought())

    def test_a_question_about_one_subject_is_prepared_for_the_others(self):
        _, loop = self.open(Model())
        self.assertEqual(loop.run("「倉庫」の責任者の内線は?")["answer"], "1111")
        self.assertEqual(think_through(loop), ["「店舗」の責任者の内線は?"])
        loop.model = Model()
        answer = loop.run("「店舗」の責任者の内線は?")
        self.assertEqual((answer["answer"], answer["reused"], loop.model.calls), ("2222", True, []))
        self.assertEqual(loop.run("いまの「店舗」の責任者、内線は何番?")["answer"], "2222")  # worded otherwise
        self.assertEqual([prompt for prompt, _ in loop.model.calls], [KIND])

    def test_people_are_not_asked_what_was_asked_of_projects(self):
        _, loop = self.open(Model())
        loop.run("鈴木さんの内線は?")
        self.assertEqual(think_through(loop), ["佐藤さんの内線は?"])  # not お客様

    def test_a_new_record_reopens_only_the_answers_it_bears_on(self):
        core, loop = self.open(Model())
        loop.run("「倉庫」の責任者の内線は?")
        think_through(loop)
        loop.memory.add_records([{"date": "2026-03-09", "text": "空調の点検。"}])
        self.assertIsNone(loop.next_thought())
        self.assertTrue(loop.run("「倉庫」の責任者の内線は?")["reused"])
        loop.memory.add_records([CHANGE])  # names 店舗 and 佐藤さん, whom the answer for 倉庫 went through
        self.assertEqual(sorted(think_through(loop)), ["「倉庫」の責任者の内線は?", "「店舗」の責任者の内線は?"])
        self.assertEqual(loop.run("「店舗」の責任者の内線は?")["answer"], "1111")
        core.close()
        _, again = self.open(Model())
        self.assertIsNone(again.next_thought())  # nothing is worked out twice after a restart
        self.assertEqual(again.run("「店舗」の責任者の内線は?")["answer"], "1111")
        self.assertEqual(again.model.calls, [])

    def test_a_changed_record_is_heeded_even_before_there_was_time_to_think(self):
        _, loop = self.open(Model())
        self.assertEqual(loop.run("「店舗」の責任者は?")["answer"], "鈴木さん")
        loop.memory.add_records([CHANGE])
        answer = loop.run("「店舗」の責任者は?")
        self.assertEqual((answer["answer"], answer["reused"]), ("佐藤さん", False))

    def test_a_call_is_broken_off_while_the_server_computes(self):
        released = threading.Event()

        class Slow(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                released.wait(10)

            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(released.set)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        model = InterruptibleChatModel(f"http://127.0.0.1:{server.server_port}")
        for _ in range(2):  # the second time shows that nothing is left over from the first
            model.begin_idle()
            started = time.monotonic()
            threading.Timer(0.3, model.interrupt).start()
            with self.assertRaises(Interrupted):
                model.complete(KIND, "質問: ?")
            model.end_idle()
            self.assertTrue(0.25 < time.monotonic() - started < 2)

    def test_an_interrupted_thought_goes_on_where_it_stopped(self):
        _, loop = self.open(Model())
        loop.run("「倉庫」の責任者の内線は?")
        model, complete, broken = loop.model, loop.model.complete, []
        model.calls.clear()

        def once(prompt, user):
            if len(model.calls) == 1 and not broken:
                broken.append(user)
                raise InterruptedError
            return complete(prompt, user)
        model.complete = once
        with self.assertRaises(InterruptedError):
            loop.think(loop.next_thought())
        self.assertIs(loop.model, model)
        loop.think(loop.next_thought())
        self.assertIsNone(loop.next_thought())
        asked = [(prompt.rule, user) for prompt, user in model.calls]
        self.assertEqual(len(asked), len(set(asked)))

    def test_the_latest_kind_of_question_and_what_it_was_about_come_first(self):
        _, loop = self.open(Model())
        loop.memory.add_records([{"date": "2026-01-13", "text": "「本社」の責任者は「店舗」と同じ鈴木さん。"}])
        loop.run("「倉庫」の責任者の内線は?")
        loop.run("「倉庫」の責任者は?")
        self.assertEqual(loop.next_thought().question, "「店舗」の責任者は?")
        loop.focus = [k for k, r in loop.memory.records.items() if r["text"].startswith("「本社」")]
        loop.think(loop.next_thought())
        self.assertEqual(loop.next_thought().question, "「本社」の責任者は?")


class Server(ThreadingHTTPServer):
    """Replies like llama-server. Idle calls hang until the client goes away."""
    daemon_threads = True

    def __init__(self, hang):
        self.hang, self.model = hang, Model()
        self.waiting, self.gone = threading.Event(), threading.Event()
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = body["messages"][0]["content"], body["messages"][-1]["content"]
        prompt = next(p for p in (KIND, READ, HAPPENED, REPHRASE) if p.rule == system)
        if self.server.hang and "店舗" in user and prompt is READ:
            self.server.waiting.set()
            if self.rfile.read(1) == b"":
                self.server.gone.set()
            return
        content = json.dumps(self.server.model.complete(prompt, user), ensure_ascii=False)
        reply = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


class ResidentMindTests(Folder):
    def start(self, hang=False, **options):
        server = Server(hang)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        options.setdefault("may_think", lambda: True)
        mind = ResidentMind(self.journal, InterruptibleChatModel(f"http://127.0.0.1:{server.server_port}", 20), **options)
        self.addCleanup(mind.close)
        return server, mind

    def wait(self, mind, state):
        deadline = time.monotonic() + 20
        while mind.state != state:
            self.assertLess(time.monotonic(), deadline, mind.state)
            time.sleep(0.01)

    def test_a_question_breaks_off_an_idle_thought(self):
        server, mind = self.start(hang=True)
        mind.remember(RECORDS).result(20)
        self.assertEqual(mind.ask("「倉庫」の責任者は?").result(20)["answer"], "佐藤さん")
        self.assertTrue(server.waiting.wait(20))  # now thinking about 店舗
        started = time.monotonic()
        self.assertEqual(mind.ask("佐藤さんの内線は?").result(20)["answer"], "1111")
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(server.gone.wait(5))  # the server was told to stop computing

    def test_thinks_until_every_likely_question_is_answered_and_wakes_for_a_new_record(self):
        server, mind = self.start()
        mind.remember(RECORDS).result(20)
        mind.ask("「倉庫」の責任者は?").result(20)
        self.wait(mind, "resting")
        self.assertEqual(mind.thoughts, 1)
        server.model.calls.clear()
        self.assertEqual(mind.ask("「店舗」の責任者は?").result(20)["answer"], "鈴木さん")
        self.assertEqual(server.model.calls, [])
        mind.remember([CHANGE]).result(20)
        self.wait(mind, "resting")
        self.assertEqual(mind.thoughts, 2)
        server.model.calls.clear()
        self.assertEqual(mind.ask("「店舗」の責任者は?").result(20)["answer"], "佐藤さん")
        self.assertEqual(server.model.calls, [])

    def test_answers_but_does_not_think_ahead_on_battery(self):
        _, mind = self.start(may_think=lambda: False)
        mind.remember(RECORDS).result(20)
        self.assertEqual(mind.ask("「倉庫」の責任者は?").result(20)["answer"], "佐藤さん")
        self.wait(mind, "saving power")
        self.assertEqual(mind.thoughts, 0)

    def test_a_failed_question_reaches_the_caller_and_the_mind_goes_on(self):
        server, mind = self.start(may_think=lambda: False)
        mind.remember(RECORDS).result(20)
        complete = server.model.complete
        server.model.complete = lambda *_: {"answer": None}
        with self.assertRaises(Exception):
            mind.ask("「倉庫」の責任者は?").result(20)
        server.model.complete = complete
        self.assertEqual(mind.ask("「倉庫」の責任者は?").result(20)["answer"], "佐藤さん")

    def test_closing_breaks_off_the_thought_and_refuses_questions(self):
        server, mind = self.start(hang=True)
        mind.remember(RECORDS).result(20)
        mind.ask("「倉庫」の責任者は?").result(20)
        self.assertTrue(server.waiting.wait(20))
        started = time.monotonic()
        mind.close()
        self.assertLess(time.monotonic() - started, 5)
        with self.assertRaises(RuntimeError):
            mind.ask("「倉庫」の責任者は?")


if __name__ == "__main__":
    unittest.main()
