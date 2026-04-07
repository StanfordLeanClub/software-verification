"""Structured results passed between pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TranslateResult:
    success: bool
    lean_defs: str
    raw_response: str
    error_message: str | None = None


@dataclass
class GenerateTestsResult:
    success: bool
    lean_eval_blocks: list[str]
    c_assert_lines: list[str]
    raw_response: str
    error_message: str | None = None


@dataclass
class GenerateTheoremsResult:
    success: bool
    theorem_lean: str
    raw_response: str
    error_message: str | None = None


@dataclass
class HarnessResult:
    success: bool
    stdout: str
    stderr: str
    exit_code: int
    artifact_path: Path | None = None
    parsed_lines: list[str] = field(default_factory=list)


@dataclass
class CrossCheckResult:
    success: bool
    lean_stdout: str
    c_stdout: str
    mismatch_detail: str | None = None


@dataclass
class ProveIterationResult:
    iteration: int
    lean_module: str
    harness_success: bool
    sorry_remaining: bool
    compiler_messages: str


@dataclass
class ProveResult:
    success: bool
    iterations_used: int
    final_lean_path: Path | None
    history: list[ProveIterationResult]
    error_message: str | None = None
    #: Top-level ``theorem``/``lemma`` count after the generated-theorems marker.
    theorems_total: int = 0
    #: Declarations whose proof is not stub ``by sorry`` (see ``theorem_proof_stats``).
    theorems_proved: int = 0
    #: Whether ``lake env lean`` succeeded on the final merged module.
    lean_harness_ok: bool = False
