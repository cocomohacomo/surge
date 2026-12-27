"""Score how well changes and conflicts between notes are found. Needs no model."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from surge_adapter.memory_changes import CONFLICT, UPDATE, Change, ChangeLog  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "semantic"


def load() -> list[dict[str, Any]]:
    return json.loads((FIXTURES / "memory_changes_ja_v0.1.json").read_text(encoding="utf-8"))["cases"]


def detect(case: dict[str, Any]) -> tuple[str, list[str]]:
    log = ChangeLog()
    for name in ("old", "new"):
        log.add(f"record/{name}", case[name]["date"], case[name]["text"])
    kinds = {c.kind for c in log.changes}
    return (UPDATE if UPDATE in kinds else CONFLICT if kinds else "none"), [c.new.value for c in log.changes]


def evaluate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """A pair is right when its kind is right and, for an update, so is the new value."""
    right, total, missed, false_alarms = Counter(), Counter(), [], []
    for case in cases:
        got, values = detect(case)
        good = got == case["expected"] and (
            got != UPDATE or any(case["current"] in v or v in case["current"] for v in values))
        total[case["split"], case["expected"]] += 1
        right[case["split"], case["expected"]] += good
        if not good:
            (false_alarms if case["expected"] == "none" else missed).append(case["id"])
    return {"scores": {f"{split}/{kind}": f"{right[split, kind]}/{n}" for (split, kind), n in total.items()},
            "missed": missed, "false_alarms": false_alarms}


def related_notes() -> list[Change]:
    """Findings among 144 notes on everyday topics, in which nothing changes."""
    data = json.loads((FIXTURES / "memory_projection_ja_v0.1.json").read_text(encoding="utf-8"))
    texts = [t for c in data["clusters"] for t in c["members"]] + [c["information"] for c in data["cases"]]
    log = ChangeLog()
    for number, text in enumerate(texts):
        log.add(f"record/{number:03d}", f"2026-01-{number % 28 + 1:02d}", text)
    return log.changes


if __name__ == "__main__":
    print(json.dumps({**evaluate(load()), "among_related_notes": [c.describe() for c in related_notes()]},
                     ensure_ascii=False, indent=1))
