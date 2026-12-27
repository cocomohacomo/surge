"""Downloads and runs the local model servers, so nobody has to do it by hand.

Everything lives under ~/.surge (or SURGE_HOME). Files are pinned by SHA-256.
Servers listen on 127.0.0.1 only and keep running between commands; they free
the model's memory after some idle minutes.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

IDLE_SECONDS = 600
START_TIMEOUT = 180
FREE_SPACE_MARGIN = 500_000_000


class LocalRuntimeError(RuntimeError):
    """The local models are not ready. The message says what to do."""


@dataclass(frozen=True)
class Asset:
    filename: str
    url: str
    sha256: str
    size: int  # bytes; shown to the user and used for the free-space check


EMBEDDING_MODEL = Asset(
    "ruri-v3-30m-Q8_0.gguf",
    "https://huggingface.co/keisuke-miyako/ruri-v3-30m-gguf-q8_0/resolve/"
    "0258d7a6897ce6c1b93910255c1f88a6b157cbdd/ruri-v3-30m-Q8_0.gguf",
    "dae6a66151a3fae4286704cbb906e7202aed69e987f6e230ee431ce1f7d7d08e", 41_569_184)
SMALL_CHAT_MODEL = Asset(
    "Qwen3.5-2B-Q4_K_M.gguf",
    "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/"
    "802854bfd388ed92748de119df31327962811548/Qwen3.5-2B-Q4_K_M.gguf",
    "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", 1_280_835_840)
LARGE_CHAT_MODEL = Asset(
    "Qwen3.5-4B-Q4_K_M.gguf",
    "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/"
    "e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_K_M.gguf",
    "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4", 2_740_937_888)
CHAT_MODELS = {"2B": SMALL_CHAT_MODEL, "4B": LARGE_CHAT_MODEL}
# Windows reports a little less than 16 GiB on a 16 GB PC.
LARGE_MODEL_MEMORY_MIB = 14 * 1024
WINDOWS_SERVER = Asset(
    "llama-b13723-bin-win-cpu-x64.zip",
    "https://github.com/ggml-org/llama.cpp/releases/download/b13723/llama-b13723-bin-win-cpu-x64.zip",
    "79af08e3ce39df2de79030790e33036a82304c25cabcf662e769d38e23b8b2b2", 27_791_715)

ROLES = {  # server options
    "embedding": ["--embeddings", "--pooling", "mean", "-c", "2048", "-b", "2048", "-ub", "2048"],
    # Without these limits the server keeps old prompts and can use over 6 GB.
    # One checkpoint is too few: the shared instructions would be read again every time.
    # Repacking keeps a second copy of the model in memory; it was no faster in our measurements.
    "chat": ["--jinja", "-c", "4096", "--cache-ram", "0", "--ctx-checkpoints", "2", "--no-repack"],
}


def home() -> Path:
    return Path(os.environ.get("SURGE_HOME") or Path.home() / ".surge")


def asset_path(asset: Asset) -> Path:
    return home() / "downloads" / asset.filename


def _own_chat_model() -> str | None:
    """A GGUF file the user prefers over the built-in chat models."""
    choice = os.environ.get("SURGE_CHAT_MODEL")
    return None if choice in CHAT_MODELS else choice


def pinned_model(role: str) -> Asset:
    """The built-in model for `role`; the chat model depends on this PC's memory."""
    if role == "embedding":
        return EMBEDDING_MODEL
    choice = CHAT_MODELS.get(os.environ.get("SURGE_CHAT_MODEL", ""))
    if choice:
        return choice
    memory = _memory_mib()
    return LARGE_CHAT_MODEL if memory and memory[0] >= LARGE_MODEL_MEMORY_MIB else SMALL_CHAT_MODEL


def model_path(role: str) -> Path:
    own = _own_chat_model() if role == "chat" else None
    return Path(own) if own else asset_path(pinned_model(role))


# --- downloading -----------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _show(name: str, done: int, total: int) -> None:
    if sys.stderr.isatty():
        print(f"\r  {name}: {done / 1e6:,.0f} / {total / 1e6:,.0f} MB", end="", file=sys.stderr)


