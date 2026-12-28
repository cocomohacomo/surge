"""Temporary: which cuts to the model server's memory pay off."""
import json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from measure_server_memory import SETTINGS, measure
from surge_adapter.trim_vocabulary import pack_rows, trim

source, work, base = sys.argv[1], Path(sys.argv[2]), SETTINGS["small_all"]
quantize = os.environ["LLAMA_SERVER"].replace("llama-server", "llama-quantize")
for english in (8000, 4000):
    trim(source, work / "t.gguf", english)
    pack_rows(work / "t.gguf", work / f"e{english}.gguf", quantize)
    print("SIZE", english, (work / f"e{english}.gguf").stat().st_size / 2**20, flush=True)
pack_rows(work / "t.gguf", work / "e4000iq4.gguf", quantize, "iq4_xs")
for name, model, options in (("e8000", "e8000", base), ("e4000", "e4000", base), ("e4000 iq4_xs rows", "e4000iq4", base),
                             ("e8000 kv q8", "e8000", [*base, "-ctk", "q8_0", "-ctv", "q8_0", "-fa", "on"]),
                             ("e8000 c1536", "e8000", ["-c", "1536", *base[2:]])):
    print("RUN", name, json.dumps(measure(str(work / (model + ".gguf")), options, 4), ensure_ascii=False), flush=True)
