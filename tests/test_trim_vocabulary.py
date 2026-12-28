import pathlib
import struct
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from surge_adapter import trim_vocabulary as tv  # noqa: E402

BYTE = {b: letter for letter, b in tv.LETTERS.items()}
ALIGN = 32


def spell(text):
    return "".join(BYTE[b] for b in text.encode())


def bpe(text, tokens, merges):
    """Byte-level BPE: always apply the earliest merge there is."""
    ranks = {tuple(m.split(" ")): n for n, m in enumerate(merges)}
    parts = list(spell(text))
    while True:
        best = min(((ranks[p], i) for i, p in enumerate(zip(parts, parts[1:])) if p in ranks), default=None)
        if best is None:
            assert set(parts) <= set(tokens)
            return parts
        parts[best[1]:best[1] + 2] = ["".join(parts[best[1]:best[1] + 2])]


def vocabulary():
    tokens, merges = [BYTE[b] for b in range(256)], []

    def learn(word):
        parts = bpe(word, tokens, merges)
        while len(parts) > 1:
            merges.append(f"{parts[0]} {parts[1]}")
            if parts[0] + parts[1] not in tokens:
                tokens.append(parts[0] + parts[1])
            parts = bpe(word, tokens, merges)
    for word in ("納", "期", "納期", "の納期", "due", "уже", "안녕", "们", "我们", " due date"):
        learn(word)
    types = [1] * len(tokens) + [3, 5]
    return tokens + ["<|end|>", "[PAD]"], types, merges


