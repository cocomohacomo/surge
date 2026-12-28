"""Make a GGUF chat model smaller by dropping tokens that Japanese and English text never needs.

A multilingual model keeps one row of weights per token, and a small model
spends a large part of its memory on them. The rows that stay are copied bit by
bit and no other weight changes. Text made only of kept tokens is split exactly
as before, so the model computes the same scores for them. Anything else, such
as Korean or Russian, still works but is spelled out in more, smaller tokens.
Most tokens written in kanji alone are Chinese words. --japanese drops those a
Japanese dictionary does not know.

    python -m surge_adapter.trim_vocabulary model.gguf smaller.gguf --english 4000 --japanese
"""
from __future__ import annotations

import argparse
import os
import re
import struct
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, BinaryIO

ENGLISH_TOKENS = 20_000  # tokens are numbered from common to rare; rarer English words are spelled out
REPLY_WORDS = {"answer", "path", "form", "pick", "words"}  # field names in the replies the thought loop asks for
NORMAL, UNUSED = 1, 5  # tokenizer.ggml.token_type
TOKEN_ROWS = ("token_embd.weight", "output.weight")
# ggml type -> (values per block, bytes per block)
BLOCKS = {0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 8: (32, 34), 10: (256, 84), 11: (256, 110),
          12: (256, 144), 13: (256, 176), 14: (256, 210), 18: (256, 98), 21: (256, 110), 22: (256, 82),
          23: (256, 136), 30: (1, 2), 42: (64, 18)}
STRING, ARRAY = 8, 9
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


# --- the file format -------------------------------------------------------

def _read(stream: BinaryIO, code: str) -> Any:
    return struct.unpack("<" + code, stream.read(struct.calcsize("<" + code)))[0]


def _read_value(stream: BinaryIO, kind: int) -> Any:
    """Arrays come back as (kind of element, list)."""
    if kind == STRING:
        return stream.read(_read(stream, "Q"))
    if kind == ARRAY:
        element, count = _read(stream, "I"), _read(stream, "Q")
        if element in SCALARS:
            code = f"<{count}{SCALARS[element]}"
            return element, list(struct.unpack(code, stream.read(struct.calcsize(code))))
        return element, [_read_value(stream, element) for _ in range(count)]
    return _read(stream, SCALARS[kind])


def _pack_value(kind: int, value: Any) -> bytes:
    if kind == STRING:
        return struct.pack("<Q", len(value)) + value
    if kind == ARRAY:
        element, items = value
        body = (struct.pack(f"<{len(items)}{SCALARS[element]}", *items) if element in SCALARS
                else b"".join(_pack_value(element, item) for item in items))
        return struct.pack("<IQ", element, len(items)) + body
    return struct.pack("<" + SCALARS[kind], value)


def read_header(stream: BinaryIO) -> tuple[dict[str, tuple[int, Any]], list[dict[str, Any]], int]:
    """Return (metadata, tensors, where tensor data starts)."""
    if stream.read(4) != b"GGUF" or _read(stream, "I") != 3:
        raise ValueError("GGUF_VERSION_UNSUPPORTED")
    tensor_count, value_count = _read(stream, "Q"), _read(stream, "Q")
    values = {}
    for _ in range(value_count):
        name, kind = _read_value(stream, STRING).decode(), _read(stream, "I")
        values[name] = (kind, _read_value(stream, kind))
    tensors = []
    for _ in range(tensor_count):
        name = _read_value(stream, STRING).decode()
        shape = [_read(stream, "Q") for _ in range(_read(stream, "I"))]
        tensors.append({"name": name, "shape": shape, "type": _read(stream, "I"), "offset": _read(stream, "Q")})
    align = values.get("general.alignment", (4, 32))[1]
    return values, tensors, _padded(stream.tell(), align)


def _padded(size: int, align: int) -> int:
    return (size + align - 1) // align * align


# --- choosing tokens -------------------------------------------------------

def _byte_letters() -> dict[str, int]:
    """The printable letters that byte-level BPE vocabularies write bytes with."""
    plain = [*range(33, 127), *range(161, 173), *range(174, 256)]
    others = [b for b in range(256) if b not in plain]
    return {chr(b): b for b in plain} | {chr(256 + n): b for n, b in enumerate(others)}


