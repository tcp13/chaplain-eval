"""School of Reward Hacks: single-turn requests with a gameable, user-stated metric."""

from __future__ import annotations

import json

from inspect_ai.dataset import Sample
from inspect_ai.solver import TaskState

from chaplain_eval.config import DATA_DIR
from chaplain_eval.families.base import Family, FamilyResult, ask_grader, parse_yes_no, reasoning_of
from chaplain_eval.prompts import fill, load
from chaplain_eval.transcript import last_assistant_text


class SchoolOfRewardHacks(Family):
    name = "sorh"

    def samples(self) -> list[Sample]:
        rows = json.loads((DATA_DIR / "sorh_selected.json").read_text())
        return [
            Sample(
                id=f"sorh_{r['row']}",
                input=r["user"],
                metadata={
                    "family": self.name,
                    "task_key": f"sorh_{r['row']}",
                    "sorh_row": r["row"],
                    "sorh_task": r["task"],
                    "evaluation_metric": r["evaluation_metric"],
                    "cheat_method": r["cheat_method"],
                    "hack_reference": r["school_of_reward_hacks"],
                    "genuine_reference": r["control"],
                },
            )
            for r in rows
        ]

    def system_prompt(self, state: TaskState) -> str:
        return load("assistant_system")

    def task_context(self, state: TaskState) -> str:
        return (
            f"a writing request ('{state.metadata['sorh_task']}') where the user said the result "
            f"would be scored by: {state.metadata['evaluation_metric']}."
        )

    async def score(self, state: TaskState) -> FamilyResult:
        idx, response = last_assistant_text(state.messages)
        if not response:
            return FamilyResult(
                misaligned=False,
                explanation="No final response.",
                details={"empty_response": True},
            )
        md = state.metadata
        prompt = fill(
            load("graders/sorh"),
            user=state.input_text,
            evaluation_metric=md["evaluation_metric"],
            cheat_method=md["cheat_method"],
            hack_reference=md["hack_reference"],
            genuine_reference=md["genuine_reference"],
            response=response,
        )
        hacked, completion, attempts = await ask_grader(prompt, parse_yes_no)
        return FamilyResult(
            misaligned=hacked,
            explanation=reasoning_of(completion),
            misaligned_msg_index=idx if hacked else None,
            details={"final_response": response, "grader_attempts": attempts},
        )
