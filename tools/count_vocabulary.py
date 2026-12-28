"""Temporary: how many kept tokens are kanji-only words, and how many of those a Japanese dictionary knows."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from janome.tokenizer import Tokenizer  # noqa: E402
from surge_adapter import trim_vocabulary as tv  # noqa: E402

with open(sys.argv[1], "rb") as stream:
    values = tv.read_header(stream)[0]
tokens = [t.decode() for t in values["tokenizer.ggml.tokens"][1][1]]
merges = [m.decode() for m in values["tokenizer.ggml.merges"][1][1]]
kept = tv.choose(tokens, values["tokenizer.ggml.token_type"][1][1], merges, 4000)
words, known = Tokenizer(), {}
groups = {}
for n in kept:
    try:
        text = bytes(tv.LETTERS[c] for c in tokens[n]).decode()
    except (KeyError, UnicodeDecodeError):
        groups.setdefault("parts and special", []).append((n, "?"))
        continue
    if text.isascii():
        group = "ascii"
    elif re.search("[ぁ-ヿ]", text):
        group = "with kana"
    elif re.fullmatch("[一-龠々]{2,}", text):
        found = list(words.tokenize(text))
        single = len(found) == 1 and found[0].node_type != "UNKNOWN"
        group = "kanji, dictionary word" if single else "kanji, not a word"
    elif re.fullmatch("[一-龠々]", text):
        group = "one kanji"
    else:
        group = "other"
    groups.setdefault(group, []).append((n, text))
for group, members in groups.items():
    print("GROUP", group, len(members), [t for _, t in members[::max(1, len(members) // 25)]])
