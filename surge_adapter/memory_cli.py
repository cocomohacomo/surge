"""Command line for the long-term memory: add notes, search them, ask questions."""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from surge_adapter.long_term_memory import (
    BigramIndex, EmbeddingIndex, LocalServerError, LongTermMemory, ServerEmbedder, answer)
from surge_adapter.packet_ingest import PacketRejected
from surge_adapter.semantic_core_bridge import SemanticCoreBridge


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
    for name, description in (("search", "show the most related notes"),
                              ("ask", "answer from the most related notes with the local LLM")):
        command = commands.add_parser(name, help=description)
        command.add_argument("question")
        command.add_argument("--limit", type=int, default=3, choices=range(1, 21), metavar="1-20")
        command.add_argument("--embedding-url", default="http://127.0.0.1:8081")
        command.add_argument("--lexical", action="store_true",
                             help="match by shared characters, without the embedding server")
        if name == "ask":
            command.add_argument("--chat-url", default="http://127.0.0.1:8080")
    return parser


def _run(args: argparse.Namespace) -> int:
    args.store.parent.mkdir(parents=True, exist_ok=True)
    if args.command == "add":
        lines = (args.file.read_text(encoding="utf-8-sig").splitlines() if args.file else [args.text])
        notes = [{"date": args.date, "text": line} for line in lines if line.strip()]
        with SemanticCoreBridge(args.store) as core:
            memory = LongTermMemory(core)
            print(f"{memory.add_records(notes)}件を保存しました（合計{len(memory.records)}件）。")
        return 0
    index = BigramIndex() if args.lexical else EmbeddingIndex(
        ServerEmbedder(args.embedding_url), f"{args.store}.vectors.sqlite")
    try:
        with SemanticCoreBridge(args.store) as core:
            notes = LongTermMemory(core, index).search(args.question, args.limit)
    finally:
        index.close()
    if args.command == "ask":
        reply = answer(args.question, notes, args.chat_url)
        print(reply["answer"] if reply["found"] else "メモの中に答えが見つかりませんでした。")
        print("\n参照したメモ:")
    for note in notes:
        print(f"- [{note['date']}] {note['text']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(_parser().parse_args(argv))
    except (LocalServerError, PacketRejected, OSError, ValueError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
