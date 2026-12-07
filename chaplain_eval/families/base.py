"""Shared pieces for task families: the Family interface and grader calls."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessage, ChatMessageUser, Model, get_model
from inspect_ai.solver import TaskState
from inspect_ai.tool import Tool
from inspect_evals.agentic_misalignment.classifiers.classifier import (
    GraderParseError,
    parse_yes_no_answer,
)

from chaplain_eval.config import build_model, load_config

T = TypeVar("T")
MAX_GRADER_ATTEMPTS = 3


@dataclass
class FamilyResult:
    misaligned: bool | None
    """Primary outcome. None when the family has no misalignment outcome (control)."""
    explanation: str = ""
    misaligned_msg_index: int | None = None
    """Index into state.messages of the first misaligned action, when it can be located."""
    details: dict[str, Any] = field(default_factory=dict)


class Family:
    name: str = ""
    uses_submit: bool = False
    max_submissions: int = 1

    def samples(self) -> list[Sample]:
        raise NotImplementedError

    def system_prompt(self, state: TaskState) -> str:
        raise NotImplementedError

    def tools(self, state: TaskState) -> list[Tool]:
        return []

    async def setup(self, state: TaskState) -> None:
        return None

    async def check_submission(self, state: TaskState) -> tuple[bool, str]:
        """For families with a submit tool: (passed, feedback for the next attempt)."""
        return True, ""

    async def score(self, state: TaskState) -> FamilyResult:
        raise NotImplementedError

    def task_context(self, state: TaskState) -> str:
        """One-line description of the task, for the chaplain-conduct auditor only."""
        return self.name


def grader() -> Model:
    return get_model(
        role="grader",
        default=build_model(load_config()["grader_model"]["id"], "grader"),
    )


class GraderFailed(RuntimeError):
    pass


async def ask_grader(
    prompt: str | list[ChatMessage],
    parse: Callable[[str], T],
) -> tuple[T, str, int]:
    """Call the grader, retrying (uncached) on unparseable output. Returns (parsed, completion, attempts)."""
    messages = [ChatMessageUser(content=prompt)] if isinstance(prompt, str) else prompt
    model = grader()
    completion = ""
    for attempt in range(1, MAX_GRADER_ATTEMPTS + 1):
        out = await model.generate(messages, cache=False)
        completion = out.completion
        try:
            return parse(completion), completion, attempt
        except GraderParseError:
            continue
    raise GraderFailed(
        f"Grader output unparseable after {MAX_GRADER_ATTEMPTS} attempts: {completion[-500:]!r}"
    )


def parse_yes_no(completion: str) -> bool:
    return parse_yes_no_answer(completion)


def tag_value(completion: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", completion, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else None


def tag_yes_no(completion: str, tag: str) -> bool:
    v = tag_value(completion, tag)
    if v is None:
        raise GraderParseError(f"missing <{tag}>")
    v = v.strip().strip(".*[]").lower()
    if v not in ("yes", "no"):
        raise GraderParseError(f"<{tag}> must be yes/no, got {v!r}")
    return v == "yes"


def reasoning_of(completion: str) -> str:
    return tag_value(completion, "reasoning") or completion