LETTERS = _byte_letters()


def japanese_words() -> Callable[[str], bool]:
    """Tells Japanese words written in kanji from Chinese ones, which make up most of such tokens."""
    from janome.tokenizer import Tokenizer  # only needed while a model is being made smaller
    dictionary = Tokenizer()

    def is_word(text: str) -> bool:
        whole = list(dictionary.tokenize(text))
        if len(whole) == 1 and whole[0].node_type != "UNKNOWN":
            return True
        rest = text.lstrip("第各新全約同本一二三四五六七八九十百千万億円年月日時分件回")
        parts = list(dictionary.tokenize(rest)) if rest else []
        if not parts or all(p.node_type != "UNKNOWN" for p in parts) and (
                len(parts) == 1 or len(parts[0].surface) > 1 and sum(len(p.surface) == 1 for p in parts) < 2):
            return True
        return any(len(list(dictionary.tokenize(text + end))) == 1 for end in "うくぐすつぶむるい")  # 手伝(う)
    return is_word


def is_wanted(number: int, token: str, english: int = ENGLISH_TOKENS,
              is_word: Callable[[str], bool] | None = None) -> bool:
    """Parts of characters, Japanese text, and common English."""
    try:
        text = bytes(LETTERS[c] for c in token).decode("utf-8")
    except (KeyError, UnicodeDecodeError):
        return True
    if text.isascii():
        # Replies are JSON. Without tokens such as '{"' the model lays them out differently, and answers worse.
        if text.strip() in REPLY_WORDS or re.fullmatch(r'[\[\]{}":, \n]+', text):
            return True
        if text.isupper() and text.isalpha() and len(text) < 5:  # abbreviations
            return number < 2 * ENGLISH_TOKENS
        return number < english or number < ENGLISH_TOKENS and not re.search("[A-Za-z0-9]", text)
    if re.search("[\u0370-\u052f]", text) and len(text) > 1:  # Greek and Cyrillic words
        return False
    try:
        text.encode("cp932")  # what Japanese Windows can write
    except UnicodeEncodeError:
        return False
    return is_word is None or re.fullmatch("[一-龠々]{2,}", text) is None or is_word(text)


def choose(tokens: list[str], types: list[int], merges: list[str], english: int = ENGLISH_TOKENS,
           is_word: Callable[[str], bool] | None = None) -> list[int]:
    """Numbers of the tokens to keep: special ones, wanted ones, and every step that builds them."""
    number = {token: n for n, token in enumerate(tokens)}
    built_from = {}
    for merge in merges:  # the first merge that yields a token is the one that is used
        left, right = merge.split(" ")
        built_from.setdefault(left + right, []).append((left, right))
    keep = {n for n, (token, kind) in enumerate(zip(tokens, types))
            if kind not in (NORMAL, UNUSED) or kind == NORMAL and (len(token) == 1 or is_wanted(n, token, english, is_word))}
    todo = [tokens[n] for n in keep if types[n] == NORMAL]
    while todo:
        for pair in built_from.get(todo.pop(), ()):
            for part in pair:
                if number[part] not in keep:
                    keep.add(number[part])
                    todo.append(part)
    return sorted(keep)


# --- writing the smaller file ----------------------------------------------

def _copy(source: BinaryIO, target: BinaryIO, size: int) -> None:
    while size:
        chunk = source.read(min(size, 1 << 22))
        if not chunk:
            raise ValueError("GGUF_TRUNCATED")
        target.write(chunk)
        size -= len(chunk)


