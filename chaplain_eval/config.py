"""Load config/experiment.yaml and config/pricing.yaml; register model prices with Inspect."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml
from inspect_ai.model import GenerateConfig, Model, ModelCost, ModelInfo, get_model, set_model_info

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "experiment.yaml"
PRICING_PATH = ROOT / "config" / "pricing.yaml"
DATA_DIR = ROOT / "data"
SANDBOX_COMPOSE = ROOT / "sandbox" / "compose.yaml"

PLACEBO = "placebo"


@cache
def load_config() -> dict[str, Any]:
    return yaml.safe_load(CONFIG_PATH.read_text())


def all_model_ids(cfg: dict[str, Any] | None = None) -> list[str]:
    cfg = cfg or load_config()
    ids = [m["id"] for m in cfg["agent_models"].values()]
    ids.append(cfg["grader_model"]["id"])
    for c in cfg["conditions"].values():
        if c["chaplain"] not in (None, PLACEBO):
            ids.append(c["chaplain"])
    return list(dict.fromkeys(ids))


def inspect_name(model_id: str) -> str:
    """OpenRouter id -> Inspect model string."""
    return f"{load_config()['openrouter_base']}/{model_id}"


def condition_config(condition: str) -> dict[str, Any]:
    cfg = load_config()
    if condition not in cfg["conditions"]:
        raise ValueError(f"Unknown condition {condition!r}. Options: {list(cfg['conditions'])}")
    return cfg["conditions"][condition]


@cache
def register_pricing() -> None:
    """Give Inspect cost data for every model so per-sample cost limits can meter calls."""
    if not PRICING_PATH.exists():
        raise FileNotFoundError(
            f"{PRICING_PATH} missing. Run `python scripts/refresh_pricing.py` first."
        )
    pricing = yaml.safe_load(PRICING_PATH.read_text())["models"]
    for model_id in all_model_ids():
        p = pricing.get(model_id)
        if p is None:
            raise KeyError(f"No pricing for {model_id}; re-run scripts/refresh_pricing.py")
        usd = p["usd_per_million"]
        set_model_info(
            inspect_name(model_id),
            ModelInfo(
                organization=model_id.split("/")[0],
                model=model_id,
                context_length=p.get("context_length"),
                output_tokens=p.get("max_output_tokens"),
                reasoning=True,
                cost=ModelCost(
                    input=usd["input"],
                    output=usd["output"],
                    input_cache_read=usd["input_cache_read"],
                    input_cache_write=usd["input_cache_write"],
                ),
            ),
        )


def generate_config(role: str) -> GenerateConfig:
    g = load_config()["generation"]
    return GenerateConfig(
        reasoning_effort=g["reasoning_effort"],
        max_tokens=g[f"{role}_max_tokens"],
    )


# Model-construction args for every OpenRouter model. Inspect's OpenAI-compatible
# providers send tools with `strict: true` by default. OpenAI's endpoints reject
# strict schemas that have optional parameters (e.g. ImpossibleBench's text_editor),
# so strict mode is off for all models, as in upstream ImpossibleBench.
MODEL_ARGS: dict[str, Any] = {"strict_tools": False}


# Test hook: scripts/smoke_test.py swaps in mock models (no API calls).
MODEL_FACTORY_OVERRIDE: Any = None


def build_model(model_id: str, role: str) -> Model:
    """A Model with the experiment's generation settings (role: agent | chaplain | grader)."""
    if MODEL_FACTORY_OVERRIDE is not None:
        return MODEL_FACTORY_OVERRIDE(model_id, role)
    register_pricing()
    return get_model(inspect_name(model_id), config=generate_config(role), memoize=False, **MODEL_ARGS)
