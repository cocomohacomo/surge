#!/usr/bin/env python3
"""Build the portable Windows zip: Python, SURGE and its dependencies.

Run on Windows with a SURGE wheel. The zip needs no installer, compiler or
administrator rights. Models are downloaded later by `surge-memory setup`.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

PYTHON_VERSION = "3.13.17"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"

# Batch files stay ASCII: cmd.exe reads them in the PC's own code page.
COMMAND = '@"%~dp0python\\python.exe" -m surge_adapter.memory_cli %*\r\n'
START = ('@echo off\r\ntitle SURGE\r\nset "PATH=%~dp0;%PATH%"\r\n'
         'call "%~dp0surge-memory.cmd" setup\r\n'
         'if errorlevel 1 (pause & exit /b 1)\r\ncall "%~dp0surge-memory.cmd" start\r\n'
         'if errorlevel 1 (pause & exit /b 1)\r\ncd /d "%USERPROFILE%"\r\ncmd /k\r\n')


def visual_cpp_runtime() -> list[Path]:
    """The redistributable DLLs llama.cpp needs, from the installed Visual Studio."""
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    found = subprocess.run([str(vswhere), "-latest", "-products", "*", "-utf8", "-find",
                            r"VC\Redist\MSVC\*\x64\Microsoft.VC*.CRT\*140*.dll"],
                           check=True, capture_output=True, encoding="utf-8").stdout.splitlines()
    libraries = {Path(line).name.lower(): Path(line) for line in found}
    return [libraries[name] for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")]


def build(wheel: Path, output: Path) -> None:
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "python.zip"
        urllib.request.urlretrieve(PYTHON_URL, archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA256:
            raise SystemExit("PYTHON_ARCHIVE_DIGEST_MISMATCH")
        root = Path(folder) / "SURGE"
        python = root / "python"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(python)
        subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(python / "Lib/site-packages"),
                        "--only-binary=:all:", "--python-version", PYTHON_VERSION, "--platform", "win_amd64",
                        "--no-compile", str(wheel)], check=True)
        for library in visual_cpp_runtime():
            shutil.copy2(library, python)
        paths, = python.glob("python*._pth")
        paths.write_text(paths.read_text() + "\nLib\\site-packages\n")
        (root / "surge-memory.cmd").write_bytes(COMMAND.encode("ascii"))
        (root / "start.cmd").write_bytes(START.encode("ascii"))
        repository = Path(__file__).resolve().parents[1]
        shutil.copy(repository / "LICENSE", root / "LICENSE.txt")
        guide = (repository / "docs/WINDOWS_QUICKSTART.md").read_text(encoding="utf-8")
        (root / "README.txt").write_text(guide, encoding="utf-8-sig")  # so that Notepad reads it as UTF-8
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.make_archive(str(output.with_suffix("")), "zip", folder, "SURGE")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.wheel.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