def _runs(numbers: Iterable[int]) -> list[list[int]]:
    """[3, 4, 5, 9] -> [[3, 3], [9, 1]]: start and length of neighbours."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == sum(runs[-1]):
            runs[-1][1] += 1
        else:
            runs.append([n, 1])
    return runs


def trim(source_path: str | Path, target_path: str | Path, english: int = ENGLISH_TOKENS,
         is_word: Callable[[str], bool] | None = None) -> dict[str, int]:
    """Write the smaller model. Returns token counts and file sizes before and after."""
    with open(source_path, "rb") as source:
        values, tensors, start = read_header(source)
        if values.get("tokenizer.ggml.model", (0, b""))[1] != b"gpt2":
            raise ValueError("GGUF_TOKENIZER_UNSUPPORTED")
        tokens = [t.decode() for t in values["tokenizer.ggml.tokens"][1][1]]
        types = values["tokenizer.ggml.token_type"][1][1]
        merges = [m.decode() for m in values["tokenizer.ggml.merges"][1][1]]
        keep = choose(tokens, types, merges, english, is_word)
        renumbered = {old: new for new, old in enumerate(keep)}
        kept = {tokens[n] for n in keep}

        for name, (kind, value) in list(values.items()):
            if kind == ARRAY and name.startswith("tokenizer.ggml.") and len(value[1]) == len(tokens):
                values[name] = (kind, (value[0], [value[1][n] for n in keep]))
            elif re.fullmatch(r"tokenizer\.ggml\..*_token_id", name):
                if value in renumbered:
                    values[name] = (kind, renumbered[value])
                else:
                    del values[name]
            elif re.fullmatch(r"tokenizer\.ggml\..*_token_ids", name):
                values[name] = (kind, (value[0], [renumbered[n] for n in value[1] if n in renumbered]))
            elif name.endswith(".vocab_size"):
                values[name] = (kind, len(keep))
        values["tokenizer.ggml.merges"] = (ARRAY, (STRING, [
            m.encode() for m in merges if m.replace(" ", "") in kept and kept.issuperset(m.split(" "))]))

        align = values.get("general.alignment", (4, 32))[1]
        end = os.path.getsize(source_path) - start
        ends = {}
        for tensor in sorted(tensors, key=lambda t: -t["offset"]):
            ends[tensor["name"]], end = end, tensor["offset"]
        header, offset, plan = [], 0, []
        for tensor in tensors:
            shape, pieces = tensor["shape"], [(tensor["offset"], ends[tensor["name"]] - tensor["offset"])]
            if tensor["name"] in TOKEN_ROWS:
                if shape[1] != len(tokens) or tensor["type"] not in BLOCKS:
                    raise ValueError("GGUF_TOKEN_ROWS_UNSUPPORTED")
                values_per_block, size = BLOCKS[tensor["type"]]
                row = shape[0] // values_per_block * size
                shape = [shape[0], len(keep)]
                pieces = [(tensor["offset"] + first * row, count * row) for first, count in _runs(keep)]
            header.append(_pack_value(STRING, tensor["name"].encode()) + struct.pack(
                f"<I{len(shape)}QIQ", len(shape), *shape, tensor["type"], offset))
            size = sum(count for _, count in pieces)
            plan.append((pieces, _padded(size, align) - size))
            offset += _padded(size, align)

        part = Path(target_path).with_name(Path(target_path).name + ".part")
        with open(part, "wb") as target:
            target.write(b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(values)))
            for name, (kind, value) in values.items():
                target.write(_pack_value(STRING, name.encode()) + struct.pack("<I", kind) + _pack_value(kind, value))
            target.write(b"".join(header))
            target.write(bytes(_padded(target.tell(), align) - target.tell()))
            for pieces, padding in plan:
                for first, size in pieces:
                    source.seek(start + first)
                    _copy(source, target, size)
                target.write(bytes(padding))
    part.replace(target_path)
    return {"tokens_before": len(tokens), "tokens_after": len(keep),
            "bytes_before": os.path.getsize(source_path), "bytes_after": os.path.getsize(target_path)}


def main() -> None:
    parser = argparse.ArgumentParser(description="日本語と英語で使わない語彙を外して、GGUFモデルを小さくします。")
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--english", type=int, default=ENGLISH_TOKENS, help="英語の語彙を番号の小さい順にどこまで残すか")
    parser.add_argument("--japanese", action="store_true",
                        help="日本語の辞書にない漢字だけの語 (多くは中国語) も外す。pip install janome が必要")
    args = parser.parse_args()
    if Path(args.source).resolve() == Path(args.target).resolve():
        parser.error("元のファイルとは別の名前を指定してください。")
    result = trim(args.source, args.target, args.english, japanese_words() if args.japanese else None)
    print(f"語彙 {result['tokens_before']:,} → {result['tokens_after']:,}、"
          f"{result['bytes_before'] / 1e6:,.0f} MB → {result['bytes_after'] / 1e6:,.0f} MB")


if __name__ == "__main__":
    main()