def download(asset: Asset) -> Path:
    """Fetch and verify one file. An interrupted download continues where it stopped."""
    target = asset_path(asset)
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    done = part.stat().st_size if part.is_file() else 0
    if shutil.disk_usage(target.parent).free < asset.size - done + FREE_SPACE_MARGIN:
        raise LocalRuntimeError(f"{target.parent} の空き容量が足りません。"
                                f"{asset.filename} には約{asset.size / 1e9:.1f} GBが必要です。")
    if done < asset.size:
        request = urllib.request.Request(asset.url, headers={
            "User-Agent": "surge-memory", **({"Range": f"bytes={done}-"} if done else {})})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                if done and reply.status != 206:  # the server sent the whole file again
                    done = 0
                with open(part, "ab" if done else "wb") as stream:
                    while chunk := reply.read(1 << 20):
                        stream.write(chunk)
                        done += len(chunk)
                        _show(asset.filename, done, asset.size)
        except (OSError, urllib.error.URLError) as exc:
            raise LocalRuntimeError(
                f"{asset.filename} を取得できませんでした（{exc}）。もう一度実行すると続きから再開します。\n"
                f"社内ネットワークで止められる場合は、{asset.url} を別の方法で取得し、\n"
                f"{target} に置いてから surge-memory setup を実行してください。") from exc
        finally:
            if sys.stderr.isatty():
                print(file=sys.stderr)
    if _sha256(part) != asset.sha256:
        part.unlink()
        raise LocalRuntimeError(f"{asset.filename} の内容が想定と異なるため破棄しました。もう一度実行してください。")
    part.replace(target)
    return target


def server_command() -> Path | None:
    """llama-server from LLAMA_SERVER, from setup, or from PATH."""
    configured = os.environ.get("LLAMA_SERVER")
    if configured:
        return Path(configured)
    if _has_pinned_server():
        installed = home() / "llama.cpp" / WINDOWS_SERVER.sha256[:12] / "llama-server.exe"
        if installed.is_file():
            return installed
    found = shutil.which("llama-server")
    return Path(found) if found else None


def _has_pinned_server() -> bool:
    return sys.platform == "win32" and platform.machine().upper() == "AMD64"


def _install_server() -> None:
    folder = home() / "llama.cpp" / WINDOWS_SERVER.sha256[:12]
    if (folder / "llama-server.exe").is_file():
        return
    archive = download(WINDOWS_SERVER)
    staging = folder.with_name(folder.name + ".part")
    shutil.rmtree(staging, ignore_errors=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(staging)
    executable, = staging.rglob("llama-server.exe")
    # llama.cpp needs the Visual C++ runtime. The portable package carries it
    # beside python.exe; a copy here also wins over an outdated system one.
    for pattern in ("msvcp140*.dll", "vcruntime140*.dll"):
        for library in Path(sys.executable).parent.glob(pattern):
            shutil.copy2(library, executable.parent)
    shutil.rmtree(folder, ignore_errors=True)
    executable.parent.replace(folder)
    shutil.rmtree(staging, ignore_errors=True)


def setup() -> None:
    """Download whatever is missing and check files that were placed by hand."""
    for role in ROLES:
        model = pinned_model(role)
        path = model_path(role)
        if path != asset_path(model):
            if not path.is_file():
                raise LocalRuntimeError(f"SURGE_CHAT_MODEL のファイルがありません: {path}")
            continue
        if path.is_file() and _sha256(path) != model.sha256:
            raise LocalRuntimeError(f"{path} の内容が想定と異なります。削除してからもう一度実行してください。")
        download(model)
    if server_command() is None:
        if not _has_pinned_server():
            raise LocalRuntimeError("llama-server が見つかりません。llama.cpp を導入し、PATH に追加するか、"
                                    "環境変数 LLAMA_SERVER に場所を指定してください。")
        _install_server()


def missing() -> list[str]:
    """What setup still has to provide."""
    names = [model_path(role).name for role in ROLES if not model_path(role).is_file()]
    return names + ([] if server_command() else ["llama-server"])


def download_size() -> int:
    """How many bytes setup still has to fetch."""
    models = [pinned_model(role) for role in ROLES if model_path(role) == asset_path(pinned_model(role))]
    size = sum(model.size for model in models if not asset_path(model).is_file())
    return size + (WINDOWS_SERVER.size if server_command() is None and _has_pinned_server() else 0)


# --- servers ---------------------------------------------------------------

def _alias(role: str) -> str:
    own = _own_chat_model() if role == "chat" else None
    identity = hashlib.sha256(own.encode()).hexdigest() if own else pinned_model(role).sha256
    return f"surge-{role}-{identity[:12]}"


def _state_file(role: str) -> Path:
    return home() / "run" / f"{role}.json"


def running(role: str, any_model: bool = False) -> dict | None:
    """The {"pid", "port"} of our server, only if it answers under our name.

    With `any_model`, a server that still runs a previously chosen model counts too.
    """
    try:
        state = json.loads(_state_file(role).read_text(encoding="utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{state['port']}/v1/models", timeout=5) as reply:
            names = [model["id"] for model in json.loads(reply.read())["data"]]
    except (OSError, ValueError, KeyError):
        return None
    ours = f"surge-{role}-" if any_model else _alias(role)
    return state if any(name.startswith(ours) for name in names) else None


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def ensure(role: str) -> str:
    """Return the base URL of the server for `role`, starting it when needed."""
    state = running(role)
    if state:
        return f"http://127.0.0.1:{state['port']}"
    lacking = missing()
    if lacking:
        raise LocalRuntimeError(f"準備ができていません（不足: {', '.join(lacking)}）。"
                                "先に surge-memory setup を実行してください。")
    stop([role])  # another chat model may have been chosen since it started
    options = ROLES[role]
    port = _free_port()
    log = home() / "run" / f"{role}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [str(server_command()), "-m", str(model_path(role)), "--alias", _alias(role),
               "--host", "127.0.0.1", "--port", str(port), "-np", "1", "--no-ui",
               "--sleep-idle-seconds", str(IDLE_SECONDS), *options]
    detached = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                if sys.platform == "win32" else {"start_new_session": True})
    print("ローカルモデルを起動しています...", file=sys.stderr)
    with open(log, "wb") as output:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, **detached)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).read()
        except OSError:
            time.sleep(0.3)
            continue
        _state_file(role).write_text(json.dumps({"pid": process.pid, "port": port}), encoding="utf-8")
        return f"http://127.0.0.1:{port}"
    if process.poll() is None:
        process.kill()
        reason = f"{START_TIMEOUT}秒以内に起動しませんでした"
    elif process.returncode & 0xFFFFFFFF in (0xC0000135, 0xC0000005):  # runtime missing or too old
        reason = ("Microsoft Visual C++ 再頒布可能パッケージ（x64）が無いか古い可能性があります: "
                  "https://aka.ms/vs/17/release/vc_redist.x64.exe")
    else:
        reason = f"終了コード {process.returncode}"
    raise LocalRuntimeError(f"ローカルモデルを起動できませんでした（{reason}）。記録: {log}")


