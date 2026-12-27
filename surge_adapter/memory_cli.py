"""Command line for the long-term memory: add notes, search them, ask questions, see what changed."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from surge_adapter import local_runtime
from surge_adapter.local_runtime import LocalRuntimeError
from surge_adapter.long_term_memory import (
    BigramIndex, EmbeddingIndex, LocalServerError, LongTermMemory, ServerEmbedder, answer, open_store)
from surge_adapter.memory_changes import CONFLICT
from surge_adapter.packet_ingest import PacketRejected


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="surge-memory", description=__doc__)
    parser.add_argument("--store", type=Path, default=Path.home() / ".surge" / "memory.journal",
                        help="where notes are kept (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="store notes")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("text", nargs="?")
    source.add_argument("--file", type=Path, help="UTF-8 text file with one note per line")
    add.add_argument("--date", default=date.today().isoformat(), help="YYYY-MM-DD (default: today)")
    changes = commands.add_parser("changes", help="show what changed and where notes disagree")
    changes.add_argument("word", nargs="?", default="", help="only subjects or notes containing this word")
    for name, description in (("search", "show the most related notes"),
                              ("ask", "answer from the most related notes with the local LLM")):
        command = commands.add_parser(name, help=description)
        command.add_argument("question")
        command.add_argument("--limit", type=int, default=3, choices=range(1, 21), metavar="1-20")
        command.add_argument("--embedding-url", help="use this embedding server instead of the built-in one")
        command.add_argument("--lexical", action="store_true",
                             help="match by shared characters, without the embedding server")
        if name == "ask":
            command.add_argument("--chat-url", help="use this chat server instead of the built-in one")
    commands.add_parser("setup", help="download the local models (about 1.3 or 2.8 GB, once)")
    commands.add_parser("doctor", help="show what is installed and what is missing")
    commands.add_parser("start", help="load the local models now, so the first question is quick")
    commands.add_parser("stop", help="stop the local models and free their memory")
    bench = commands.add_parser("bench", help="measure speed and memory use on this PC")
    bench.add_argument("--output", type=Path, default=Path("surge-bench.json"))
    bench.add_argument("--notes", type=int, default=1000, help="how many made-up notes to use")
    return parser


def _doctor() -> int:
    pc = local_runtime.machine()
    lacking = local_runtime.missing()
    print(f"CPU: {pc['cpu']}\nメモリ: {pc['memory_mib']} MiB（空き {pc['available_memory_mib']} MiB）\n"
          f"OS: {pc['os']}\nPython: {pc['python']}\n"
          f"回答用のモデル: {local_runtime.model_path('chat').name}\n"
          f"モデルの場所: {local_runtime.home() / 'downloads'}\n"
          f"llama-server: {local_runtime.server_command() or 'なし'}")
    for role in local_runtime.ROLES:
        print(f"{role}: {'起動中' if local_runtime.running(role) else '停止中'}")
    print(f"不足: {', '.join(lacking)}。surge-memory setup を実行してください。" if lacking else "準備は完了しています。")
    return 1 if lacking else 0


def _run(args: argparse.Namespace) -> int:
    if args.command == "setup":
        size = local_runtime.download_size()
        print(f"回答用のモデル: {local_runtime.model_path('chat').name}")
        if "SURGE_CHAT_MODEL" not in os.environ and local_runtime.pinned_model("chat") is local_runtime.SMALL_CHAT_MODEL:
            print("4Bのモデルも選べます。正解率は上がりますが、約3 GBのメモリを使い、1問の時間は約2倍です。\n"
                  "選ぶ場合は、set SURGE_CHAT_MODEL=4B を実行してから、もう一度 surge-memory setup を実行します。"
                  if sys.platform == "win32" else "SURGE_CHAT_MODEL=4B を指定すると、4Bのモデルも選べます。")
        print(f"約{size / 1e9:.1f} GBを取得します。" if size else "取得済みのファイルを確認します。")
        local_runtime.setup()
        print("準備が完了しました。次のように使います。\n"
              '  surge-memory add "経費精算の締め日は毎月25日"\n'
              '  surge-memory ask "経費精算はいつまで?"')
        return 0
    if args.command == "doctor":
        return _doctor()
    if args.command == "start":
        local_runtime.ensure("embedding")
        # One throwaway question makes the model read its fixed instructions.
        answer("準備", [{"date": "2026-01-01", "text": "準備"}], local_runtime.ensure("chat"))
        print("質問できます。")
        return 0
    if args.command == "stop":
        print(f"{local_runtime.stop()}個のローカルモデルを停止しました。")
        return 0
    if args.command == "bench":
        from surge_adapter.memory_bench import run
        run(args.output, args.notes)
        return 0
    args.store.parent.mkdir(parents=True, exist_ok=True)
    if args.command == "add":
        lines = (args.file.read_text(encoding="utf-8-sig").splitlines() if args.file else [args.text])
        notes = [{"date": args.date, "text": line} for line in lines if line.strip()]
        with open_store(args.store) as core:
            memory = LongTermMemory(core)
            known = set(memory.records)
            print(f"{memory.add_records(notes)}件を保存しました（合計{len(memory.records)}件）。")
            for change in memory.changes.changes:
                if not {change.old.record, change.new.record} <= known:
                    print(change.describe())
        return 0
    if args.command == "changes":
        with open_store(args.store) as core:
            log = LongTermMemory(core).changes
        disputed = log.open_conflicts()
        shown = [c for c in log.changes if (c.kind != CONFLICT or c in disputed)
                 and any(args.word in text for text in (c.old.subject, c.new.subject, c.old.text, c.new.text))]
        for change in sorted(shown, key=lambda c: (c.old.subject, c.new.day, c.old.day)):
            print(change.describe())
        if not shown:
            print("変更や食い違いは見つかりませんでした。")
        return 0
    index = BigramIndex() if args.lexical else EmbeddingIndex(
        ServerEmbedder(args.embedding_url or local_runtime.ensure("embedding")), f"{args.store}.vectors.sqlite")
    try:
        with open_store(args.store) as core:
            memory = LongTermMemory(core, index)
            notes = memory.with_changes(memory.search(args.question, args.limit), args.question)
            disputes = memory.disputes
    finally:
        index.close()
    if args.command == "ask":
        reply = answer(args.question, notes, args.chat_url or local_runtime.ensure("chat"))
        print(reply["answer"] if reply["found"] else "メモの中に答えが見つかりませんでした。")
        for change in disputes(notes, reply["answer"]):
            print("注意: " + change.describe())
        print("\n参照したメモ:" if reply["found"] else "\n関連しそうなメモ:")
    for note in notes:
        print(f"- [{note['date']}] {note['text']}")
    return 0


def _explain(code: str, store: Path) -> str:
    damaged = ("JOURNAL_CHECKSUM_MISMATCH", "JOURNAL_FRAME_LENGTH_INVALID", "JOURNAL_HEADER_INVALID",
               "JOURNAL_RECORD_TYPE_INVALID", "JOURNAL_COMMIT_INVARIANT_FAILED")
    if code.startswith(damaged):
        return (f"メモの保存ファイルが壊れています: {store}\n"
                "ファイルは変更していません。バックアップがあれば、このファイルを別の場所に移してから、"
                f"同じ名前で戻してください。\n詳細: {code}")
    return code


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # a redirected Japanese console cannot show every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return _run(args)
    except PacketRejected as exc:
        print(f"エラー: {_explain(str(exc), args.store)}", file=sys.stderr)
        return 1
    except (LocalRuntimeError, LocalServerError, OSError, ValueError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
