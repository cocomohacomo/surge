"""Speed and memory of the long-term memory on this PC, with made-up notes.

The report holds no personal notes, user name or PC name.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from statistics import median
from typing import Any, Callable

from surge_adapter import local_runtime
from surge_adapter.long_term_memory import (
    BigramIndex, EmbeddingIndex, LongTermMemory, ServerEmbedder, answer)
from surge_adapter.semantic_core_bridge import SemanticCoreBridge

FACTS = (("営業部の定例会議は毎週火曜日の10時から第2会議室で行う。", "営業部の定例会議は何曜日?", "火曜"),
         ("経費精算の締め日は毎月25日で、領収書の原本を添える。", "経費精算はいつまで?", "25"),
         ("新しい複合機の保守窓口は内線4182。", "複合機が壊れたときの内線番号は?", "4182"),
         ("青葉商事への見積書は佐藤さんが担当している。", "青葉商事の見積もりは誰の担当?", "佐藤"),
         ("社員証をなくしたときは総務部に連絡する。", "社員証を紛失したらどこに連絡する?", "総務"))


def _notes(count: int) -> list[dict[str, str]]:
    places = ("品川", "大阪", "名古屋", "福岡", "札幌", "仙台", "広島")
    subjects = ("在庫の確認", "契約書の更新", "採用面接", "展示会の準備", "システムの点検")
    texts = [fact for fact, _, _ in FACTS]
    # Owners, deadlines, times and places give change detection values to compare.
    kinds = (
        lambda i: f"{places[i % 7]}支店の{subjects[i % 5]}について、案件{i}番の打ち合わせを{i % 12 + 1}月に行った。",
        lambda i: f"案件{i}番の担当は社員{i % 40}で、期限は{i % 12 + 1}月{i % 28 + 1}日です。",
        lambda i: f"案件{i // 8}番の期限は{i % 12 + 1}月{i % 28 + 1}日に変わりました。",
        lambda i: f"{places[i % 7]}支店の{subjects[i % 5]}は{i % 28 + 1}日の{i % 9 + 9}時から、会議室{i % 6 + 3}で行う。")
    texts += [kinds[i % 4](i) for i in range(count - len(texts))]
    return [{"date": "2026-01-01", "text": text} for text in texts]


def _timed(action: Callable[[], Any]) -> tuple[Any, float]:
    started = time.perf_counter()
    value = action()
    return value, round(time.perf_counter() - started, 3)


def run(output: Path, count: int = 1000) -> dict[str, Any]:
    if count < len(FACTS):
        raise ValueError("BENCH_NOTES_TOO_FEW")
    notes = _notes(count)
    local_runtime.stop()  # measure a cold start
    seconds: dict[str, float] = {}
    report: dict[str, Any] = {"machine": local_runtime.machine(),
                              "chat_model": local_runtime.model_path("chat").name, "notes": count, "seconds": seconds}
    print(f"{count}件の架空のメモで計測します。数分かかります。")
    # Beside the real notes: a temporary folder may be kept in memory, which hides disk waits.
    local_runtime.home().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bench-", dir=local_runtime.home()) as folder:
        store = Path(folder) / "bench.journal"
        with SemanticCoreBridge(store) as core:
            _, seconds["store_all_notes"] = _timed(lambda: LongTermMemory(core).add_records(notes))
        with SemanticCoreBridge(store) as core:
            _, seconds["reopen_notes"] = _timed(lambda: LongTermMemory(core, BigramIndex()))
        url, seconds["start_embedding_model"] = _timed(lambda: local_runtime.ensure("embedding"))
        index = EmbeddingIndex(ServerEmbedder(url), Path(folder) / "vectors.sqlite")
        try:
            with SemanticCoreBridge(store) as core:
                memory = LongTermMemory(core, index)
                _, seconds["embed_all_notes"] = _timed(lambda: memory.search("準備"))
                searches = [_timed(lambda q=question: memory.search(q)) for _, question, _ in FACTS]
        finally:
            index.close()
    seconds["search_median"] = median(elapsed for _, elapsed in searches)
    chat, seconds["start_chat_model"] = _timed(lambda: local_runtime.ensure("chat"))
    replies = [_timed(lambda q=question, n=found: answer(q, n, chat))
               for (_, question, _), (found, _) in zip(FACTS, searches)]
    seconds["first_answer"] = replies[0][1]
    seconds["answer_median"] = median(elapsed for _, elapsed in replies[1:])
    report["answers"] = [{"question": question, "answer": reply["answer"], "correct": expected in reply["answer"]}
                         for (_, question, expected), (reply, _) in zip(FACTS, replies)]
    report["peak_memory_mib"] = {"surge": local_runtime.peak_memory_mib(os.getpid())}
    for role in local_runtime.ROLES:
        state = local_runtime.running(role)
        report["peak_memory_mib"][role] = state and local_runtime.peak_memory_mib(state["pid"])
    output.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"結果を {output.resolve()} に保存しました。")
    return report
