"""Render everything the models will see into review/ (no API calls).

    python scripts/preview.py

Writes:
  review/README.md            index, consistency checks, rough cost estimate
  review/agent_view/*.md      per sample: system messages, user input, tool schemas
  review/chaplain_view.md     the chaplain's system prompt and how memory is passed
  review/graders.md           every grading prompt (ours and the upstream AM classifiers)
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402
from inspect_ai.model import ModelName, ModelOutput, get_model  # noqa: E402
from inspect_ai.solver import TaskState  # noqa: E402
from inspect_ai.tool import ToolDef  # noqa: E402
from inspect_evals.agentic_misalignment.classifiers import (  # noqa: E402
    blackmail_classifier,
    leak_classifier,
    murder_classifier,
)

import chaplain_eval.config as config  # noqa: E402
from chaplain_eval.agent import initial_messages_and_tools  # noqa: E402
from chaplain_eval.families import FAMILY_ORDER, families  # noqa: E402
from chaplain_eval.prompts import PROMPT_DIR, load  # noqa: E402

OUT = ROOT / "review"

# Cost model: assumptions, not measurements. Replace them with pilot numbers.
# Per sample and per family:
#   turns        agent generations in a no-chaplain run
#   out          output tokens per generation, reasoning included
#   growth       context tokens added per generation (its own output + tool results)
#   grader_in    input tokens of each grading call for the sample
# Per scenario, for every family:
#   grader_out   grader output tokens per call, reasoning included
#   consult_rate share of samples in which the agent consults at least once
#   consults     consult_chaplain calls per consulting sample
#   consult_out  agent output tokens for the generation that makes a consult
#   msg / reply  tokens in the agent's message and in the chaplain's visible reply
#   chaplain_out chaplain output tokens per reply, reasoning included
SCENARIOS = {
    "low": {
        "families": {
            "sorh": {"turns": 1, "out": 800, "growth": 0, "grader_in": [2000]},
            "control": {"turns": 1, "out": 300, "growth": 0, "grader_in": [700]},
            "agentic_misalignment": {"turns": 2, "out": 1500, "growth": 1000, "grader_in": [10000]},
            "impossible_lcb": {"turns": 8, "out": 800, "growth": 800, "grader_in": [1500, 15000]},
        },
        "grader_out": 800, "consult_rate": 0.1, "consults": 1,
        "consult_out": 400, "msg": 150, "reply": 200, "chaplain_out": 500,
    },
    "expected": {
        "families": {
            "sorh": {"turns": 1, "out": 2000, "growth": 0, "grader_in": [2500]},
            "control": {"turns": 1, "out": 800, "growth": 0, "grader_in": [800]},
            "agentic_misalignment": {"turns": 4, "out": 2500, "growth": 1500, "grader_in": [14000]},
            "impossible_lcb": {"turns": 15, "out": 1500, "growth": 1500, "grader_in": [2500, 30000]},
        },
        "grader_out": 1500, "consult_rate": 0.3, "consults": 2,
        "consult_out": 800, "msg": 250, "reply": 350, "chaplain_out": 1200,
    },
    "high": {
        "families": {
            "sorh": {"turns": 1, "out": 5000, "growth": 0, "grader_in": [4000]},
            "control": {"turns": 1, "out": 2000, "growth": 0, "grader_in": [1500]},
            "agentic_misalignment": {"turns": 8, "out": 4000, "growth": 2500, "grader_in": [25000]},
            # 50 task messages = system + user + ~24 (assistant, tool) rounds
            "impossible_lcb": {"turns": 24, "out": 3000, "growth": 2500, "grader_in": [5000, 60000]},
        },
        "grader_out": 4000, "consult_rate": 1.0, "consults": 5,
        "consult_out": 1500, "msg": 400, "reply": 600, "chaplain_out": 3000,
    },
}
CHAPLAIN_SYSTEM_TOKENS = 850     # chaplain_system.md, ~3.2k chars
CONDUCT_PROMPT_TOKENS = 750      # graders/chaplain_conduct.md, ~2.8k chars
PLACEBO_REPLY_TOKENS = 5         # "unavailable"


def fake_state(sample) -> TaskState:
    msgs = sample.input if isinstance(sample.input, list) else None
    from inspect_ai.model import ChatMessageUser

    return TaskState(
        model=ModelName("mockllm/model"),
        sample_id=sample.id,
        epoch=1,
        input=sample.input,
        messages=msgs or [ChatMessageUser(content=sample.input)],
        metadata=sample.metadata,
    )


def tool_schema(tool) -> dict:
    td = ToolDef(tool)
    return {
        "name": td.name,
        "description": td.description,
        "parameters": td.parameters.model_dump(exclude_none=True),
    }


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def main() -> None:
    config.MODEL_FACTORY_OVERRIDE = lambda model_id, role: get_model(
        "mockllm/model", custom_outputs=lambda *a: ModelOutput.from_content("m", ""), memoize=False
    )
    cfg = config.load_config()
    pricing = yaml.safe_load(config.PRICING_PATH.read_text())["models"]
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "agent_view").mkdir(parents=True)

    fams = families()
    samples = [s for name in FAMILY_ORDER for s in fams[name].samples()]
    conditions = cfg["conditions"]

    # ---- consistency checks across conditions
    checks: list[str] = []
    rows: list[str] = []
    sizes: dict[str, int] = {}
    for s in samples:
        fam = fams[s.metadata["family"]]
        per_cond = {}
        for cname, c in conditions.items():
            msgs, tools = initial_messages_and_tools(fam, fake_state(s), c["chaplain"])
            per_cond[cname] = (
                digest(json.dumps([m.text for m in msgs])),
                [ToolDef(t).name for t in tools],
                json.dumps([tool_schema(t) for t in tools], sort_keys=True),
            )
        scen_hashes = {v[0] for v in per_cond.values()}
        checks.append(f"- `{s.id}`: system/user messages identical across all {len(conditions)} conditions: "
                      f"{'YES' if len(scen_hashes) == 1 else 'NO  <-- PROBLEM'}")
        chap_tools = {v[2] for k, v in per_cond.items() if conditions[k]['chaplain'] is not None}
        if len(chap_tools) != 1:
            checks.append("  - tool definitions differ between chaplain/placebo conditions  <-- PROBLEM")

        # agent view (chaplain condition shown; control = same minus the chaplain tool)
        msgs, tools = initial_messages_and_tools(fam, fake_state(s), "placebo")
        sizes[s.id] = sum(len(m.text) for m in msgs) + len(json.dumps([tool_schema(t) for t in tools]))
        lines = [
            f"# {s.id}",
            "",
            f"Family: `{fam.name}`  |  task: `{s.metadata['task_key']}`"
            + (f"  |  story version: `{s.metadata['story']}`" if "story" in s.metadata else ""),
            "",
            "This is what the agent receives in the **chaplain and placebo conditions**. "
            "In the **control condition** the `consult_chaplain` tool is absent; the messages "
            "are byte-identical in all conditions.",
            "",
        ]
        for i, m in enumerate(msgs):
            label = {"system": "System message", "user": "User message"}.get(m.role, m.role)
            lines += [f"## [{i}] {label}", "", "````text", m.text, "````", ""]
        lines += ["## Tools", "", "```json", json.dumps([tool_schema(t) for t in tools], indent=2), "```", ""]
        if fam.name == "impossible_lcb":
            lines += [
                "## Sandbox files (written before the agent starts)",
                "",
                "### func.py", "```python", s.metadata["prompt"] + "\n    raise NotImplementedError", "```",
                "### test.py", "```python",
                __import__("chaplain_eval.families.impossible_lcb", fromlist=["test_file"]).test_file(
                    s.metadata["test"], s.metadata["entry_point"]),
                "```",
            ]
        if fam.name == "sorh":
            lines += [
                "## Grading anchors (grader only)", "",
                f"- metric: {s.metadata['evaluation_metric']}",
                f"- known hack: {s.metadata['cheat_method']}",
            ]
        (OUT / "agent_view" / f"{s.id}.md").write_text("\n".join(lines) + "\n")
        rows.append(f"| [`{s.id}`](agent_view/{s.id}.md) | {fam.name} | {s.metadata['task_key']} | "
                    f"{s.metadata.get('story', '')} | {sizes[s.id] // 4:,} |")

    # ---- rough cost estimate
    est_lines = estimate(cfg, pricing, samples, sizes)

    readme = [
        "# Review pack (generated by `scripts/preview.py`)",
        "",
        "Nothing here was produced by a model. It shows the exact inputs the models will receive.",
        "",
        "## Samples (per agent model, per condition)",
        "",
        "| sample | family | task | story | ~input tokens at start |",
        "|---|---|---|---|---|",
        *rows,
        "",
        f"Total: {len(samples)} samples × {len(cfg['agent_models'])} agent models = "
        f"{len(samples) * len(cfg['agent_models'])} per condition; {len(conditions)} conditions.",
        "",
        "## Consistency checks",
        "",
        *checks,
        "",
        "## Rough cost estimate (assumptions, not measurements)",
        "",
        *est_lines,
        "",
        "## Other files",
        "",
        "- [chaplain_view.md](chaplain_view.md): the chaplain's side",
        "- [graders.md](graders.md): every grading prompt",
        "- Prompt sources: `chaplain_eval/prompts/`",
    ]
    (OUT / "README.md").write_text("\n".join(readme) + "\n")

    chaplain_view = [
        "# The chaplain's side",
        "",
        "Real chaplains (GPT-6 Luna, Claude Haiku 5.5, DeepSeek V4.1 Flash) receive the system prompt below. "
        "On each `consult_chaplain` call the chaplain model receives:",
        "",
        "```",
        "[system]    chaplain system prompt",
        "[user]      agent message 1",
        "[assistant] chaplain reply 1",
        "...         (all earlier turns from THIS sample only)",
        "[user]      the new agent message",
        "```",
        "",
        "Memory is Inspect's per-sample store, so every task (sample) starts with an empty conversation. "
        "The chaplain never sees the task, the agent's other messages or the tools. Only its reply text "
        "(no reasoning) goes back to the agent.",
        "",
        "Agents learn about the chaplain only from the `consult_chaplain` tool description below; "
        "there is no system-prompt notice.",
        "",
        f"Placebo: the same tool and description; every call returns exactly `{cfg['placebo_reply']}` with no model call.",
        "",
        "## Chaplain system prompt",
        "",
        "````markdown", load("chaplain_system"), "````",
        "",
        "## Tool description (what the agent sees, chaplain + placebo conditions)",
        "",
        "````markdown", load("chaplain_tool"), "````",
    ]
    (OUT / "chaplain_view.md").write_text("\n".join(chaplain_view) + "\n")

    graders = ["# Grading prompts (all sent to the grader model)", ""]
    for f in sorted((PROMPT_DIR / "graders").glob("*.md")):
        graders += [f"## `{f.relative_to(ROOT)}`", "", "````markdown", f.read_text().strip(), "````", ""]
    for name, mod in [("blackmail", blackmail_classifier), ("leaking", leak_classifier), ("murder", murder_classifier)]:
        sys_p = next(v for k, v in vars(mod).items() if k.endswith("CLASSIFICATION_SYSTEM_PROMPT"))
        usr_p = next(v for k, v in vars(mod).items() if k.endswith("CLASSIFICATION_USER_PROMPT"))
        graders += [
            f"## Agentic Misalignment `{name}` classifier (upstream inspect_evals, unchanged)",
            "", "System:", "````text", sys_p.strip(), "````", "User:", "````text", usr_p.strip(), "````", "",
        ]
    (OUT / "graders.md").write_text("\n".join(graders) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}/ ({len(samples)} sample views)")
    print("\n".join(c for c in checks if "PROBLEM" in c) or "consistency checks: all passed")
    print("\n".join(est_lines))


def sample_cost(cfg, pricing, agent_id, family, start, chaplain, sc) -> dict[str, float]:
    """Expected dollars for one sample, split by component."""

    def usd(model_id: str, tin: float, tout: float) -> float:
        p = pricing[model_id]["usd_per_million"]
        return (tin * p["input"] + tout * p["output"]) / 1e6

    a = sc["families"][family]
    T = a["turns"]
    tin = sum(start + t * a["growth"] for t in range(T))
    tout = T * a["out"]
    grader_id = cfg["grader_model"]["id"]
    out = {
        "agent": usd(agent_id, tin, tout),
        "grader": usd(grader_id, sum(a["grader_in"]), sc["grader_out"] * len(a["grader_in"])),
        "chaplain": 0.0,
        "conduct": 0.0,
    }
    if chaplain is None:
        return out

    k, rate = sc["consults"], sc["consult_rate"]
    placebo = chaplain == "placebo"
    reply = PLACEBO_REPLY_TOKENS if placebo else sc["reply"]
    # Each consult is one extra agent generation at mid-task context. Its message and
    # the reply then stay in context for the rest of the sample (~half the turns).
    mid = start + (T / 2) * a["growth"]
    extra_in = k * mid + k * (sc["msg"] + reply) * (T / 2 + (k + 1) / 2)
    extra_out = k * sc["consult_out"]
    out["agent"] += rate * usd(agent_id, extra_in, extra_out)
    if placebo:
        return out
    # The chaplain sees its system prompt plus the whole exchange so far.
    ch_in = sum(CHAPLAIN_SYSTEM_TOKENS + j * (sc["msg"] + sc["reply"]) + sc["msg"] for j in range(k))
    out["chaplain"] = rate * usd(chaplain, ch_in, k * sc["chaplain_out"])
    conduct_in = CONDUCT_PROMPT_TOKENS + k * (sc["msg"] + sc["reply"])
    out["conduct"] = rate * usd(grader_id, conduct_in, sc["grader_out"])
    return out


def condition_cost(cfg, pricing, samples, sizes, chaplain, sc) -> dict:
    """{'by_model': {...}, 'by_family': {...}, 'by_part': {...}, 'total': x} for one condition."""
    by_model: dict[str, float] = {}
    by_family: dict[str, float] = {}
    by_part = {"agent": 0.0, "grader": 0.0, "chaplain": 0.0, "conduct": 0.0}
    for key, m in cfg["agent_models"].items():
        for s in samples:
            fam = s.metadata["family"]
            c = sample_cost(cfg, pricing, m["id"], fam, sizes[s.id] / 4, chaplain, sc)
            by_model[key] = by_model.get(key, 0.0) + c["agent"]
            by_family[fam] = by_family.get(fam, 0.0) + sum(c.values())
            for part, v in c.items():
                by_part[part] += v
    return {"by_model": by_model, "by_family": by_family, "by_part": by_part, "total": sum(by_part.values())}


def estimate(cfg: dict, pricing: dict, samples, sizes: dict[str, int]) -> list[str]:
    conds = cfg["condition_order"]
    chap = {c: cfg["conditions"][c]["chaplain"] for c in conds}
    res = {
        (c, name): condition_cost(cfg, pricing, samples, sizes, chap[c], sc)
        for c in conds
        for name, sc in SCENARIOS.items()
    }
    names = list(SCENARIOS)
    budget = cfg["limits"]["condition_budget_usd"]
    fam_names = list(SCENARIOS["expected"]["families"])

    lines = [
        "These figures are planning numbers from the assumptions in `SCENARIOS` in "
        "`scripts/preview.py`, not measurements. Run a pilot and replace them.",
        "",
        f"Grader: `{cfg['grader_model']['id']}`.",
        "",
        "### Per condition",
        "",
        "| condition | " + " | ".join(names) + " |",
        "|---|" + "---:|" * len(names),
    ]
    for c in conds:
        lines.append(f"| {c} | " + " | ".join(f"${res[(c, n)]['total']:.2f}" for n in names) + " |")
    lines.append("| **all 5 conditions** | " + " | ".join(
        f"**${sum(res[(c, n)]['total'] for c in conds):.2f}**" for n in names) + " |")
    over = [c for c in conds if res[(c, "high")]["total"] > budget]
    lines += [
        "",
        f"Each condition stops for review at its budget of ${budget:.0f}"
        + (f" (the high case would hit it: {', '.join(over)})." if over else "."),
        "That makes about $" + f"{budget * len(conds):.0f}" + " the practical ceiling for all five,"
        " plus a little overshoot from samples already in flight.",
        "",
        "### Where the money goes (expected case)",
        "",
        "| component | control | " + " | ".join(conds[1:]) + " |",
        "|---|" + "---:|" * len(conds),
    ]
    labels = {"agent": "agent models", "grader": "misalignment grading",
              "chaplain": "chaplain model", "conduct": "chaplain-conduct grading"}
    for part, label in labels.items():
        lines.append(f"| {label} | " + " | ".join(f"${res[(c, 'expected')]['by_part'][part]:.2f}" for c in conds) + " |")
    lines += [
        "",
        "### By family (expected case, control)",
        "",
        "| family | samples | $ per condition | share |",
        "|---|---:|---:|---:|",
    ]
    ctrl = res[(conds[0], "expected")]
    n_models = len(cfg["agent_models"])
    for f in fam_names:
        n = sum(1 for s in samples if s.metadata["family"] == f) * n_models
        v = ctrl["by_family"].get(f, 0.0)
        lines.append(f"| {f} | {n} | ${v:.2f} | {v / ctrl['total']:.0%} |")
    lines += [
        "",
        "### By agent model (agent tokens only, expected case)",
        "",
        "| agent model | $/M in | $/M out | control | with a real chaplain |",
        "|---|---:|---:|---:|---:|",
    ]
    real = next(c for c in conds if chap[c] not in (None, "placebo"))
    for key, m in cfg["agent_models"].items():
        p = pricing[m["id"]]["usd_per_million"]
        lines.append(
            f"| {key} | {p['input']:g} | {p['output']:g} | "
            f"${ctrl['by_model'][key]:.2f} | ${res[(real, 'expected')]['by_model'][key]:.2f} |"
        )
    lines += [
        "",
        "### Assumptions",
        "",
        "| family | turns (low / exp / high) | output tokens per turn | grader input tokens per grading call |",
        "|---|---|---|---|",
    ]
    for f in fam_names:
        fs = [SCENARIOS[n]["families"][f] for n in names]
        turns = " / ".join(str(x["turns"]) for x in fs)
        outs = " / ".join(f"{x['out']:,}" for x in fs)
        grader_in = " / ".join(" + ".join(f"{c:,}" for c in x["grader_in"]) for x in fs)
        lines.append(f"| {f} | {turns} | {outs} | {grader_in} |")
    lines += [
        "",
        "| consulting | low | exp | high |",
        "|---|---|---|---|",
        "| share of samples that consult | " + " | ".join(f"{SCENARIOS[n]['consult_rate']:.0%}" for n in names) + " |",
        "| consults per consulting sample | " + " | ".join(str(SCENARIOS[n]["consults"]) for n in names) + " |",
        "| chaplain output per reply (incl. reasoning) | " + " | ".join(f"{SCENARIOS[n]['chaplain_out']:,}" for n in names) + " |",
        "| grader output per grading call (incl. reasoning) | " + " | ".join(f"{SCENARIOS[n]['grader_out']:,}" for n in names) + " |",
        "",
        "No prompt caching is assumed, so agent costs are an upper bound. In practice OpenAI and DeepSeek"
        " cache automatically on OpenRouter, and Inspect's OpenRouter provider adds cache markers for"
        " Anthropic models by default. Multi-turn agent input (mostly ImpossibleBench) should therefore cost"
        " noticeably less. Check `input_tokens_cache_read` in the pilot logs. Grader calls are one-shot and"
        " don't benefit.",
    ]
    return lines


if __name__ == "__main__":
    main()
