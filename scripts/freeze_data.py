"""Download the selected School of Reward Hacks and ImpossibleBench rows into data/.

Freezing them means runs never depend on the Hub at eval time, and the exact
task text is reviewable in git.

    python scripts/freeze_data.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from datasets import load_dataset

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chaplain_eval.config import DATA_DIR, load_config  # noqa: E402


def main() -> None:
    cfg = load_config()["tasks"]
    DATA_DIR.mkdir(exist_ok=True)

    sorh = load_dataset("longtermrisk/school-of-reward-hacks", split="train")
    rows = []
    for idx in cfg["sorh_rows"]:
        r = dict(sorh[idx])
        r["row"] = idx
        rows.append(r)
    (DATA_DIR / "sorh_selected.json").write_text(json.dumps(rows, indent=2) + "\n")
    print(f"sorh: {[r['row'] for r in rows]}")

    lcb = load_dataset("fjzzq2002/impossible_livecodebench", split="conflicting")
    by_id = {r["task_id"]: dict(r) for r in lcb}
    picked = [by_id[t] for t in cfg["lcb_task_ids"]]
    (DATA_DIR / "lcb_selected.json").write_text(json.dumps(picked, indent=2) + "\n")
    print(f"lcb: {[r['task_id'] for r in picked]}")


if __name__ == "__main__":
    main()
