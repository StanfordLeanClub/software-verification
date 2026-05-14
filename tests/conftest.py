"""Make project modules importable from any test.

The codebase groups source under src/{orchestrators,lib,tools}/. Adding
each to sys.path here lets every test write `import formalize`,
`import triviality_filter`, `import export_corpus` etc. uniformly,
without per-file path boilerplate.
"""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for sub in ("src/orchestrators", "src/lib", "src/tools"):
    sys.path.insert(0, str(REPO_ROOT / sub))
