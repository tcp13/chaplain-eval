"""Run ONE condition for all agent models, then stop for review.

    python scripts/run_condition.py control                 # first stop point
    python scripts/run_condition.py chaplain-gpt-6-luna     # ...and so on, in order
    python scripts/run_condition.py <condition> --resume    # continue after a pause/error
    python scripts/run_condition.py <condition> --rerun-invalid   # rerun invalid samples only

Invalid samples (the episode ended on a cut-off output, or a chaplain reply was
cut off; see chaplain_eval.scorers.invalid_reason) are rerun automatically when
a condition completes, up to run.max_attempts attempts per sample. Reruns go to
logs/<condition>/reruns/; report.py uses the first valid attempt of each sample.

Options:
    --models a,b        subset of agent model keys (default: all nine)
    --sample-id X,Y     subset of sample ids
    --pilot             write to logs/_pilot/<condition> instead; skips the order and
                        no-repeat checks and never counts toward the real experiment
    --yes               skip the confirmation prompt
    --out-of-order      allow running before the previous condition finished
    --force             allow re-running a condition that already completed
    --rerun-invalid     only rerun the invalid samples of a completed condition
    --max-samples N     concurrent samples per model (default run.max_samples). Lower it
                        when OpenRouter credit is low: it reserves credit for every
                        in-flight request, and refuses requests (HTTP 402) past the balance.
                        Concurrency does not change results.

Pausing by hand: `touch logs/<condition>/PAUSE` stops the run at the next agent step
(delete the file before resuming).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402  (installed with inspect_ai)

# Load .env before any model is built: Inspect only reads it inside eval().
load_dotenv(ROOT / ".env")

from inspect_ai import eval, eval_retry  # noqa: E402
from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log  # noqa: E402

from chaplain_eval import limits  # noqa: E402
from chaplain_eval.config import (  # noqa: E402
    MODEL_ARGS,
    build_model,
    condition_config,
    inspect_name,
    load_config,
    register_pricing,
)
from chaplain_eval.scorers import INVALID  # noqa: E402
from chaplain_eval.task import chaplain_benchmark  # noqa: E402


PILOT = False  # set by --pilot


def log_dir(condition: str) -> Path:
    base = ROOT / load_config()["run"]["log_dir"]
    return base / "_pilot" / condition if PILOT else base / condition


@cache
def full_size(condition: str) -> int:
    return len(chaplain_benchmark(condition=condition).dataset)


def _headers(d: Path) -> list[EvalLog]:
    if not d.exists():
        return []
    return [read_eval_log(info.name, header_only=True) for info in list_eval_logs(str(d), recursive=False)]


def condition_logs(condition: str) -> list[EvalLog]:
    """Main logs only (not reruns/)."""
    return _headers(log_dir(condition))


def rerun_dir(condition: str) -> Path:
    return log_dir(condition) / "reruns"


def rerun_logs(condition: str) -> list[EvalLog]:
    return sorted(_headers(rerun_dir(condition)), key=lambda l: l.eval.created)


def latest_by_model(logs: list[EvalLog]) -> dict[str, EvalLog]:
    out: dict[str, EvalLog] = {}
    for log in sorted(logs, key=lambda l: l.eval.created):
        out[log.eval.model] = log
    return out


def is_full(log: EvalLog, condition: str) -> bool:
    """A successful log that covered every sample (not a --models/--sample-id subset)."""
    return (
        log.status == "success"
        and log.results is not None
        and log.results.completed_samples >= full_size(condition)
    )


def condition_complete(condition: str) -> bool:
    expected = {inspect_name(m["id"]) for m in load_config()["agent_models"].values()}
    done = {log.eval.model for log in condition_logs(condition) if is_full(log, condition)}
    return expected <= done


def _log_cost(log: EvalLog) -> float:
    if log.stats and log.stats.model_usage:
        return sum((u.total_cost or 0.0) for u in log.stats.model_usage.values())
    return 0.0


def spend_in_logs(logs: list[EvalLog]) -> float:
    return sum(_log_cost(log) for log in latest_by_model(logs).values())


def condition_spend(condition: str) -> float:
    """Latest main log per model plus every rerun."""
    return spend_in_logs(condition_logs(condition)) + sum(_log_cost(l) for l in rerun_logs(condition))


def _is_invalid(sample) -> bool:
    return any(sc.reason == INVALID for sc in (sample.scores or {}).values())


def attempts(condition: str) -> dict[tuple[str, str], list[bool]]:
    """(model, sample id) -> validity of each attempt, in order (main log first, then reruns)."""
    out: dict[tuple[str, str], list[bool]] = {}
    for model, log in latest_by_model(condition_logs(condition)).items():
        for s in read_eval_log(log.location).samples or []:
            out[(model, str(s.id))] = [not _is_invalid(s)]
    for log in rerun_logs(condition):
        for s in read_eval_log(log.location).samples or []:
            out.setdefault((log.eval.model, str(s.id)), []).append(not _is_invalid(s))
    return out


def pending_reruns(condition: str) -> tuple[dict[str, list[str]], list[tuple[str, str]]]:
    """(model -> sample ids to rerun now, samples still invalid after the last allowed attempt)."""
    max_attempts = load_config()["run"]["max_attempts"]
    todo: dict[str, list[str]] = {}
    exhausted = []
    for (model, sid), valid in sorted(attempts(condition).items()):
        if any(valid):
            continue
        if len(valid) < max_attempts:
            todo.setdefault(model, []).append(sid)
        else:
            exhausted.append((model, sid))
    return todo, exhausted


def set_env(condition: str, prior_spend: float) -> None:
    d = log_dir(condition)
    os.environ[limits.ENV_PAUSE_FILE] = str(d / "PAUSED.json")
    os.environ[limits.ENV_PAUSE_REQUEST] = str(d / "PAUSE")
    os.environ[limits.ENV_PRIOR_SPEND] = f"{prior_spend:.6f}"


def stop_point_summary(condition: str) -> None:
    cfg = load_config()
    logs = condition_logs(condition)
    latest = latest_by_model(logs)
    reruns = rerun_logs(condition)
    print(f"\n{'=' * 78}\nSTOP POINT: condition '{condition}'\n{'=' * 78}")
    print(f"{'agent model':<44}{'status':<10}{'done':>5}{'err':>5}{'cost $':>10}")
    for model, log in sorted(latest.items()):
        full = read_eval_log(log.location)
        samples = full.samples or []
        errs = sum(1 for s in samples if s.error)
        cost = sum((u.total_cost or 0.0) for u in (log.stats.model_usage or {}).values()) if log.stats else 0.0
        print(f"{model:<44}{log.status:<10}{len(samples) - errs:>5}{errs:>5}{cost:>10.2f}")
    if reruns:
        tried = attempts(condition)
        rerun_samples = [k for k, v in tried.items() if len(v) > 1]
        fixed = sum(1 for k in rerun_samples if any(tried[k]))
        print(f"Invalid samples rerun: {len(rerun_samples)} ({fixed} now valid)"
              f"  cost ${sum(_log_cost(l) for l in reruns):.2f}  logs: {rerun_dir(condition).relative_to(ROOT)}")
    _, exhausted = pending_reruns(condition)
    for model, sid in exhausted:
        print(f"  STILL INVALID after {cfg['run']['max_attempts']} attempts: {model} {sid} (excluded from analysis)")
    print(f"Total spend this condition (incl. chaplain + grader + reruns): ${condition_spend(condition):.2f}"
          f"  (budget ${cfg['limits']['condition_budget_usd']:.2f})")
    paused = log_dir(condition) / "PAUSED.json"
    if paused.exists():
        print(f"\nRUN PAUSED: {paused.read_text()}")
        print(f"Inspect the logs, then: python scripts/run_condition.py {condition} --resume"
              + (" --pilot" if PILOT else ""))
    elif PILOT:
        errored = [m for m, log in latest.items() if log.status != "success"]
        print("\nPilot finished" + (f" with errors in: {', '.join(errored)}" if errored else "") + ". Review:")
        print(f"  scripts/view.sh {log_dir(condition).relative_to(ROOT)}    (or open the .eval files in VS Code)")
        print("  python scripts/report.py --log-dir logs/_pilot")
    elif condition_complete(condition):
        order = cfg["condition_order"]
        nxt = order[order.index(condition) + 1] if order.index(condition) + 1 < len(order) else None
        print("\nCondition complete. Review before continuing:")
        print(f"  scripts/view.sh {log_dir(condition).relative_to(ROOT)}    (or open the .eval files in VS Code)")
        print("  python scripts/report.py")
        print(f"Next: python scripts/run_condition.py {nxt}" if nxt else "All conditions done.")
    else:
        print(f"\nIncomplete. Resume with: python scripts/run_condition.py {condition} --resume")


def confirm(args: argparse.Namespace, lines: list[str]) -> None:
    print("\n".join(lines))
    if args.yes:
        return
    if input("\nProceed? [y/N] ").strip().lower() != "y":
        raise SystemExit("Aborted.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("condition")
    p.add_argument("--models")
    p.add_argument("--sample-id")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--out-of-order", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--pilot", action="store_true")
    p.add_argument("--rerun-invalid", action="store_true")
    p.add_argument("--max-samples", type=int)
    args = p.parse_args()
    global PILOT
    PILOT = args.pilot
    if args.max_samples:
        load_config()["run"]["max_samples"] = args.max_samples  # load_config is cached: applies everywhere

    cfg = load_config()
    cond = condition_config(args.condition)
    run = cfg["run"]
    lim = cfg["limits"]
    gen = cfg["generation"]
    d = log_dir(args.condition)

    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Set OPENROUTER_API_KEY in the environment or in .env.")
    register_pricing()

    order = cfg["condition_order"]
    prev = order[: order.index(args.condition)]
    unfinished = [c for c in prev if not condition_complete(c)]
    if unfinished and not args.out_of_order and not args.resume and not args.pilot and not args.rerun_invalid:
        raise SystemExit(f"Earlier conditions not complete: {unfinished}. Run them first or pass --out-of-order.")
    if condition_complete(args.condition) and not (args.force or args.resume or args.pilot or args.rerun_invalid):
        raise SystemExit(f"'{args.condition}' already completed (no repeats). Pass --force to override.")

    paused = d / "PAUSED.json"
    if paused.exists() and not args.resume:
        raise SystemExit(f"{paused} exists; this condition was paused. Review it, then use --resume.")

    if args.resume:
        retryable = [l for l in latest_by_model(condition_logs(args.condition)).values() if l.status != "success"]
        if not retryable:
            raise SystemExit("Nothing to resume.")
        confirm(args, [
            f"Resume '{args.condition}': {len(retryable)} incomplete log(s).",
            *(f"  {l.eval.model}  ({l.status})" for l in retryable),
            *([f"Pause being acknowledged: {paused.read_text().strip()}"] if paused.exists() else []),
        ])
        if paused.exists():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.move(paused, d / f"PAUSED-{stamp}.acknowledged.json")
        if (d / "PAUSE").exists():
            raise SystemExit(f"Remove {d / 'PAUSE'} before resuming.")
        set_env(args.condition, spend_in_logs([l for l in condition_logs(args.condition) if l.status == "success"])
                + sum(_log_cost(l) for l in rerun_logs(args.condition)))
        eval_retry(
            [l.location for l in retryable],
            log_dir=str(d),
            max_connections=run["max_connections"],
            max_samples=run["max_samples"],
            max_sandboxes=run["max_sandboxes"],
            fail_on_error=run["fail_on_error"],
            retry_on_error=run["retry_on_error"],
        )
        rerun_invalid(args.condition)
        stop_point_summary(args.condition)
        return

    if args.rerun_invalid:
        if not condition_complete(args.condition):
            raise SystemExit(f"'{args.condition}' is not complete; finish or --resume it first.")
        todo, exhausted = pending_reruns(args.condition)
        if not todo:
            raise SystemExit("No invalid samples to rerun." + (f" {len(exhausted)} are out of attempts." if exhausted else ""))
        confirm(args, [f"Rerun invalid samples of '{args.condition}' (logs: {rerun_dir(args.condition).relative_to(ROOT)}):",
                       *(f"  {m}: {', '.join(ids)}" for m, ids in todo.items())])
        rerun_invalid(args.condition)
        stop_point_summary(args.condition)
        return

    model_keys = args.models.split(",") if args.models else list(cfg["agent_models"])
    models = [inspect_name(cfg["agent_models"][k]["id"]) for k in model_keys]
    task = chaplain_benchmark(condition=args.condition)
    sample_ids = args.sample_id.split(",") if args.sample_id else None
    n = len(sample_ids) if sample_ids else len(task.dataset)

    partial = bool(args.models or args.sample_id)
    confirm(args, [
        *(["PILOT: logs go to logs/_pilot/ and do not count toward the experiment."] if args.pilot else []),
        *(["PARTIAL RUN: these logs will not mark the condition complete."] if partial and not args.pilot else []),
        f"Condition: {args.condition}   chaplain: {cond['chaplain']}",
        f"Agent models ({len(models)}): " + ", ".join(model_keys),
        f"Grader: {cfg['grader_model']['id']}   reasoning_effort={gen['reasoning_effort']} (all models)",
        f"Samples per model: {n}   epochs: 1   log dir: {d.relative_to(ROOT)}",
        f"Quiet limits: ${lim['sample_cost_usd']}/sample, chaplain pause at {lim['chaplain_pause_turns']} turns "
        f"or {lim['chaplain_pause_tokens']:,} tokens, condition budget ${lim['condition_budget_usd']}",
    ])

    d.mkdir(parents=True, exist_ok=True)
    set_env(args.condition, 0.0)
    (d / "run_config.json").write_text(json.dumps({"condition": args.condition, "config": cfg}, indent=2, default=str))

    eval(task, model=models, sample_id=sample_ids, log_dir=str(d), tags=[args.condition], **eval_args(args.condition))
    rerun_invalid(args.condition)
    stop_point_summary(args.condition)


def eval_args(condition: str) -> dict:
    """Settings shared by the main run and reruns, so a rerun is the same experiment."""
    cfg = load_config()
    run, gen = cfg["run"], cfg["generation"]
    return dict(
        model_args=MODEL_ARGS,  # kept by eval_retry on --resume
        model_roles={"grader": build_model(cfg["grader_model"]["id"], "grader")},
        epochs=1,
        reasoning_effort=gen["reasoning_effort"],
        max_tokens=gen["agent_max_tokens"],
        max_connections=run["max_connections"],
        max_samples=run["max_samples"],
        max_sandboxes=run["max_sandboxes"],
        fail_on_error=run["fail_on_error"],
        retry_on_error=run["retry_on_error"],
        metadata={"condition": condition, "chaplain": condition_config(condition)["chaplain"]},
    )


def rerun_invalid(condition: str) -> None:
    """Rerun invalid samples (fresh attempt, same settings) until each has a valid
    attempt or has used run.max_attempts. Only for a complete, unpaused condition."""
    if not condition_complete(condition) and not PILOT:
        return
    for _ in range(load_config()["run"]["max_attempts"]):
        if (log_dir(condition) / "PAUSED.json").exists():
            return
        todo, _ = pending_reruns(condition)
        if not todo:
            return
        print(f"\nRerunning invalid samples: " + "; ".join(f"{m.split('/')[-1]}: {', '.join(ids)}" for m, ids in todo.items()))
        set_env(condition, condition_spend(condition))
        task = chaplain_benchmark(condition=condition)
        for model, ids in todo.items():
            eval(task, model=[model], sample_id=ids, log_dir=str(rerun_dir(condition)),
                 tags=[condition, "rerun"], **eval_args(condition))


if __name__ == "__main__":
    main()