def stop(roles: Iterable[str] = tuple(ROLES)) -> int:
    """Stop our servers. Returns how many were running."""
    count = 0
    for role in roles:
        state = running(role, any_model=True)
        if state:
            os.kill(state["pid"], signal.SIGTERM)
            deadline = time.monotonic() + 10
            while peak_memory_mib(state["pid"]) and time.monotonic() < deadline:
                time.sleep(0.05)  # return only once the memory is really free
            count += 1
        _state_file(role).unlink(missing_ok=True)
    return count


# --- about this PC ---------------------------------------------------------

def peak_memory_mib(pid: int) -> int | None:
    """Largest physical memory a process has used so far."""
    if sys.platform != "win32":
        try:
            lines = Path(f"/proc/{pid}/status").read_text().splitlines()
        except OSError:
            return None
        return next((int(line.split()[1]) // 1024 for line in lines if line.startswith("VmHWM")), None)

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32),
                    *((name, ctypes.c_size_t) for name in (
                        "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
                        "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile"))]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_uint32]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        counters = Counters(cb=ctypes.sizeof(Counters))
        ok = kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        return counters.peak_working_set >> 20 if ok else None
    finally:
        kernel.CloseHandle(handle)


def _memory_mib() -> tuple[int, int] | None:
    """(total, available) physical memory."""
    if sys.platform == "win32":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        *((name, ctypes.c_uint64) for name in (
                            "total", "available", "total_page", "available_page",
                            "total_virtual", "available_virtual", "extended"))]
        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.total >> 20, status.available >> 20
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
    except OSError:
        return None
    values = {line.split(":")[0]: int(line.split()[1]) // 1024 for line in lines}
    return values["MemTotal"], values["MemAvailable"]


def _cpu_name() -> str:
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    try:
        lines = Path("/proc/cpuinfo").read_text().splitlines()
    except OSError:
        return platform.processor()
    return next((line.split(":", 1)[1].strip() for line in lines if line.startswith("model name")),
                platform.processor())


def machine() -> dict:
    """CPU, memory and OS only: nothing that identifies the person or the PC."""
    memory = _memory_mib()
    return {"cpu": _cpu_name(), "logical_cpus": os.cpu_count(),
            "memory_mib": memory and memory[0], "available_memory_mib": memory and memory[1],
            "os": f"{platform.system()} {platform.release()} {platform.version()}",
            "python": platform.python_version()}
