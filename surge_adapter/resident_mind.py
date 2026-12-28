"""Keeps a small LLM thinking while nobody asks, and turns it to a question at once.

One thread owns the memory and does one thing at a time: a question, a new
record, or the next idle thought. A question or a record breaks off the thought
in progress, down to the model call being computed; the thought is taken up
again afterwards, starting with what the question was about.
"""
from __future__ import annotations

import http.client
import json
import queue
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from surge_adapter.prepared_thoughts import PreparedLoop
from surge_adapter.semantic_core_bridge import SemanticCoreBridge
from surge_adapter.thought_loop import LocalChatModel
from surge_adapter.thought_memory import ThoughtMemory

FOCUS_RECORDS = 20
RETRY_SECONDS = 30.0  # after a failed idle thought, such as a model server that is not running
POWER_CHECK_SECONDS = 60.0


class Interrupted(Exception):
    """An idle thought was broken off."""


@dataclass
class InterruptibleChatModel(LocalChatModel):
    """While `idle` is set, a call can be broken off from another thread with interrupt().

    Closing the connection makes llama-server stop computing the reply.
    """

    def __post_init__(self) -> None:
        self.idle = False
        self._lock = threading.Lock()
        self._connection: http.client.HTTPConnection | None = None
        self._stopped = False

    def begin_idle(self) -> None:
        with self._lock:
            self.idle, self._stopped = True, False

    def end_idle(self) -> None:
        with self._lock:
            self.idle = False

    def interrupt(self) -> None:
        with self._lock:
            self._stopped = True
            if self.idle and self._connection is not None and self._connection.sock is not None:
                try:
                    self._connection.sock.shutdown(2)
                except OSError:
                    pass  # already closed

    def _post(self, body: bytes) -> dict[str, Any]:
        address = urllib.parse.urlsplit(self.base_url)
        connection = http.client.HTTPConnection(address.hostname, address.port or 80, timeout=self.timeout)
        try:
            connection.connect()
            with self._lock:
                if self.idle and self._stopped:
                    raise Interrupted
                self._connection = connection
            connection.request("POST", address.path.rstrip("/") + "/v1/chat/completions", body,
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            content = response.read()
        except (OSError, http.client.HTTPException) as exc:
            if self.idle and self._stopped:
                raise Interrupted from exc
            raise
        finally:
            with self._lock:
                self._connection = None
            connection.close()
        if response.status != 200:
            raise ConnectionError(f"{response.status} {content[:300].decode('utf-8', 'replace')}")
        return json.loads(content)


def on_mains() -> bool:
    """False only when this PC is known to run on its battery."""
    if sys.platform == "win32":
        import ctypes

        class Power(ctypes.Structure):
            _fields_ = [("line", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                        ("saver", ctypes.c_ubyte), ("left", ctypes.c_uint32), ("full", ctypes.c_uint32)]
        power = Power()
        return not ctypes.WinDLL("kernel32").GetSystemPowerStatus(ctypes.byref(power)) or power.line != 0
    supplies = Path("/sys/class/power_supply")
    states = [p.read_text().strip() for p in supplies.glob("*/status")] if supplies.is_dir() else []
    return "Discharging" not in states


class ResidentMind:
    """`load` is the share of time spent on idle thoughts; 0.5 rests as long as it thinks."""

    def __init__(self, journal: str | Path, model: InterruptibleChatModel, load: float = 1.0,
                 may_think: Callable[[], bool] = on_mains):
        if not 0 < load <= 1:
            raise ValueError("MIND_LOAD_INVALID")
        self.model, self.state, self.thoughts = model, "starting", 0
        self._journal, self._load, self._may_think = journal, load, may_think
        self._stimuli: queue.Queue[tuple[str, Any, Future] | None] = queue.Queue()
        self._ready: Future = Future()
        self._thread = threading.Thread(target=self._live, name="surge-mind", daemon=True)
        self._thread.start()
        self._ready.result()

    def __enter__(self) -> ResidentMind:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def ask(self, question: str) -> Future:
        """Resolves to {"found", "answer", "run", "reused"}."""
        return self._stimulate("ask", question)

    def remember(self, records: list[dict[str, str]]) -> Future:
        """Resolves to the number of new {"date", "text"} records."""
        return self._stimulate("remember", records)

    def close(self) -> None:
        self._stimuli.put(None)
        self.model.interrupt()
        self._thread.join()

    def _stimulate(self, kind: str, value: Any) -> Future:
        if not self._thread.is_alive():
            raise RuntimeError("MIND_CLOSED")
        done: Future = Future()
        self._stimuli.put((kind, value, done))
        self.model.interrupt()
        return done

    # --- the thread ----------------------------------------------------------

    def _live(self) -> None:
        try:
            core = SemanticCoreBridge(self._journal)
        except Exception as exc:  # reported by the constructor
            self._ready.set_exception(exc)
            return
        with core:
            try:
                loop = PreparedLoop(self.model, ThoughtMemory(core))
            except Exception as exc:
                self._ready.set_exception(exc)
                return
            self._ready.set_result(None)
            pause: float | None = 0.0
            while True:
                try:
                    stimulus = self._stimuli.get(timeout=pause) if pause != 0 else self._stimuli.get_nowait()
                except queue.Empty:
                    pause = self._idle(loop)
                    continue
                if stimulus is None:
                    break
                self._respond(loop, *stimulus)
                self.model.calls.clear()  # a log of every call would grow for as long as this runs
                pause = 0.0
            self.state = "closed"
            while not self._stimuli.empty():
                left = self._stimuli.get_nowait()
                if left is not None:
                    left[2].set_exception(RuntimeError("MIND_CLOSED"))

    def _respond(self, loop: PreparedLoop, kind: str, value: Any, done: Future) -> None:
        self.state = "answering" if kind == "ask" else "remembering"
        try:
            if kind == "ask":
                loop.focus = loop.memory.search(value)[:FOCUS_RECORDS]
                result = loop.run(value)
            else:
                result = loop.memory.add_records(value)
        except Exception as exc:  # belongs to the caller; the mind goes on
            done.set_exception(exc)
        else:
            done.set_result(result)

    def _idle(self, loop: PreparedLoop) -> float | None:
        """Think one thought. Returns how long to rest; None rests until something happens."""
        if not self._may_think():
            self.state = "saving power"
            return POWER_CHECK_SECONDS
        self.model.begin_idle()
        try:
            if not self._stimuli.empty():  # arrived just before begin_idle()
                return 0.0
            thought = loop.next_thought()
            if thought is None:
                self.state = "resting"
                return None
            self.state, started = "thinking", time.monotonic()
            loop.think(thought)
            self.thoughts += 1
            return (time.monotonic() - started) * (1 / self._load - 1)
        except Interrupted:
            return 0.0
        except (OSError, http.client.HTTPException, ValueError) as exc:
            self.state = f"waiting: {exc}"
            return RETRY_SECONDS
        finally:
            self.model.end_idle()
            self.model.calls.clear()


def main() -> None:
    import argparse
    from datetime import date
    parser = argparse.ArgumentParser(description="起動している間、メモについて考え続けます。質問にはすぐ切り替えて答えます。")
    parser.add_argument("journal", help="メモを保存するファイル")
    parser.add_argument("--server", default="http://127.0.0.1:8080", help="llama-server の場所")
    parser.add_argument("--load", type=float, default=0.5, help="待機中に考える時間の割合 (0より大きく1以下)")
    args = parser.parse_args()
    print("「+ 」で始めるとメモを追加、「?」で状態、空行で終了。それ以外は質問として答えます。")
    with ResidentMind(args.journal, InterruptibleChatModel(args.server), args.load) as mind:
        while line := input("> ").strip():
            try:
                if line == "?":
                    print(f"{mind.state} (考えた数 {mind.thoughts})")
                elif line.startswith("+"):
                    mind.remember([{"date": date.today().isoformat(), "text": line[1:].strip()}]).result()
                else:
                    print(mind.ask(line).result()["answer"])
            except (OSError, ValueError) as exc:
                print(f"できませんでした: {exc}")


if __name__ == "__main__":
    main()
