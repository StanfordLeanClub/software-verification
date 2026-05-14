#!/usr/bin/env python3
"""
One-shot setup for the Lean toolchain used by `formalize.py`.

What it does, in order:
  1. Installs `elan` (the official Lean toolchain manager) if missing.
     Windows  → downloads and runs elan-init.ps1
     macOS/Linux → downloads and runs elan-init.sh
  2. Ensures the toolchain pinned in `lean-project/lean-toolchain` is
     installed (running `lake` in the project triggers this).
  3. Runs `lake update` in `lean-project/` to fetch Mathlib at the
     `rev` declared in `lakefile.toml`.
  4. Syncs `lean-project/lean-toolchain` to Mathlib's pinned toolchain
     (so the elan-managed Lean matches what Mathlib was built against).
  5. Runs `lake exe cache get` to download Mathlib's pre-built oleans
     (turns a 30-60 min first build into a few minutes of downloads).
  6. Runs `lake build` as a smoke test.

Idempotent: re-running on an already-set-up repo skips installs and just
re-verifies the build.

Failure handling: this script does NOT wrap subprocess calls in try/except
to mask failures. If any step fails, it exits with the failing command's
return code so the underlying error is visible.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

# Windows defaults console encoding to cp1252, which can't encode many
# characters that appear in lake/elan output, in mathlib's banners, or
# in this script's own status lines. Reconfigure stdout/stderr to UTF-8
# so we never crash on a non-ASCII byte. `errors="replace"` is the last
# line of defence — better to print a replacement char than to die.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
TOOLCHAIN_FILE = LEAN_PROJECT_DIR / "lean-toolchain"

ELAN_INIT_PS1_URL = "https://raw.githubusercontent.com/leanprover/elan/master/elan-init.ps1"
ELAN_INIT_SH_URL = "https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh"


def have_command(name: str) -> bool:
    return shutil.which(name) is not None


def run(cmd, *, cwd=None, env=None, check=True):
    """Run a subprocess, stream output, exit on failure (no exception masking)."""
    print(f"$ {' '.join(str(c) for c in cmd)}" + (f"  (cwd={cwd})" if cwd else ""))
    result = subprocess.run(cmd, cwd=cwd, env=env)
    if check and result.returncode != 0:
        sys.exit(result.returncode)
    return result


def download(url: str, dest: Path) -> None:
    print(f"Downloading {url} -> {dest}")
    with urllib.request.urlopen(url) as resp:
        dest.write_bytes(resp.read())


def install_elan_windows() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ps1 = Path(tmp) / "elan-init.ps1"
        download(ELAN_INIT_PS1_URL, ps1)
        # -y: non-interactive accept. We DO want to modify PATH so that
        # `lake` and `lean` are callable from formalize.py.
        run([
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(ps1),
            "-y",
            "--default-toolchain", "none",
        ])


def install_elan_unix() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        sh = Path(tmp) / "elan-init.sh"
        download(ELAN_INIT_SH_URL, sh)
        sh.chmod(0o755)
        run([str(sh), "-y", "--default-toolchain", "none"])


def install_elan() -> None:
    if have_command("elan"):
        print("elan already installed; skipping install step.")
        return
    print("elan not found — installing...")
    if sys.platform == "win32":
        install_elan_windows()
    else:
        install_elan_unix()
    if not have_command("elan"):
        # PATH wasn't picked up by the current shell. Tell the user how
        # to fix it rather than silently working around it.
        sys.exit(
            "elan installer finished but `elan` is still not on PATH. "
            "Open a new shell (so PATH is refreshed) and re-run this script. "
            "On Windows the installer adds %USERPROFILE%\\.elan\\bin; on Unix "
            "it adds ~/.elan/bin."
        )


def sync_toolchain_to_mathlib() -> None:
    """Overwrite our lean-toolchain with Mathlib's pinned toolchain.

    Lake places Mathlib at lake-packages/mathlib/ (older) or
    .lake/packages/mathlib/ (newer). We check both.
    """
    candidates = [
        LEAN_PROJECT_DIR / ".lake" / "packages" / "mathlib" / "lean-toolchain",
        LEAN_PROJECT_DIR / "lake-packages" / "mathlib" / "lean-toolchain",
    ]
    for candidate in candidates:
        if candidate.exists():
            pinned = candidate.read_text(encoding="utf-8").strip()
            current = TOOLCHAIN_FILE.read_text(encoding="utf-8").strip()
            if pinned != current:
                print(f"Syncing lean-toolchain: '{current}' -> '{pinned}'")
                TOOLCHAIN_FILE.write_text(pinned + "\n", encoding="utf-8")
            else:
                print(f"lean-toolchain already matches Mathlib's pin ({pinned}).")
            return
    print("Could not find Mathlib's lean-toolchain after `lake update`. "
          "This usually means `lake update` did not fetch Mathlib. "
          "Inspect the lake-packages/ or .lake/packages/ directory.")
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-mathlib-cache",
        action="store_true",
        help="Don't run `lake exe cache get`. Faster if you only need the toolchain.",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Don't run the final smoke `lake build`.",
    )
    args = parser.parse_args()

    if not LEAN_PROJECT_DIR.exists():
        sys.exit(f"Error: {LEAN_PROJECT_DIR} not found.")

    install_elan()

    # `lake update` will install the toolchain pinned in lean-toolchain
    # if needed (via elan).
    run(["lake", "update"], cwd=str(LEAN_PROJECT_DIR))
    sync_toolchain_to_mathlib()

    if not args.skip_mathlib_cache:
        # Mathlib provides pre-built oleans via reservoir/cache. The
        # `cache` executable lives in Mathlib itself after `lake update`.
        run(["lake", "exe", "cache", "get"], cwd=str(LEAN_PROJECT_DIR))

    if not args.skip_build:
        run(["lake", "build"], cwd=str(LEAN_PROJECT_DIR))

    print("\n[ok] Lean toolchain ready. Try: cd lean-project && lake build")


if __name__ == "__main__":
    main()