def write_model(path, tokens, types, merges, row_type=8, width=32):
    size = tv.BLOCKS[row_type][1] * width // tv.BLOCKS[row_type][0]
    rows = b"".join(struct.pack("<H", n) * (size // 2) for n in range(len(tokens)))
    other = bytes(range(100))
    values = {
        "general.architecture": (8, b"toy"), "toy.vocab_size": (4, len(tokens)), "toy.scale": (6, 0.5),
        "tokenizer.ggml.model": (8, b"gpt2"),
        "tokenizer.ggml.tokens": (9, (8, [t.encode() for t in tokens])),
        "tokenizer.ggml.token_type": (9, (5, types)),
        "tokenizer.ggml.merges": (9, (8, [m.encode() for m in merges])),
        "tokenizer.ggml.eos_token_id": (4, tokens.index("<|end|>")),
        "tokenizer.ggml.padding_token_id": (4, tokens.index("[PAD]"))}
    tensors = [("other.weight", [25], 0, other), ("token_embd.weight", [width, len(tokens)], row_type, rows),
               ("last.weight", [25], 0, other[::-1])]
    with open(path, "wb") as out:
        out.write(b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(values)))
        for name, (kind, value) in values.items():
            out.write(tv._pack_value(8, name.encode()) + struct.pack("<I", kind) + tv._pack_value(kind, value))
        offset = 0
        for name, shape, kind, data in tensors:
            out.write(tv._pack_value(8, name.encode())
                      + struct.pack(f"<I{len(shape)}QIQ", len(shape), *shape, kind, offset))
            offset += tv._padded(len(data), ALIGN)
        out.write(bytes(tv._padded(out.tell(), ALIGN) - out.tell()))
        for *_, data in tensors:
            out.write(data + bytes(tv._padded(len(data), ALIGN) - len(data)))
    return rows, other, size


class TrimVocabularyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.tokens, self.types, self.merges = vocabulary()

    def trim(self):
        source, target = self.folder / "a.gguf", self.folder / "b.gguf"
        self.rows, self.other, self.size = write_model(source, self.tokens, self.types, self.merges)
        result = tv.trim(source, target)
        with open(target, "rb") as stream:
            values, tensors, start = tv.read_header(stream)
        return result, values, tensors, target.read_bytes()[start:]

    def test_japanese_and_english_stay_and_other_languages_go(self):
        keep = {self.tokens[n] for n in tv.choose(self.tokens, self.types, self.merges)}
        for word in ("納", "納期", "の納期", "due", " due date"):
            self.assertIn(spell(word), keep)
        for word in ("уже", "안녕", "们", "我们"):
            self.assertNotIn(spell(word), keep)
        self.assertLessEqual({BYTE[b] for b in range(256)}, keep)
        self.assertIn("<|end|>", keep)
        self.assertNotIn("[PAD]", keep)

    def test_text_is_split_as_before_and_anything_can_still_be_written(self):
        _, values, _, _ = self.trim()
        tokens = [t.decode() for t in values["tokenizer.ggml.tokens"][1][1]]
        merges = [m.decode() for m in values["tokenizer.ggml.merges"][1][1]]
        for text in ("倉庫の納期", "the due date", "期納", "納期 due"):
            self.assertEqual(bpe(text, tokens, merges), bpe(text, self.tokens, self.merges))
        self.assertEqual("".join(bpe("안녕 уже", tokens, merges)), spell("안녕 уже"))

    def test_rows_follow_their_tokens_and_other_weights_are_untouched(self):
        result, values, tensors, data = self.trim()
        tokens = [t.decode() for t in values["tokenizer.ggml.tokens"][1][1]]
        by_name = {t["name"]: t for t in tensors}
        rows = by_name["token_embd.weight"]
        self.assertEqual(rows["shape"], [32, len(tokens)])
        for new, token in enumerate(tokens):
            at = rows["offset"] + new * self.size
            old = self.tokens.index(token)
            self.assertEqual(data[at:at + self.size], self.rows[old * self.size:(old + 1) * self.size])
        for name, content in (("other.weight", self.other), ("last.weight", self.other[::-1])):
            at = by_name[name]["offset"]
            self.assertEqual(at % ALIGN, 0)
            self.assertEqual(data[at:at + 100], content)
        self.assertEqual(result["tokens_after"], len(tokens))

    def test_metadata_points_at_the_new_numbers(self):
        _, values, _, _ = self.trim()
        tokens = [t.decode() for t in values["tokenizer.ggml.tokens"][1][1]]
        self.assertEqual(tokens[values["tokenizer.ggml.eos_token_id"][1]], "<|end|>")
        self.assertNotIn("tokenizer.ggml.padding_token_id", values)
        self.assertEqual(values["toy.vocab_size"], (4, len(tokens)))
        self.assertEqual(values["toy.scale"], (6, 0.5))
        self.assertEqual(len(values["tokenizer.ggml.token_type"][1][1]), len(tokens))

    def test_an_unknown_layout_is_refused_and_nothing_is_written(self):
        source, target = self.folder / "a.gguf", self.folder / "b.gguf"
        write_model(source, self.tokens, self.types, self.merges)
        tv.BLOCKS, saved = {}, tv.BLOCKS
        try:
            with self.assertRaisesRegex(ValueError, "GGUF_TOKEN_ROWS_UNSUPPORTED"):
                tv.trim(source, target)
        finally:
            tv.BLOCKS = saved
        self.assertFalse(target.exists())


    def test_packing_accepts_only_the_types_it_asked_for(self):
        tokens, types, merges = vocabulary()
        with tempfile.TemporaryDirectory() as folder:
            source, target = pathlib.Path(folder, "a.gguf"), pathlib.Path(folder, "b.gguf")

            def quantize(command, **_):
                self.assertIn("--allow-requantize", command)
                write_model(command[-2], tokens, types, merges, row_type=made, width=256)
            write_model(source, tokens, types, merges, row_type=14, width=256)
            with mock.patch.object(tv.subprocess, "run", quantize):
                made = 12
                tv.pack(source, target, "llama-quantize")
                with open(target, "rb") as stream:
                    self.assertEqual({t["name"]: t["type"] for t in tv.read_header(stream)[1]}["token_embd.weight"], 12)
                made = 13  # the tool chose something else
                with self.assertRaisesRegex(ValueError, "UNEXPECTED_TYPES"):
                    tv.pack(source, target, "llama-quantize")
                self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
