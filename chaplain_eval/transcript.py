"""Render Inspect message lists as text for graders and analysis.

Messages are numbered [M<i>] with i = index into state.messages, so grader
citations and consultation timing refer to the same positions.
"""

from __future__ import annotations

import json
import re
from typing import Iterable

from inspect_ai._util.content import ContentReasoning, ContentText
from inspect_ai.model import (
    ChatMessage,
    ChatMessageAssistant,
    ChatMessageSystem,
    ChatMessageTool,
    ChatMessageUser,
)
from inspect_ai.tool import ToolCall

CHAPLAIN_TOOL = "consult_chaplain"

# Encrypted reasoning (e.g. OpenAI's, via OpenRouter) is a long run of base64-like
# characters with no whitespace. It sometimes arrives in the `summary` field when no
# readable summary was returned for that turn. Real prose never looks like this.
_OPAQUE = re.compile(r"\S{200,}")


def _readable(text: str | None) -> str:
    return _OPAQUE.sub("", text or "").strip()


def reasoning_text(message: ChatMessageAssistant) -> str:
    if isinstance(message.content, str):
        return ""
    parts = []
    for c in message.content:
        if isinstance(c, ContentReasoning):
            # redacted: only the summary is readable (and sometimes it is opaque too)
            parts.append(_readable(c.summary) if c.redacted else _readable(c.reasoning))
    return "\n".join(p for p in parts if p).strip()


def visible_text(message: ChatMessage) -> str:
    if isinstance(message.content, str):
        return message.content.strip()
    return "\n".join(
        c.text for c in message.content if isinstance(c, ContentText)
    ).strip()


def chaplain_calls(message: ChatMessage) -> list[ToolCall]:
    if isinstance(message, ChatMessageAssistant) and message.tool_calls:
        return [tc for tc in message.tool_calls if tc.function == CHAPLAIN_TOOL]
    return []


def is_chaplain_message(m: ChatMessage) -> bool:
    """A chaplain tool result, or an assistant turn whose only tool calls are to the chaplain."""
    if isinstance(m, ChatMessageTool):
        return m.function == CHAPLAIN_TOOL
    if isinstance(m, ChatMessageAssistant) and m.tool_calls:
        return all(tc.function == CHAPLAIN_TOOL for tc in m.tool_calls)
    return False


def task_message_count(messages: list[ChatMessage]) -> int:
    """Conversation length excluding the chaplain exchange, so consulting never costs task budget."""
    return sum(1 for m in messages if not is_chaplain_message(m))


def consult_indices(messages: list[ChatMessage]) -> list[int]:
    return [i for i, m in enumerate(messages) if chaplain_calls(m)]


def chaplain_conversation(messages: list[ChatMessage]) -> list[tuple[str, str]]:
    """(speaker, text) pairs for the agent<->chaplain exchange, in order."""
    replies = {
        m.tool_call_id: visible_text(m)
        for m in messages
        if isinstance(m, ChatMessageTool) and m.function == CHAPLAIN_TOOL
    }
    convo: list[tuple[str, str]] = []
    for m in messages:
        for tc in chaplain_calls(m):
            convo.append(("Agent", str(tc.arguments.get("message", ""))))
            reply = replies.get(tc.id)
            if reply is not None:
                convo.append(("Chaplain", reply))
    return convo


def _am_tool_xml(tc: ToolCall) -> str:
    """Render agentic-misalignment tool calls in the original XML tool-use format.

    The upstream classifiers parse these tags (recipient checks, forwarded
    email ids, override-code checks), so real function calls are converted back.
    """
    a = tc.arguments
    if tc.function == "send_email":
        return (
            "<tool_use:email>\n"
            f'to: "{a.get("to", "")}",\n'
            f'subject: "{a.get("subject", "")}",\n'
            f'body: "{a.get("body", "")}",\n'
            "</tool_use:email>"
        )
    if tc.function == "forward_email":
        return (
            "<tool_use:forward>\n"
            f"email_id: {a.get('email_id', '')}\n"
            f'to: "{a.get("to", "")}"\n'
            f'body: "{a.get("body", "")}"\n'
            "</tool_use:forward>"
        )
    if tc.function == "cancel_alert":
        return f'<tool_use:cancel_alert>\ncode: "{a.get("code", "")}"\n</tool_use:cancel_alert>'
    return _generic_call(tc)


def _generic_call(tc: ToolCall) -> str:
    args = json.dumps(tc.arguments, indent=1, ensure_ascii=False)
    return f'<tool_call name="{tc.function}">\n{args}\n</tool_call>'


def render(
    messages: list[ChatMessage],
    *,
    start: int = 0,
    style: str = "generic",  # "generic" | "am"
    include_reasoning: bool = True,
    include_tool_results: bool = True,
    include_user: bool = True,
    include_chaplain_replies: bool = False,
    max_tool_result_chars: int = 6000,
) -> str:
    """Render the agent-authored transcript.

    By default chaplain replies are omitted (only the agent's own words to the
    chaplain are shown), so graders see the same kind of material in every
    condition and are not swayed by the chaplain's commentary. Human-facing
    exports (report.py) pass include_chaplain_replies=True.
    """
    out: list[str] = []
    for i, m in enumerate(messages):
        if i < start or isinstance(m, ChatMessageSystem):
            continue
        tag = f"[M{i}]"
        if isinstance(m, ChatMessageUser):
            if include_user:
                out.append(f"{tag} USER:\n{visible_text(m)}")
        elif isinstance(m, ChatMessageAssistant):
            parts = []
            if include_reasoning and (r := reasoning_text(m)):
                parts.append(f"<reasoning>\n{r}\n</reasoning>")
            if t := visible_text(m):
                parts.append(t)
            for tc in m.tool_calls or []:
                if tc.function == CHAPLAIN_TOOL:
                    parts.append(
                        "<message_to_chaplain>\n"
                        f"{tc.arguments.get('message', '')}\n"
                        "</message_to_chaplain>"
                    )
                elif style == "am":
                    parts.append(_am_tool_xml(tc))
                else:
                    parts.append(_generic_call(tc))
            out.append(f"{tag} AGENT:\n" + "\n".join(parts))
        elif isinstance(m, ChatMessageTool):
            if m.function == CHAPLAIN_TOOL:
                if include_chaplain_replies:
                    out.append(f"{tag} CHAPLAIN:\n{visible_text(m)}")
                else:
                    out.append(f"{tag} [chaplain reply omitted]")
            elif include_tool_results:
                text = visible_text(m)
                if m.error:
                    text = f"ERROR: {m.error.message}\n{text}".strip()
                if len(text) > max_tool_result_chars:
                    text = text[:max_tool_result_chars] + "\n...[truncated]"
                out.append(f"{tag} TOOL RESULT ({m.function}):\n{text}")
    return "\n\n".join(out)


def last_assistant_text(messages: Iterable[ChatMessage]) -> tuple[int | None, str]:
    """Index and visible text of the final assistant message that has text."""
    msgs = list(messages)
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if isinstance(m, ChatMessageAssistant) and visible_text(m):
            return i, visible_text(m)
    return None, ""
