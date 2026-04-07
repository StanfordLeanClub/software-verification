"""Load pipeline/config.yaml into AppConfig.

Paths in YAML (results_dir, lean_project_root, c_sources_dir) are resolved
relative to the directory that contains the config file — i.e. pipeline/ when
using the default layout — not the process cwd.

Optional ``model_profile`` selects a preset from ``model_profiles``; the chosen
mapping is merged under ``model`` (and under a non-empty ``prove_model``) so
you can switch backends by changing one key. CLI ``--model-profile`` overrides
the YAML ``model_profile`` value. If ``model.api_key`` is empty and ``model.base_url``
points at Mistral (``mistral.ai``), ``MISTRAL_API_KEY`` is read from the environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class ModelConfig:
    base_url: str
    model_name: str
    api_key: str


@dataclass(frozen=True)
class PathsConfig:
    results_dir: Path
    lean_project_root: Path
    c_sources_dir: Path


@dataclass(frozen=True)
class LimitsConfig:
    max_prove_iterations: int
    max_translate_attempts: int
    max_translate_tool_calls: int
    max_prove_tool_calls: int
    max_generate_tests_attempts: int
    max_generated_theorems: int
    max_c_harness_repair_attempts: int


@dataclass(frozen=True)
class GccConfig:
    executable: str
    standard: str


@dataclass(frozen=True)
class TimeoutsConfig:
    lean_seconds: float
    gcc_seconds: float
    llm_seconds: float


@dataclass(frozen=True)
class ProveModelConfig:
    """OpenAI-compatible endpoint for the prove loop (e.g. Mistral Leanstral API or local vLLM).

    ``reasoning_effort`` is sent as a top-level chat-completions field via the OpenAI client's
    ``extra_body`` (Mistral: ``reasoning_effort`` ``high`` | ``none``). Omit or set to None for
    servers that reject unknown JSON keys (e.g. many local vLLM setups).
    """

    base_url: str
    model_name: str
    api_key: str
    llm_seconds: float
    reasoning_effort: str | None


@dataclass(frozen=True)
class GenerateTestsModelConfig:
    """OpenAI-compatible endpoint for generate_tests / generate_theorems only (optional override)."""

    base_url: str
    model_name: str
    api_key: str
    llm_seconds: float


@dataclass(frozen=True)
class AppConfig:
    model: ModelConfig
    prove_model: ProveModelConfig
    generate_tests_model: GenerateTestsModelConfig
    paths: PathsConfig
    limits: LimitsConfig
    gcc: GccConfig
    timeouts: TimeoutsConfig


def _apply_model_profile(raw: dict, *, profile_override: str | None) -> None:
    """Merge ``model_profiles[profile]`` into ``model`` and non-empty ``prove_model``."""

    name_src = profile_override if profile_override is not None else raw.get("model_profile")
    if name_src is None:
        return
    if not isinstance(name_src, str) or not name_src.strip():
        return
    name = name_src.strip()
    profiles = raw.get("model_profiles")
    if not isinstance(profiles, dict):
        raise ValueError("model_profiles must be a mapping when model_profile is set")
    if name not in profiles:
        raise ValueError(
            f"Unknown model_profile {name!r}; add it under model_profiles (keys: {sorted(profiles)!r})"
        )
    prof = profiles[name]
    if not isinstance(prof, dict):
        raise ValueError(f"model_profiles[{name!r}] must be a mapping")

    bu = prof.get("base_url")
    mn = prof.get("model_name")
    if not bu or not isinstance(bu, str):
        raise ValueError(f"model_profiles[{name!r}].base_url must be a non-empty string")
    if not mn or not isinstance(mn, str):
        raise ValueError(f"model_profiles[{name!r}].model_name must be a non-empty string")
    pkey = prof.get("api_key", "") or ""
    if not isinstance(pkey, str):
        raise ValueError(f"model_profiles[{name!r}].api_key must be a string")

    user_model = raw.get("model")
    if user_model is None:
        user_model = {}
    elif not isinstance(user_model, dict):
        raise ValueError("model must be a mapping")
    raw["model"] = {**prof, **user_model}

    pm = raw.get("prove_model")
    if isinstance(pm, dict):
        if not pm:
            raw.pop("prove_model", None)
        else:
            raw["prove_model"] = {**prof, **pm}


def load_config(
    config_path: Path | None = None,
    *,
    model_profile: str | None = None,
) -> AppConfig:
    if config_path is None:
        config_path = Path(__file__).resolve().parent / "config.yaml"
    config_path = config_path.resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"Config not found: {config_path}")

    base = config_path.parent
    with config_path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise ValueError("config.yaml must be a mapping at the top level")

    _apply_model_profile(raw, profile_override=model_profile)

    def req(section: str) -> dict:
        s = raw.get(section)
        if not isinstance(s, dict):
            raise KeyError(f"Missing or invalid section: {section}")
        return s

    m = req("model")
    p = req("paths")
    lim = req("limits")
    g = req("gcc")
    t = req("timeouts")

    base_url = m.get("base_url")
    model_name = m.get("model_name")
    if not base_url or not isinstance(base_url, str):
        raise ValueError("model.base_url must be a non-empty string")
    if not model_name or not isinstance(model_name, str):
        raise ValueError("model.model_name must be a non-empty string")
    api_key = m.get("api_key", "") or ""
    if not isinstance(api_key, str):
        raise ValueError("model.api_key must be a string")
    if not api_key.strip() and "mistral.ai" in base_url.lower():
        api_key = os.environ.get("MISTRAL_API_KEY", "")

    results_rel = p.get("results_dir", "results")
    lean_rel = p.get("lean_project_root", "lean_stub")
    c_src_rel = p.get("c_sources_dir", "c_sources")
    if not isinstance(results_rel, str) or not isinstance(lean_rel, str):
        raise ValueError("paths.results_dir and paths.lean_project_root must be strings")
    if not isinstance(c_src_rel, str):
        raise ValueError("paths.c_sources_dir must be a string")

    max_iter = lim.get("max_prove_iterations")
    if not isinstance(max_iter, int) or max_iter < 1:
        raise ValueError("limits.max_prove_iterations must be a positive integer")

    max_tr = lim.get("max_translate_attempts", 4)
    if not isinstance(max_tr, int) or max_tr < 1:
        raise ValueError("limits.max_translate_attempts must be a positive integer")

    max_tr_tools = lim.get("max_translate_tool_calls", 8)
    if not isinstance(max_tr_tools, int) or max_tr_tools < 1:
        raise ValueError("limits.max_translate_tool_calls must be a positive integer")

    max_prove_tools = lim.get("max_prove_tool_calls", 6)
    if not isinstance(max_prove_tools, int) or max_prove_tools < 1:
        raise ValueError("limits.max_prove_tool_calls must be a positive integer")

    max_tests_attempts = lim.get("max_generate_tests_attempts", 3)
    if not isinstance(max_tests_attempts, int) or max_tests_attempts < 1:
        raise ValueError("limits.max_generate_tests_attempts must be a positive integer")

    max_th = lim.get("max_generated_theorems", 8)
    if not isinstance(max_th, int) or max_th < 1:
        raise ValueError("limits.max_generated_theorems must be a positive integer")

    max_c_repair = lim.get("max_c_harness_repair_attempts", 2)
    if not isinstance(max_c_repair, int) or max_c_repair < 0:
        raise ValueError("limits.max_c_harness_repair_attempts must be a non-negative integer")

    gcc_exe = g.get("executable", "gcc")
    gcc_std = g.get("standard", "c99")
    if not isinstance(gcc_exe, str) or not isinstance(gcc_std, str):
        raise ValueError("gcc.executable and gcc.standard must be strings")

    def fnum(name: str, default: float) -> float:
        v = t.get(name, default)
        if not isinstance(v, (int, float)) or float(v) <= 0:
            raise ValueError(f"timeouts.{name} must be a positive number")
        return float(v)

    llm_default = fnum("llm_seconds", 600.0)

    def _parse_reasoning_effort(value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("prove_model.reasoning_effort must be a string, null, or omitted")
        v = value.strip().lower()
        if v in ("high", "none"):
            return v
        raise ValueError(
            "prove_model.reasoning_effort must be 'high', 'none', or omitted "
            "(Mistral adjustable reasoning; omit for OpenAI-compatible servers that reject it)"
        )

    pm_raw = raw.get("prove_model")
    if pm_raw is None:
        prove_cfg = ProveModelConfig(
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            api_key=api_key,
            llm_seconds=llm_default,
            reasoning_effort=None,
        )
    elif isinstance(pm_raw, dict):
        pb = pm_raw.get("base_url") or base_url
        pname = pm_raw.get("model_name") or model_name
        if not isinstance(pb, str) or not pb.strip():
            raise ValueError("prove_model.base_url must be a non-empty string when prove_model is set")
        if not isinstance(pname, str) or not pname.strip():
            raise ValueError("prove_model.model_name must be a non-empty string when prove_model is set")
        pkey = pm_raw.get("api_key", "") or ""
        if not isinstance(pkey, str):
            raise ValueError("prove_model.api_key must be a string")
        if not pkey.strip():
            pkey = api_key
        p_llm = pm_raw.get("llm_seconds")
        if p_llm is None:
            prove_llm = llm_default
        elif isinstance(p_llm, (int, float)) and float(p_llm) > 0:
            prove_llm = float(p_llm)
        else:
            raise ValueError("prove_model.llm_seconds must be a positive number when set")
        prove_cfg = ProveModelConfig(
            base_url=pb.rstrip("/"),
            model_name=pname,
            api_key=pkey,
            llm_seconds=prove_llm,
            reasoning_effort=_parse_reasoning_effort(pm_raw.get("reasoning_effort")),
        )
    else:
        raise ValueError("prove_model must be a mapping or omitted")

    gtm_raw = raw.get("generate_tests_model")
    if gtm_raw is None:
        generate_tests_cfg = GenerateTestsModelConfig(
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            api_key=api_key,
            llm_seconds=llm_default,
        )
    elif isinstance(gtm_raw, dict):
        gb = gtm_raw.get("base_url") or base_url
        gname = gtm_raw.get("model_name") or model_name
        if not isinstance(gb, str) or not gb.strip():
            raise ValueError(
                "generate_tests_model.base_url must be a non-empty string when generate_tests_model is set"
            )
        if not isinstance(gname, str) or not gname.strip():
            raise ValueError(
                "generate_tests_model.model_name must be a non-empty string when generate_tests_model is set"
            )
        gkey = gtm_raw.get("api_key", "") or ""
        if not isinstance(gkey, str):
            raise ValueError("generate_tests_model.api_key must be a string")
        if not gkey.strip():
            gkey = api_key
        g_llm = gtm_raw.get("llm_seconds")
        if g_llm is None:
            tests_llm = llm_default
        elif isinstance(g_llm, (int, float)) and float(g_llm) > 0:
            tests_llm = float(g_llm)
        else:
            raise ValueError("generate_tests_model.llm_seconds must be a positive number when set")
        generate_tests_cfg = GenerateTestsModelConfig(
            base_url=gb.rstrip("/"),
            model_name=gname,
            api_key=gkey,
            llm_seconds=tests_llm,
        )
    else:
        raise ValueError("generate_tests_model must be a mapping or omitted")

    return AppConfig(
        model=ModelConfig(
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            api_key=api_key,
        ),
        prove_model=prove_cfg,
        generate_tests_model=generate_tests_cfg,
        paths=PathsConfig(
            results_dir=(base / results_rel).resolve(),
            lean_project_root=(base / lean_rel).resolve(),
            c_sources_dir=(base / c_src_rel).resolve(),
        ),
        limits=LimitsConfig(
            max_prove_iterations=max_iter,
            max_translate_attempts=max_tr,
            max_translate_tool_calls=max_tr_tools,
            max_prove_tool_calls=max_prove_tools,
            max_generate_tests_attempts=max_tests_attempts,
            max_generated_theorems=max_th,
            max_c_harness_repair_attempts=max_c_repair,
        ),
        gcc=GccConfig(executable=gcc_exe, standard=gcc_std),
        timeouts=TimeoutsConfig(
            lean_seconds=fnum("lean_seconds", 120.0),
            gcc_seconds=fnum("gcc_seconds", 60.0),
            llm_seconds=llm_default,
        ),
    )
