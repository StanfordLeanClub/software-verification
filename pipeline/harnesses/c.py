"""Compile and run a C translation unit.

`c_file` is the path gcc sees (often a generated harness like ``test.c``); the user's original
snippet can be copied elsewhere (e.g. ``input.c`` in the run tree) by the orchestrator.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pipeline.config import AppConfig
from pipeline.types import HarnessResult

RESULT_PREFIX = "RESULT"


def _extract_result_lines(stdout: str) -> list[str]:
    lines: list[str] = []
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith(RESULT_PREFIX):
            lines.append(s)
    return lines


def run_c_harness(
    *,
    config: AppConfig,
    c_source: str,
    c_file: Path,
    exe_path: Path | None = None,
) -> HarnessResult:
    c_file = c_file.resolve()
    c_file.parent.mkdir(parents=True, exist_ok=True)
    c_file.write_text(c_source, encoding="utf-8")

    if exe_path is None:
        exe_path = c_file.with_suffix("")
    else:
        exe_path = exe_path.resolve()
    exe_path.parent.mkdir(parents=True, exist_ok=True)

    gcc = config.gcc.executable
    std = config.gcc.standard
    compile_cmd = [
        gcc,
        f"-std={std}",
        "-Wall",
        "-Werror",
        "-o",
        str(exe_path),
        str(c_file),
    ]
    try:
        comp = subprocess.run(
            compile_cmd,
            capture_output=True,
            text=True,
            timeout=config.timeouts.gcc_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        return HarnessResult(
            success=False,
            stdout="",
            stderr=(e.stderr or "") + "\n[compile timeout]",
            exit_code=-1,
            artifact_path=c_file,
            parsed_lines=[],
        )

    if comp.returncode != 0:
        return HarnessResult(
            success=False,
            stdout=comp.stdout or "",
            stderr=comp.stderr or "",
            exit_code=comp.returncode,
            artifact_path=c_file,
            parsed_lines=[],
        )

    try:
        run = subprocess.run(
            [str(exe_path)],
            capture_output=True,
            text=True,
            timeout=config.timeouts.gcc_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        return HarnessResult(
            success=False,
            stdout=e.stdout or "",
            stderr=(e.stderr or "") + "\n[run timeout]",
            exit_code=-1,
            artifact_path=c_file,
            parsed_lines=_extract_result_lines(e.stdout or ""),
        )

    success = run.returncode == 0
    return HarnessResult(
        success=success,
        stdout=run.stdout or "",
        stderr=run.stderr or "",
        exit_code=run.returncode,
        artifact_path=c_file,
        parsed_lines=_extract_result_lines(run.stdout or ""),
    )
