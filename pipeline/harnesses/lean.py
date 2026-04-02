"""Write a .lean file and run `lake env lean` from the configured Lake root."""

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


def run_lean_harness(
    *,
    config: AppConfig,
    module_text: str,
    lean_file: Path,
) -> HarnessResult:
    lean_file = lean_file.resolve()
    lean_file.parent.mkdir(parents=True, exist_ok=True)
    lean_file.write_text(module_text, encoding="utf-8")

    cmd = ["lake", "env", "lean", str(lean_file)]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(config.paths.lean_project_root),
            capture_output=True,
            text=True,
            timeout=config.timeouts.lean_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        err = (e.stderr or "") + "\n[timeout]"
        return HarnessResult(
            success=False,
            stdout=out,
            stderr=err,
            exit_code=-1,
            artifact_path=lean_file,
            parsed_lines=_extract_result_lines(out),
        )

    success = proc.returncode == 0
    return HarnessResult(
        success=success,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        exit_code=proc.returncode,
        artifact_path=lean_file,
        parsed_lines=_extract_result_lines(proc.stdout or ""),
    )
