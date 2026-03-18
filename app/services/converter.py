"""Converter between Claude and OpenAI API formats.

Request conversion is handled by the pipeline (app.pipeline).
This module retains SSE event builders and response conversion utilities.
"""
import json
import logging
import uuid
from typing import Any

from app.models.claude import (
    ClaudeMessagesRequest,
    ClaudeMessagesResponse,
    ContentBlock,
    TextContent,
    ThinkingContent,
    ToolUseContent,
    Usage,
)
from app.models.openai import (
    OpenAIChatRequest,
    OpenAIChatResponse,
)

logger = logging.getLogger(__name__)


def get_working_dir() -> str | None:
    """Return the cached working directory (delegates to filters.request)."""
    from app.filters.request import get_working_dir as _get_wd
    return _get_wd()


def parse_thinking_from_text(text: str) -> tuple[str | None, str]:
    """Parse thinking content from model response.

    Format: "thinking content</think>actual response"
    """
    import re

    think_pattern = r'^(.*?)</think>\s*(.*)$'
    match = re.match(think_pattern, text, re.DOTALL)

    if match:
        thinking = match.group(1).strip()
        response = match.group(2).strip()
        return thinking, response

    return None, text


def generate_message_id() -> str:
    """Generate a unique message ID."""
    return f"msg_{uuid.uuid4().hex[:24]}"


def convert_claude_to_openai(request: ClaudeMessagesRequest):
    """Convert Claude messages request to OpenAI chat request via pipeline.

    Returns a PipelineResult (from app.pipeline).
    """
    from app.pipeline import run_request_pipeline
    return run_request_pipeline(request)


def convert_openai_to_claude(
    openai_response: OpenAIChatResponse,
    original_model: str,
) -> ClaudeMessagesResponse:
    """Convert OpenAI chat response to Claude messages response."""
    content_blocks: list[ContentBlock] = []

    if openai_response.choices:
        choice = openai_response.choices[0]
        if choice.message:
            content_text = choice.message.content or ""

            if choice.message.tool_calls:
                if content_text:
                    thinking_text, remaining_text = parse_thinking_from_text(content_text)
                    if thinking_text:
                        content_blocks.append(ThinkingContent(type="thinking", thinking=thinking_text))
                    if remaining_text:
                        content_blocks.append(TextContent(type="text", text=remaining_text))

                for tc in choice.message.tool_calls:
                    tool_id = tc.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                    function = tc.get("function", {})
                    tool_name = function.get("name", "")
                    try:
                        tool_input = json.loads(function.get("arguments", "{}"))
                    except json.JSONDecodeError:
                        tool_input = {}

                    content_blocks.append(
                        ToolUseContent(
                            type="tool_use",
                            id=tool_id,
                            name=tool_name,
                            input=tool_input,
                        )
                    )
            elif content_text:
                thinking_text, remaining_text = parse_thinking_from_text(content_text)
                if thinking_text:
                    content_blocks.append(ThinkingContent(type="thinking", thinking=thinking_text))
                if remaining_text:
                    content_blocks.append(TextContent(type="text", text=remaining_text))

    if not content_blocks:
        content_blocks.append(TextContent(type="text", text=""))

    stop_reason = "end_turn"
    if openai_response.choices:
        finish_reason = openai_response.choices[0].finish_reason
        if finish_reason == "length":
            stop_reason = "max_tokens"
        elif finish_reason == "stop":
            stop_reason = "end_turn"
        elif finish_reason == "tool_calls":
            stop_reason = "tool_use"

    has_tool_use = any(
        isinstance(b, ToolUseContent) or (isinstance(b, dict) and b.get("type") == "tool_use")
        for b in content_blocks
    )
    if has_tool_use:
        stop_reason = "tool_use"

    usage = Usage(
        input_tokens=openai_response.usage.prompt_tokens if openai_response.usage else 0,
        output_tokens=openai_response.usage.completion_tokens if openai_response.usage else 0,
    )

    return ClaudeMessagesResponse(
        id=generate_message_id(),
        type="message",
        role="assistant",
        content=content_blocks,
        model=original_model,
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=usage,
    )


# ---------------------------------------------------------------------------
# SSE event builders
# ---------------------------------------------------------------------------

def serialize_request_for_tokenize(request: ClaudeMessagesRequest) -> str:
    """Serialize a Claude request to text for tokenization via vLLM."""
    parts = []

    # System prompt
    system = request.system
    if isinstance(system, str):
        parts.append(system)
    elif isinstance(system, list):
        for block in system:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)

    # Messages
    for msg in request.messages:
        m = msg if isinstance(msg, dict) else (msg.model_dump() if hasattr(msg, "model_dump") else {})
        content = m.get("content", "")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                b = block if isinstance(block, dict) else (block.model_dump() if hasattr(block, "model_dump") else {})
                for key in ("text", "content"):
                    val = b.get(key, "")
                    if val:
                        parts.append(str(val))
                if b.get("input"):
                    parts.append(json.dumps(b["input"]))

    # Tools
    if request.tools:
        parts.append(json.dumps(
            [t if isinstance(t, dict) else t.model_dump() for t in request.tools],
            ensure_ascii=False,
        ))

    return "\n".join(parts)


def serialize_messages_for_tokenize(request: ClaudeMessagesRequest) -> str:
    """Serialize only the messages (no system prompt, no tools) for tokenization."""
    parts = []
    for msg in request.messages:
        m = msg if isinstance(msg, dict) else (msg.model_dump() if hasattr(msg, "model_dump") else {})
        content = m.get("content", "")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                b = block if isinstance(block, dict) else (block.model_dump() if hasattr(block, "model_dump") else {})
                for key in ("text", "content"):
                    val = b.get(key, "")
                    if val:
                        parts.append(str(val))
                if b.get("input"):
                    parts.append(json.dumps(b["input"]))
    return "\n".join(parts)


def build_message_start_event(message_id: str, model: str, input_tokens: int = 0) -> dict[str, Any]:
    """Build message_start SSE event data."""
    return {
        "type": "message_start",
        "message": {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": model,
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": 0},
        },
    }


def build_content_block_start_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_start SSE event data."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {"type": "text", "text": ""},
    }


def build_content_block_delta_event(text: str, index: int = 0) -> dict[str, Any]:
    """Build content_block_delta SSE event data."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {"type": "text_delta", "text": text},
    }


def build_content_block_stop_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_stop SSE event data."""
    return {
        "type": "content_block_stop",
        "index": index,
    }


def build_thinking_block_start_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_start SSE event for thinking."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {"type": "thinking", "thinking": ""},
    }


def build_thinking_delta_event(thinking: str, index: int = 0) -> dict[str, Any]:
    """Build content_block_delta SSE event for thinking."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {"type": "thinking_delta", "thinking": thinking},
    }


def build_message_delta_event(
    stop_reason: str = "end_turn",
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> dict[str, Any]:
    """Build message_delta SSE event data."""
    return {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def build_message_stop_event() -> dict[str, Any]:
    """Build message_stop SSE event data."""
    return {"type": "message_stop"}


def build_tool_use_block_start_event(index: int, tool_id: str, tool_name: str) -> dict[str, Any]:
    """Build content_block_start SSE event for tool_use."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {
            "type": "tool_use",
            "id": tool_id,
            "name": tool_name,
            "input": {},
        },
    }


def build_tool_use_delta_event(index: int, partial_json: str) -> dict[str, Any]:
    """Build content_block_delta SSE event for tool_use input."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {
            "type": "input_json_delta",
            "partial_json": partial_json,
        },
    }
