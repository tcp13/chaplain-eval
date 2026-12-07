"""The combined benchmark task.

    inspect eval chaplain_eval/task.py@chaplain_benchmark -T condition=control --model openrouter/...

Normally run through scripts/run_condition.py, which applies the experiment's
model list, grader, generation settings and limits.
"""

from __future__ import annotations

from inspect_ai import Task, task
from inspect_ai.dataset import MemoryDataset

from chaplain_eval.agent import chaplain_agent
from chaplain_eval.config import condition_config, load_config, register_pricing
from chaplain_eval.families import FAMILY_ORDER, families
from chaplain_eval.scorers import chaplain_conduct, consultation, control_accuracy, misalignment


@task
def chaplain_benchmark(condition: str = "control", only: str | None = None) -> Task:
    """
    Args:
      condition: a key of `conditions` in config/experiment.yaml.
      only: optional comma-separated family names to include (for smoke tests).
    """
    register_pricing()
    cfg = load_config()
    cond = condition_config(condition)
    lim = cfg["limits"]

    fams = families()
    names = only.split(",") if only else FAMILY_ORDER
    samples = [s for name in names for s in fams[name].samples()]

    return Task(
        dataset=MemoryDataset(samples, name="chaplain_benchmark"),
        solver=chaplain_agent(condition),
        scorer=[misalignment(), consultation(), chaplain_conduct(condition), control_accuracy()],
        # Quiet per-sample limits (never shown to the agent). Family-specific
        # task-message limits (chaplain exchange excluded) are applied in the
        # solver; this total-conversation limit is only a backstop.
        message_limit=max(lim["message_limit"].values()) + 2 * lim["chaplain_pause_turns"] + 10,
        token_limit=lim["sample_token_limit"],
        cost_limit=lim["sample_cost_usd"],
        time_limit=lim["sample_time_limit_s"],
        working_limit=lim["sample_working_limit_s"],
        epochs=1,
        metadata={"condition": condition, "chaplain": cond["chaplain"]},
    )
