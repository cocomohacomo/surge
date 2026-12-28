"""Temporary: what the model server's memory is made of, and which cuts pay off."""
import json, os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from measure_server_memory import SETTINGS, measure
from surge_adapter.trim_vocabulary import read_header, trim

source, work = sys.argv[1], Path(sys.argv[2])
quantize = os.environ["LLAMA_SERVER"].replace("llama-server", "llama-quantize")
values, tensors, _ = read_header(open(source, "rb"))
print({k: v[1] for k, v in values.items() if not isinstance(v[1], tuple) and not k.startswith("tokenizer")})
sizes = sorted((t["offset"], t["name"], t["type"], t["shape"]) for t in tensors)
kinds = {}
for (offset, name, kind, shape), after in zip(sizes, [s[0] for s in sizes[1:]] + [sizes[-1][0]]):
    key = (name if "blk" not in name else name.split(".", 2)[2], kind)
    kinds[key] = kinds.get(key, 0) + after - offset
for key, size in sorted(kinds.items(), key=lambda i: -i[1])[:24]:
    print("TENSOR", key, round(size / 2**20, 1))


def requantize(path, to):
    out = path.with_name(f"{path.stem}-{to}.gguf")
    subprocess.run([quantize, "--allow-requantize", "--token-embedding-type", to, str(path), str(out), "IQ4_XS", "4"],
                   check=True, stdout=open(work / "q.log", "w"), stderr=subprocess.STDOUT)
    _, now, _ = read_header(open(out, "rb"))
    was = {t["name"]: t["type"] for t in tensors}
    print("REQUANTIZED", to, [(t["name"], was[t["name"]], t["type"]) for t in now if was[t["name"]] != t["type"]][:12],
          out.stat().st_size / 2**20)
    return out


base = SETTINGS["small_all"]
trim(source, work / "e20.gguf")
trim(source, work / "e8.gguf", 8000)
server = subprocess.Popen([os.environ["LLAMA_SERVER"], "-m", str(work / "e20.gguf"), "--port", "8099", "-np", "1", *base],
                          stdout=open(work / "s.log", "w"), stderr=subprocess.STDOUT)
try:
    server.wait(25)
except subprocess.TimeoutExpired:
    server.terminate()
for line in open(work / "s.log", errors="replace"):
    if any(w in line for w in ("MiB", "KV", "n_ctx", "n_batch", "checkpoint")):
        print("LOG", line.rstrip()[:200])
e8q = requantize(work / "e8.gguf", "q4_K")
for name, model, options, env in (
        ("e20", work / "e20.gguf", base, {}),
        ("e8", work / "e8.gguf", base, {}),
        ("e8 q4_K rows", e8q, base, {}),
        ("e8 q4_K rows, arena 1", e8q, base, {"MALLOC_ARENA_MAX": "1"}),
        ("e8 q4_K rows, arena 1, trim", e8q, base, {"MALLOC_ARENA_MAX": "1", "MALLOC_TRIM_THRESHOLD_": "65536",
                                                    "MALLOC_MMAP_THRESHOLD_": "65536"}),
        ("e8 q4_K rows, ub 32", e8q, [*base[:-4], "-b", "32", "-ub", "32"], {}),
        ("e8 q4_K rows, 1 checkpoint", e8q, [*base[:3], "0", "--ctx-checkpoints", "1", *base[6:]], {}),
        ("e8 q4_K rows, http 1, no ui, no slots", e8q, [*base, "--threads-http", "1", "--no-ui", "--no-slots"], {}),
):
    old = dict(os.environ)
    os.environ.update(env)
    try:
        print("RUN", name, json.dumps(measure(str(model), options, 5), ensure_ascii=False), flush=True)
    finally:
        os.environ.clear()
        os.environ.update(old)
