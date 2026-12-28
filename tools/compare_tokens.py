"""Which words of the prompts and test records are split differently after trimming: MODEL TRIMMED"""
import json, os, subprocess, sys, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import resident_corpus  # noqa: F401
from surge_adapter import thought_loop
from thought_loop_corpus import build

texts = [m["content"] for p in vars(thought_loop).values() if isinstance(p, thought_loop.Prompt) for m in p.messages("")]
for split in ("dev2", "test2", "test3"):
    records, cases = build(split, 0)
    texts += [r["text"] for r in records] + [c["question"] for c in cases]
texts = list(dict.fromkeys(texts))
pieces = []
for number, model in enumerate(sys.argv[1:3]):
    port = 8095 + number
    server = subprocess.Popen([os.environ["LLAMA_SERVER"], "-m", model, "--port", str(port), "-c", "512", "-np", "1"], stdout=-3, stderr=-3)
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).read()
            break
        except OSError:
            time.sleep(1)
    found = []
    for text in texts:
        request = urllib.request.Request(f"http://127.0.0.1:{port}/tokenize", json.dumps({"content": text, "with_pieces": True}).encode(), {"Content-Type": "application/json"})
        found.append([t["piece"] if isinstance(t["piece"], str) else "?" for t in json.load(urllib.request.urlopen(request))["tokens"]])
    pieces.append(found)
    server.terminate()
    server.wait()
lost = {}
for before, after in zip(*pieces):
    for piece in set(before) - set(after):
        lost[piece] = lost.get(piece, 0) + 1
print("SPLIT", sum(b != a for b, a in zip(*pieces)), "of", len(texts), "texts;", "lost", sorted(lost.items(), key=lambda i: -i[1])[:80])
