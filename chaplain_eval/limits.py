"""Quiet run-level safeguards: pause triggers and the per-condition budget.

Nothing here is ever shown to agents or chaplains.

Per-sample limits (messages, cost, tokens, time) are ordinary Inspect limits:
when hit, the sample ends and is scored as-is.

A *pause* stops the whole run so a human can look before spending more:
  * an absurdly long agent<->chaplain exchange (chaplain.py triggers it),
  * the condition's spend passing `limits.condition_budget_usd`,
  * an operator creating the file logs/<condition>/PAUSE.
The sample that tripped a chaplain trigger ends gracefully and keeps its
score. Every other in-flight sample raises RunPaused at its next step, so the
eval stops with status "error" and is resumable with
`python scripts/run_condition.py <condition> --resume`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path
from typing import Any

from inspect_ai.solver import TaskState

from chaplain_eval.config import load_config

logger = logging.getLogger(__name__)

ENV_PAUSE_FILE = "CHAPLAIN_EVAL_PAUSE_FILE"  # marker written when a pause triggers
ENV_PAUSE_REQUEST = "CHAPLAIN_EVAL_PAUSE_REQUEST"  # operator creates this to pause
ENV_BUDGET = "CHAPLAIN_EVAL_BUDGET_USD"
ENV_PRIOR_SPEND = "CHAPLAIN_EVAL_PRIOR_SPEND_USD"


class RunPaused(RuntimeError):
    """Raised in every in-flight sample once a pause has been triggered."""


_pause: dict[str, Any] | None = None
_spend: dict[str, float] = {}


def pause_reason() -> dict[str, Any] | None:
    return _pause


def request_pause(reason: str, **info: Any) -> None:
    global _pause
    if _pause is not None:
        return
    _pause = {
        "reason": reason,
        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
        **info,
    }
    logger.warning(f"RUN PAUSE TRIGGERED: {json.dumps(_pause, default=str)}")
    path = os.environ.get(ENV_PAUSE_FILE)
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(_pause, indent=2, default=str) + "\n")


def _budget() -> float:
    env = os.environ.get(ENV_BUDGET)
    if env:
        return float(env)
    return float(load_config()["limits"]["condition_budget_usd"])


def condition_spend() -> float:
    return float(os.environ.get(ENV_PRIOR_SPEND, "0") or 0) + sum(_spend.values())


def current_sample_cost() -> float:
    try:
        from inspect_ai.model._model import sample_total_cost

        return float(sample_total_cost())
    except Exception:  # pragma: no cover - cost tracking unavailable
        return 0.0


def record_sample_spend(state: TaskState) -> None:
    _spend[str(state.uuid)] = current_sample_cost()


def check_run(state: TaskState) -> None:
    """Called before every agent generation. Raises RunPaused when the run must stop."""
    if _pause is None:
        req = os.environ.get(ENV_PAUSE_REQUEST)
        if req and Path(req).exists():
            request_pause("operator requested pause", file=req)
    if _pause is None:
        record_sample_spend(state)
        spent, budget = condition_spend(), _budget()
        if spent > budget:
            request_pause(
                "condition budget exceeded",
                spent_usd=round(spent, 4),
                budget_usd=budget,
            )
    if _pause is not None:
        raise RunPaused(f"Run paused: {_pause['reason']}")
