#!/usr/bin/env python3
"""Stage 1 orchestrator for the C pipeline.

Reads a manifest of C function targets, derives a deterministic call_id
(sha256(library:fn:v1)[:8]), and dispatches /hypo_c per target under a
worker dir. Collects emitted artifacts (pbt_<fn>.py, <fn>_runner_main.c,
build.sh, harness_<fn>.cc, optional bug_report_*.md) into
c-harnesses/<library>/<call_id>/.

Sister of run.py (Python pipeline). The ThreadPoolExecutor + worker_dir
+ .claude/commands/ install patterns are mirrored; the venv/pip stack
is removed (C source needs no Python deps at dispatch time).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from tqdm import tqdm


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_MANIFEST = REPO_ROOT / "inputs" / "c-targets" / "manifest.json"
HYPO_C_COMMAND = REPO_ROOT / "src" / "prompts" / "hypo_c.md"
C_HARNESSES_DIR = REPO_ROOT / "output" / "c-harnesses"
WORKER_DIR_PREFIX = REPO_ROOT / "output" / "worker_c_"
RESULTS_DIR = REPO_ROOT / "output" / "results" / "c"

MAX_WORKERS = 4
DISPATCH_TIMEOUT = 1800  # 30 min per dispatch — agents under /hypo_c are short

C_HARNESSES_DIR.mkdir(exist_ok=True)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

progress_lock = threading.Lock()
completed_count = 0
total_count = 0


@dataclass(frozen=True)
class Target:
    library: str
    fn_name: str
    source_path: Path
    include_dirs: tuple[Path, ...]
    extra_cflags: str
    call_id: str

    @property
    def harness_dir(self) -> Path:
        return C_HARNESSES_DIR / self.library / self.call_id


def derive_call_id(library: str, fn_name: str) -> str:
    return hashlib.sha256(f"{library}:{fn_name}:v1".encode()).hexdigest()[:8]


def load_manifest(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def enumerate_targets(manifest: dict) -> Iterable[Target]:
    for library, entry in manifest.items():
        source_dir = Path(entry["source_dir"])
        include_dirs = tuple(Path(d) for d in entry.get("include_dirs", []))
        extra_cflags = entry.get("extra_cflags", "")
        for fn in entry["functions"]:
            yield Target(
                library=library,
                fn_name=fn["name"],
                source_path=source_dir / fn["file"],
                include_dirs=include_dirs,
                extra_cflags=extra_cflags,
                call_id=derive_call_id(library, fn["name"]),
            )


def get_worker_dir(worker_id: int) -> Path:
    """Provision a worker dir with .claude/commands/hypo_c.md installed."""
    worker_dir = WORKER_DIR_PREFIX.parent / f"worker_c_{worker_id}"
    worker_dir.mkdir(parents=True, exist_ok=True)
    commands_dir = worker_dir / ".claude" / "commands"
    target = commands_dir / "hypo_c.md"
    if not target.exists():
        commands_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(HYPO_C_COMMAND, target)
    return worker_dir


def get_completed_targets() -> set[tuple[str, str]]:
    """Return (library, fn_name) pairs whose latest dispatch succeeded.

    Mirrors run.py:get_completed_modules. A target counts as complete if
    its latest entry in results/c/<lib>/call_mappings.jsonl points at a
    logged Claude call whose JSON has type==result and no error.
    """
    completed: set[tuple[str, str]] = set()
    if not RESULTS_DIR.exists():
        return completed
    for lib_dir in RESULTS_DIR.iterdir():
        if not lib_dir.is_dir():
            continue
        mappings = lib_dir / "call_mappings.jsonl"
        if not mappings.exists():
            continue
        latest: dict[str, dict] = {}
        for line in mappings.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            fn_name = row.get("fn_name")
            ts = row.get("timestamp")
            cid = row.get("call_id")
            if not (fn_name and ts and cid):
                continue
            if fn_name not in latest or ts > latest[fn_name]["timestamp"]:
                latest[fn_name] = {"timestamp": ts, "call_id": cid}
        for fn_name, info in latest.items():
            log = lib_dir / "logs" / f"claude_call_{info['call_id']}.json"
            if not log.exists():
                continue
            data = json.loads(log.read_text(encoding="utf-8"))
            if data.get("type") == "result" and not data.get("is_error", False) and "error" not in data:
                completed.add((lib_dir.name, fn_name))
    return completed


def dispatch_hypo_c(target: Target, worker_dir: Path, model: str) -> dict:
    """Run /hypo_c against `target` from `worker_dir`. Returns the parsed
    Claude JSON output (or a fabricated error dict on timeout / bad JSON)."""
    claude = shutil.which("claude") or "claude"
    payload = {
        "library": target.library,
        "fn_name": target.fn_name,
        "source_path": str(target.source_path),
        "include_dirs": [str(d) for d in target.include_dirs],
        "extra_cflags": target.extra_cflags,
        "call_id": target.call_id,
        "out_dir": str(target.harness_dir),
    }
    target.harness_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [
                claude,
                "--output-format", "json",
                "-p", f"/hypo_c {json.dumps(payload)}",
                "--allowedTools",
                "Bash(bash:*)", "Bash(gcc:*)", "Bash(pytest:*)",
                "Bash(python:*)", "Bash(python3:*)",
                "Edit(*.c)", "Edit(*.cc)", "Edit(*.sh)", "Edit(*.py)", "Edit(*.md)",
                "Write(*.c)", "Write(*.cc)", "Write(*.sh)", "Write(*.py)", "Write(*.md)",
                "Read", "Todo",
                "--add-dir", str(target.source_path.parent),
                "--add-dir", str(target.harness_dir),
                "--add-dir", str(REPO_ROOT),
                "--permission-mode", "acceptEdits",
                "--model", model,
            ],
            capture_output=True, text=True,
            timeout=DISPATCH_TIMEOUT,
            cwd=str(worker_dir),
        )
        data = json.loads(proc.stdout) if proc.stdout else {"error": "empty stdout"}
        if "error" not in data and not isinstance(data, dict):
            data = {"error": "non-dict claude response", "raw": str(data)[:500]}
    except json.JSONDecodeError:
        data = {"error": "invalid claude JSON",
                "stdout_tail": proc.stdout[-2000:] if 'proc' in locals() else "",
                "stderr_tail": proc.stderr[-2000:] if 'proc' in locals() else ""}
    except subprocess.TimeoutExpired:
        data = {"error": "claude call timed out", "timeout": DISPATCH_TIMEOUT}

    data["call_id"] = target.call_id
    data["library"] = target.library
    data["fn_name"] = target.fn_name
    data["timestamp"] = datetime.now().isoformat()

    log_dir = RESULTS_DIR / target.library / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"claude_call_{target.call_id}.json").write_text(
        json.dumps(data, indent=2), encoding="utf-8")
    return data


def collect_results(target: Target, worker_dir: Path) -> list[str]:
    """Move bug reports + remaining artifacts from worker_dir to the
    per-target results tree. Returns the list of bug-report filenames."""
    lib_dir = RESULTS_DIR / target.library
    bug_reports_dir = lib_dir / "bug_reports"
    bug_reports_dir.mkdir(parents=True, exist_ok=True)

    bug_names: list[str] = []
    for br in worker_dir.glob("bug_report_*.md"):
        shutil.move(str(br), str(bug_reports_dir / br.name))
        bug_names.append(br.name)

    # The agent writes most artifacts directly into target.harness_dir
    # (which is in --add-dir), but stragglers in worker_dir are swept.
    for item in worker_dir.iterdir():
        if item.name.startswith("."):
            continue
        dst = target.harness_dir / item.name
        if item.is_file():
            shutil.copy(str(item), str(dst))
        elif item.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(str(item), str(dst))

    mapping = lib_dir / "call_mappings.jsonl"
    row = {
        "call_id": target.call_id,
        "library": target.library,
        "fn_name": target.fn_name,
        "timestamp": datetime.now().isoformat(),
        "bug_reports": bug_names,
        "harness_dir": str(target.harness_dir.relative_to(REPO_ROOT)),
    }
    with mapping.open("a", encoding="utf-8") as f:
        json.dump(row, f)
        f.write("\n")

    # Clean worker dir for reuse, preserving .claude.
    for item in worker_dir.iterdir():
        if item.name == ".claude":
            continue
        if item.is_file():
            item.unlink()
        else:
            shutil.rmtree(item)

    return bug_names


def test_target(task: tuple, model: str) -> None:
    """One unit of work: dispatch /hypo_c + collect results."""
    worker_id, target = task
    worker_dir = get_worker_dir(worker_id)
    # Clean any stragglers from a prior dispatch.
    for item in worker_dir.iterdir():
        if item.name == ".claude":
            continue
        if item.is_file():
            item.unlink()
        else:
            shutil.rmtree(item)

    data = dispatch_hypo_c(target, worker_dir, model)
    bug_names = collect_results(target, worker_dir)

    cost = data.get("total_cost_usd", 0)
    duration = data.get("duration_api_ms", 0) / 1000.0
    err = ""
    if "error" in data:
        err = f" [ERROR: {str(data['error'])[:60]}]"
    elif data.get("is_error"):
        err = f" [ERROR: {str(data.get('result',''))[:60]}]"

    global completed_count
    with progress_lock:
        completed_count += 1
        prog = f"[{completed_count}/{total_count}]"
    print(f"✓ {prog} {target.library}/{target.fn_name} "
          f"(${cost:.4f}, {duration:.1f}s, {target.call_id}){err}")
    if bug_names:
        print(f"   🐛 {len(bug_names)} bug report(s)")


def run_parallel(targets: list[Target], max_workers: int, model: str) -> None:
    completed = get_completed_targets()
    todo = [t for t in targets if (t.library, t.fn_name) not in completed]
    if completed:
        print(f"Skipping {len(targets) - len(todo)} already-completed targets")
    if not todo:
        print("Nothing to do.")
        return

    global total_count, completed_count
    total_count = len(todo)
    completed_count = 0
    tasks = [(i % max_workers, t) for i, t in enumerate(todo)]
    print(f"\n🚀 Dispatching /hypo_c on {len(todo)} targets ({max_workers} workers)...")
    start = time.time()
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = [ex.submit(test_target, task, model) for task in tasks]
        for f in futs:
            f.result()
    print(f"\n✅ Done in {(time.time()-start)/60:.1f} min. Artifacts under c-harnesses/.")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", nargs="?", default=str(DEFAULT_MANIFEST), type=Path)
    p.add_argument("--library", help="Filter to one library")
    p.add_argument("--fn", help="Filter to one function")
    p.add_argument("--max-workers", type=int, default=MAX_WORKERS)
    p.add_argument("--model", choices=["opus", "sonnet", "haiku"], default="opus")
    p.add_argument("--list", action="store_true",
                   help="Print targets and exit (no dispatch)")
    args = p.parse_args()

    manifest = load_manifest(args.manifest)
    targets = list(enumerate_targets(manifest))
    if args.library:
        targets = [t for t in targets if t.library == args.library]
    if args.fn:
        targets = [t for t in targets if t.fn_name == args.fn]
    if not targets:
        print("(no targets after filtering)", file=sys.stderr)
        return 1

    if args.list:
        for t in targets:
            print(f"{t.library:10s} {t.fn_name:14s} call_id={t.call_id}  source={t.source_path}")
        return 0

    run_parallel(targets, args.max_workers, args.model)
    return 0


if __name__ == "__main__":
    sys.exit(main())
