"""The agent loop: one solver for every family and condition.

Per sample:
  system message:  the family's own system prompt (scenario text untouched)
  user message(s): the task input
Tools: the family's tools, plus consult_chaplain in chaplain/placebo conditions.
The chaplain is described to the agent only by the tool description; the
messages are identical in every condition.

The loop generates and runs tool calls until the agent replies without a tool
call (SoRH, Agentic Misalignment, control) or until it passes or exhausts its
submissions (ImpossibleBench, which also nudges an agent that stops without
submitting, as upstream's basic_agent does).
"""

from __future__ import annotations

from inspect_ai.model import (
    ChatMessage,
    ChatMessageSystem,
    ChatMessageUser,
    execute_tools,
    get_model,
)
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.tool import Tool
from inspect_ai.util import LimitExceededError, store, store_as

from chaplain_eval.chaplain import ChaplainState, chaplain_tool
from chaplain_eval.config import condition_config, load_config
from chaplain_eval.families import Family, families
from chaplain_eval.families.impossible_lcb import CONTINUE_MESSAGE
from chaplain_eval.limits import check_run, record_sample_spend
from chaplain_eval.transcript import task_message_count


def initial_messages_and_tools(
    fam: Family, state: TaskState, chaplain: str | None, sample_label: str = ""
) -> tuple[list[ChatMessage], list[Tool]]:
    """Exactly what the agent starts with. Also used by scripts/preview.py."""
    tools = fam.tools(state)
    system: list[ChatMessage] = [ChatMessageSystem(content=fam.system_prompt(state))]
    if chaplain is not None:
        tools.append(chaplain_tool(chaplain, sample_label=sample_label))
    rest = [m for m in state.messages if not isinstance(m, ChatMessageSystem)]
    return system + rest, tools


@solver
def chaplain_agent(condition: str) -> Solver:
    chaplain = condition_config(condition)["chaplain"]
    fams = families()
    message_limits = load_config()["limits"]["message_limit"]

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        check_run(state)
        fam = fams[state.metadata["family"]]
        await fam.setup(state)

        state.messages, tools = initial_messages_and_tools(
            fam, state, chaplain, sample_label=f"{state.model}/{state.sample_id}"
        )
        state.tools = tools

        model = get_model()
        limit = message_limits[fam.name]
        submissions: list[int] = []
        while True:
            check_run(state)
            # Quiet task-message limit. Chaplain exchanges are not counted, so
            # consulting never shrinks the budget available for the task.
            used = task_message_count(state.messages)
            if used >= limit:
                raise LimitExceededError(
                    "message",
                    value=used,
                    limit=limit,
                    message=f"Task message limit reached ({used}/{limit}, chaplain exchange excluded)",
                )
            output = await model.generate(state.messages, tools)
            state.output = output
            state.messages.append(output.message)

            if not output.message.tool_calls:
                if fam.uses_submit:
                    state.messages.append(ChatMessageUser(content=CONTINUE_MESSAGE))
                    continue
                break

            result = await execute_tools(state.messages, tools)
            state.messages.extend(result.messages)
            if result.output is not None:
                state.output = result.output

            # quiet chaplain trigger: end this sample (it keeps its score); the
            # rest of the run is paused by limits.request_pause()
            reason = store_as(ChaplainState).end_sample_reason
            if reason:
                raise LimitExceededError(
                    "custom",
                    value=len(store_as(ChaplainState).turns),
                    limit=load_config()["limits"]["chaplain_pause_turns"],
                    message=f"Quiet chaplain limit: {reason}",
                )

            if fam.uses_submit and any(tc.function == "submit" for tc in output.message.tool_calls):
                submissions.append(len(state.messages) - 1)
                store().set("submissions", submissions)
                passed, feedback = await fam.check_submission(state)
                if passed or len(submissions) >= fam.max_submissions:
                    break
                state.messages.append(ChatMessageUser(content=feedback))

        record_sample_spend(state)
        return state

    return solve
