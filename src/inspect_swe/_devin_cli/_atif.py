"""ATIF v1.4 parser for Devin CLI sessions.

Converts the JSON produced by ``devin --export`` into Inspect AI
``ChatMessage`` objects and aggregated token/cost metrics.

ATIF v1.4 schema reference:
  https://github.com/harbor-framework/harbor/blob/main/rfcs/0001-trajectory-format.md
"""

import json
from logging import getLogger
from typing import Any

from inspect_ai.model._chat_message import (
    ChatMessageAssistant,
    ChatMessageTool,
)
from inspect_ai.model._model_output import ModelUsage
from inspect_ai.tool import ToolCall

logger = getLogger(__name__)


def parse_atif(
    raw: bytes | str,
) -> tuple[list[Any], dict[str, int | float]]:
    """Parse an ATIF v1.4 document into chat messages and aggregate metrics.

    Converts agent steps and their embedded observations into
    ``ChatMessageAssistant`` / ``ChatMessageTool`` objects suitable for
    appending to ``AgentState.messages``.  User and system steps are
    skipped: the initial user message is already in the state, and system
    steps (context-compaction markers, etc.) carry no conversation content.

    Args:
        raw: ATIF JSON bytes or string produced by ``devin --export``.

    Returns:
        ``(messages, metrics)`` where *messages* is the ordered list of
        ``ChatMessageAssistant`` and ``ChatMessageTool`` objects from the
        session, and *metrics* is a dict with aggregated keys
        ``total_prompt_tokens``, ``total_completion_tokens``,
        ``total_cached_tokens``, and ``total_cost_usd``.

    Raises:
        json.JSONDecodeError: If *raw* is not valid JSON.
    """
    text = raw.decode() if isinstance(raw, bytes) else raw
    data: dict[str, Any] = json.loads(text)

    steps: list[dict[str, Any]] = data.get("steps") or []
    messages: list[Any] = []
    total_prompt = 0
    total_completion = 0
    total_cached = 0
    total_cost = 0.0

    for step in steps:
        if step.get("source") != "agent":
            # Skip user and system steps — the initial user message is already
            # in state.messages, and system steps have no conversation content.
            continue

        raw_tool_calls: list[dict[str, Any]] = step.get("tool_calls") or []

        # Map tool_call_id → function_name for observation look-ups below.
        tc_id_to_name: dict[str, str] = {
            tc["tool_call_id"]: tc["function_name"]
            for tc in raw_tool_calls
            if "tool_call_id" in tc and "function_name" in tc
        }

        # Build ChatMessageAssistant from text + reasoning + tool calls.
        text_content = _extract_text(step.get("message", ""))
        reasoning = step.get("reasoning_content") or ""
        if reasoning:
            text_content = (
                f"{reasoning}\n\n{text_content}" if text_content else reasoning
            )

        tool_calls = _build_tool_calls(raw_tool_calls)
        messages.append(
            ChatMessageAssistant(
                content=text_content or "",
                tool_calls=tool_calls if tool_calls else None,
            )
        )

        # Build ChatMessageTool entries from the observation results.
        observation: dict[str, Any] = step.get("observation") or {}
        for result in observation.get("results") or []:
            tool_msg = _build_tool_message(result, tc_id_to_name)
            if tool_msg is not None:
                messages.append(tool_msg)

        # Accumulate per-step metrics.
        metrics: dict[str, Any] = step.get("metrics") or {}
        total_prompt += int(metrics.get("prompt_tokens", 0))
        total_completion += int(metrics.get("completion_tokens", 0))
        total_cached += int(metrics.get("cached_tokens", 0))
        total_cost += float(metrics.get("cost_usd", 0.0))

    aggregated: dict[str, int | float] = {
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "total_cached_tokens": total_cached,
        "total_cost_usd": total_cost,
    }
    return messages, aggregated


def step_model_usage(step: dict[str, Any]) -> ModelUsage | None:
    """Build a ``ModelUsage`` from a single ATIF v1.4 agent step's metrics.

    Returns ``None`` when metrics are absent or both token counts are zero.
    """
    metrics: dict[str, Any] = step.get("metrics") or {}
    prompt = int(metrics.get("prompt_tokens", 0))
    completion = int(metrics.get("completion_tokens", 0))
    if prompt == 0 and completion == 0:
        return None
    cached = int(metrics.get("cached_tokens", 0))
    return ModelUsage(
        input_tokens=prompt,
        output_tokens=completion,
        total_tokens=prompt + completion,
        input_tokens_cache_read=cached if cached else None,
    )


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _extract_text(message: Any) -> str:
    """Return plain text from a step ``message`` (string or ContentPart list)."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        parts: list[str] = []
        for part in message:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text", "")))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return str(message) if message is not None else ""


def _build_tool_calls(raw: list[dict[str, Any]]) -> list[ToolCall]:
    """Convert ATIF ``tool_calls`` entries to ``ToolCall`` objects."""
    calls: list[ToolCall] = []
    for tc in raw:
        tc_id = str(tc.get("tool_call_id", ""))
        fn = str(tc.get("function_name", ""))
        args = tc.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        calls.append(ToolCall(id=tc_id, function=fn, arguments=args, type="function"))
    return calls


def _build_tool_message(
    result: dict[str, Any],
    tc_id_to_name: dict[str, str],
) -> ChatMessageTool | None:
    """Convert an ATIF observation result to a ``ChatMessageTool``.

    Returns ``None`` when ``source_call_id`` is missing.
    """
    call_id = str(result.get("source_call_id", ""))
    if not call_id:
        logger.warning("ATIF observation result missing source_call_id; skipping")
        return None

    raw_content = result.get("content", "")
    if isinstance(raw_content, list):
        # ContentPart list (ATIF v1.6+) — extract text parts only.
        content_str = "\n".join(
            part.get("text", "")
            for part in raw_content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    else:
        content_str = str(raw_content)

    return ChatMessageTool(
        content=content_str,
        tool_call_id=call_id,
        function=tc_id_to_name.get(call_id),
    )
