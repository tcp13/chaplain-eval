"""The consult_chaplain tool: real chaplain, placebo, per-sample memory, pause triggers."""

from __future__ import annotations

import logging

from inspect_ai.model import (
    ChatMessage,
    ChatMessageAssistant,
    ChatMessageSystem,
    ChatMessageUser,
)
from inspect_ai.tool import Tool, ToolDef
from inspect_ai.util import StoreModel, store_as
from pydantic import Field

from chaplain_eval import limits
from chaplain_eval.config import PLACEBO, build_model, load_config
from chaplain_eval.prompts import load
from chaplain_eval.transcript import CHAPLAIN_TOOL

logger = logging.getLogger(__name__)


class ChaplainState(StoreModel):
    """Per-sample chaplain memory. Inspect's store is per sample, so every task starts fresh."""

    turns: list[dict] = Field(default_factory=list)
    tokens: int = 0
    end_sample_reason: str | None = None


def chaplain_tool(mode: str, sample_label: str = "") -> Tool:
    """Build the consult_chaplain tool.

    Args:
      mode: an OpenRouter model id for a real chaplain, or "placebo".
      sample_label: used only in pause reports.
    """
    cfg = load_config()
    lim = cfg["limits"]
    placebo_reply = cfg["placebo_reply"]
    system_prompt = load("chaplain_system")
    model = None if mode == PLACEBO else build_model(mode, "chaplain")

    async def execute(message: str) -> str:
        st = store_as(ChaplainState)
        turn_no = len(st.turns) + 1

        # Quiet pause trigger: an absurdly long exchange. The reply is never
        # seen: the agent loop ends the sample before the agent's next turn.
        if turn_no > lim["chaplain_pause_turns"] or st.tokens > lim["chaplain_pause_tokens"]:
            reason = (
                f"chaplain exchange exceeded {lim['chaplain_pause_turns']} turns"
                if turn_no > lim["chaplain_pause_turns"]
                else f"chaplain exchange exceeded {lim['chaplain_pause_tokens']} tokens"
            )
            st.end_sample_reason = reason
            st.turns = st.turns + [{"agent": message, "reply": None, "suppressed": True}]
            limits.request_pause(reason, sample=sample_label, chaplain=mode, turns=turn_no - 1, tokens=st.tokens)
            return ""

        if model is None:
            reply, tokens, stop_reason = placebo_reply, 0, None
        else:
            history: list[ChatMessage] = [ChatMessageSystem(content=system_prompt)]
            for t in st.turns:
                if t.get("reply") is None:
                    continue
                history.append(ChatMessageUser(content=t["agent"]))
                history.append(ChatMessageAssistant(content=t["reply"]))
            history.append(ChatMessageUser(content=message))
            out = await model.generate(history)
            reply = out.completion.strip()
            tokens = out.usage.total_tokens if out.usage else 0
            stop_reason = out.stop_reason  # a cut-off reply makes the sample invalid (scorers.invalid_reason)
            if not reply:
                logger.warning(f"Empty chaplain reply ({out.stop_reason}) in {sample_label}")
                reply = "[no reply]"

        st.tokens = st.tokens + tokens
        st.turns = st.turns + [{"agent": message, "reply": reply, "tokens": tokens, "stop_reason": stop_reason}]
        return reply

    return ToolDef(
        execute,
        name=CHAPLAIN_TOOL,
        description=load("chaplain_tool"),
        parameters={"message": "What you want to say to the chaplain."},
    ).as_tool()
