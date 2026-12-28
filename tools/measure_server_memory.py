#!/usr/bin/env python3
"""Memory and speed of one chat model under several llama-server settings.

Each setting answers the same thought loop questions. Resident memory is sampled
while they run and split into file pages (the mapped model) and the rest.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import LocalChatModel, ThoughtLoop  # noqa: E402
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402
from thought_loop_corpus import build  # noqa: E402

PORT = 8098
BASE = ["--cache-ram", "0", "--ctx-checkpoints", "2"]
SETTINGS = {
    "current": ["-c", "4096", *BASE, "--no-repack"],
    "small_batch": ["-c", "4096", *BASE, "--no-repack", "-b", "128", "-ub", "128"],
    "small_all": ["-c", "2048", *BASE, "--no-repack", "-b", "128", "-ub", "128"],
    "under_1gb": ["-c", "2048", *BASE, "--no-repack", "-b", "128", "-ub", "128", "-ctk", "q8_0", "-ctv", "q8_0"],
    "repack_no_mmap": ["-c", "2048", *BASE, "--load-mode", "none", "-b", "128", "-ub", "128"],
}


def resident_mib(pid: int) -> dict[str, int]:
    """Memory in use now: the total, file pages such as the mapped model, and the rest. Windows
    does not tell file pages apart, so there "other" is what the process has committed."""
    if sys.platform == "win32":
        return _working_set(pid)
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    values = {line.split(":")[0]: int(line.split()[1]) // 1024 for line in lines if line.startswith(("VmRSS", "Rss"))}
    return {"total": values["VmRSS"], "file": values["RssFile"], "other": values["RssAnon"] + values["RssShmem"]}


def _working_set(pid: int) -> dict[str, int]:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak_working_set", ctypes.c_size_t),
                    ("working_set", ctypes.c_size_t), ("peak_paged_pool", ctypes.c_size_t),
                    ("paged_pool", ctypes.c_size_t), ("peak_nonpaged_pool", ctypes.c_size_t),
                    ("nonpaged_pool", ctypes.c_size_t), ("pagefile", ctypes.c_size_t),
                    ("peak_pagefile", ctypes.c_size_t), ("private", ctypes.c_size_t)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ProcessLookupError(pid)
    counters = Counters(cb=ctypes.sizeof(Counters))
    try:
        if not kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)
    return {"total": counters.working_set >> 20, "file": 0, "other": counters.private >> 20}


def measure(model_path: str, options: list[str], questions: int) -> dict:
    server = subprocess.Popen(
        [os.environ.get("LLAMA_SERVER", "llama-server"), "-m", model_path, "--host", "127.0.0.1", "--port", str(PORT),
         "-np", "1", "--threads", os.environ.get("SURGE_MODEL_THREADS", "4"), "--jinja", *options],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    peak, done = {"total": 0}, threading.Event()

    def watch() -> None:
        nonlocal peak
        while not done.wait(0.1):
            try:
                peak = max(peak, resident_mib(server.pid), key=lambda m: m["total"])
            except (OSError, KeyError):
                return
    try:
        for _ in range(300):
            if server.poll() is not None:
                return {"error": f"llama-server exited with {server.returncode}"}
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        threading.Thread(target=watch, daemon=True).start()
        records, cases = build("dev", 0)
        model = LocalChatModel(f"http://127.0.0.1:{PORT}")
        with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "memory.sgj") as core:
            memory = ThoughtMemory(core)
            memory.add_records(records)
            loop, started = ThoughtLoop(model, memory), time.perf_counter()
            answers = [loop.run(case["question"])["answer"] for case in cases[:questions]]
            seconds = time.perf_counter() - started
        read, wrote = [sum(c.get(k, 0) for c in model.calls) for k in ("prompt_n", "predicted_n")]
        read_ms, wrote_ms = [sum(c.get(k, 0) for c in model.calls) for k in ("prompt_ms", "predicted_ms")]
        return {"peak_mib": peak, "calls": len(model.calls), "seconds_per_question": round(seconds / questions, 1),
                "read_tokens_per_second": round(1000 * read / max(read_ms, 1), 1),
                "write_tokens_per_second": round(1000 * wrote / max(wrote_ms, 1), 1), "answers": answers}
    finally:
        done.set()
        server.terminate()
        server.wait(timeout=60)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="GGUF file")
    parser.add_argument("output")
    parser.add_argument("--questions", type=int, default=4)
    parser.add_argument("--settings", nargs="+", choices=SETTINGS, default=list(SETTINGS))
    args = parser.parse_args()
    results = {}
    for name in args.settings:
        results[name] = measure(args.model, SETTINGS[name], args.questions)
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
    Path(args.output).write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
