import ctypes, json, subprocess, sys, time, urllib.request
from pathlib import Path
from statistics import median
sys.path[:0] = [".", "tools"]
from evaluate_memory_answers import is_correct, load
from surge_adapter.long_term_memory import BigramIndex, answer

class Counters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32), *((n, ctypes.c_size_t) for n in (
        "peak_ws", "ws", "a", "b", "c", "d", "commit", "peak_commit"))]
get = ctypes.WinDLL("kernel32").K32GetProcessMemoryInfo
get.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_uint32]
def memory(process):
    c = Counters(cb=ctypes.sizeof(Counters))
    assert get(int(process._handle), ctypes.byref(c), c.cb)
    return {k: getattr(c, k) >> 20 for k in ("ws", "peak_ws", "commit", "peak_commit")}

notes, cases = load()
index = BigramIndex()
for key, text in notes.items():
    index.add(key, text)
kinds = {}
for case in cases:
    kinds.setdefault(case["kind"], []).append(case)
sample = [c for group in kinds.values() for c in group[:20 // len(kinds)]]
found = {c["id"]: [{"date": "2026-01-01", "text": notes[k]} for k in
                   (index.rank(c["question"]) + list(notes))[:3]] for c in sample}
exe = str(next(Path("llama").rglob("llama-server.exe")))
runs = [("2B", ["-c", "4096", "--ctx-checkpoints", "2"]),
        ("4B", ["-c", "4096", "--ctx-checkpoints", "8"]),
        ("4B", ["-c", "4096", "--ctx-checkpoints", "2"]),
        ("4B", ["-c", "2048", "--ctx-checkpoints", "2"]),
        ("4B", ["-c", "2048", "--ctx-checkpoints", "2", "--no-mmap"]),
        ("4B", ["-c", "2048", "--ctx-checkpoints", "2", "--no-repack"]),
        ("2B", ["-c", "2048", "--ctx-checkpoints", "2", "--no-repack"])]
for port, (model, options) in enumerate(runs, 9100):
    log = open(f"{port}.log", "wb")
    started = time.perf_counter()
    p = subprocess.Popen([exe, "-m", f"{model}.gguf", "--host", "127.0.0.1", "--port", str(port), "--jinja",
                          "-np", "1", "--cache-ram", "0", "--no-ui", *options], stdout=log, stderr=log)
    base = f"http://127.0.0.1:{port}"
    while True:
        assert p.poll() is None, Path(f"{port}.log").read_text(errors="replace")[-2000:]
        try:
            urllib.request.urlopen(base + "/health", timeout=2).read(); break
        except OSError:
            time.sleep(.3)
    result = {"model": model, "options": " ".join(options), "load_s": round(time.perf_counter() - started, 1),
              "after_load": memory(p)}
    seconds, hits = [], []
    for c in sample:
        t = time.perf_counter(); reply = answer(c["question"], found[c["id"]], base)
        seconds.append(time.perf_counter() - t); hits.append(is_correct(c, reply))
    result.update(first_s=round(seconds[0], 1), median_s=round(median(seconds[1:]), 2),
                  max_s=round(max(seconds[1:]), 1), hits=f"{sum(hits)}/{len(hits)}", after=memory(p))
    print("RESULT", json.dumps(result), flush=True)
    p.kill(); p.wait()
    print("LOG", [l for l in Path(f"{port}.log").read_text(errors="replace").splitlines() if "buffer size" in l], flush=True)
