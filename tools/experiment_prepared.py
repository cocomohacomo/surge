"""note MODEL SPLIT SHARD/N out.json | ask MODEL SPLIT USE out.json facts.json...  (seed 0)"""
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from statistics import median
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import resident_corpus  # noqa: F401
from benchmark_resident_mind import answer_all
from measure_server_memory import PORT, SETTINGS
from surge_adapter.prepared_thoughts import NOTE_DOWN, PreparedLoop
from surge_adapter.resident_mind import InterruptibleChatModel
from surge_adapter.semantic_core_bridge import SemanticCoreBridge
from surge_adapter.thought_memory import ThoughtMemory
from thought_loop_corpus import build

command, path, split, how, output, *inputs = sys.argv[1:]
server = subprocess.Popen([os.environ["LLAMA_SERVER"], "-m", path, "--host", "127.0.0.1", "--port", str(PORT), "-np", "1",
                           "--threads", "4", "--jinja", *SETTINGS["small_all"]], stdout=-3, stderr=-3)
while True:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
        break
    except OSError:
        time.sleep(1)
model = InterruptibleChatModel(f"http://127.0.0.1:{PORT}")
records, cases = build(split, 0)
if command == "note":
    shard, count = map(int, how.split("/"))
    facts = {}
    for record in records[shard::count]:
        try:
            facts[record["text"]] = model.complete(NOTE_DOWN, "メモ: " + record["text"])["facts"]
        except ValueError:
            facts[record["text"]] = []
        print("NOTE", json.dumps([record["text"], [[f["about"], f["item"], f["form"], f["value"]] for f in facts[record["text"]]]], ensure_ascii=False), flush=True)
    Path(output).write_text(json.dumps(facts, ensure_ascii=False))
else:
    facts = {}
    for p in inputs:
        facts.update(json.loads(Path(p).read_text()))
    with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "m.sgj") as core:
        memory = ThoughtMemory(core)
        memory.add_records(records)
        for key, record in memory.records.items():
            memory.add_note(key, [f for f in facts[record["text"]] if PreparedLoop._holds(f, record["text"])])
        rows = answer_all(PreparedLoop(model, memory, use=frozenset(how.split("+")), settle=False), cases)
    for row in rows:
        print("ROW", json.dumps(row, ensure_ascii=False))
    kinds = {k: sum(r["correct"] for r in rows if r["kind"] == k) for k in dict.fromkeys(r["kind"] for r in rows)}
    print("SUM", split, how, sum(r["correct"] for r in rows), len(rows), kinds, "median s", median(r["seconds"] for r in rows),
          "calls", round(sum(r["calls"] for r in rows) / len(rows), 1))
server.terminate()
