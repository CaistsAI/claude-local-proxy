"""ResponseCheck plugin: retry when response is empty or contains only thinking output."""

from __future__ import annotations

import logging
import re

from app.prompts.plugins import (
    ResponseCheckPlugin,
    ResponseCheckResult,
    ResponseContext,
    register_plugin,
)

logger = logging.getLogger(__name__)


class ThinkingOnlyHandlerPlugin(ResponseCheckPlugin):
    def check(self, ctx: ResponseContext) -> ResponseCheckResult:
        # Empty output (0-1 tokens, no tool calls): retry same request
        if ctx.output_tokens <= 1 and not ctx.has_tool_calls:
            logger.warning(f"Empty output ({ctx.output_tokens} tokens), triggering retry.")
            return ResponseCheckResult(
                triggered=True,
                include_assistant_response=False,
            )

        # Thinking-only (thinking content but no text/tools): retry with thinking disabled
        if ctx.thinking_only:
            logger.warning("Response had only thinking output, triggering retry with thinking disabled.")
            return ResponseCheckResult(
                triggered=True,
                retry_config={"chat_template_kwargs": {"enable_thinking": False}},
                include_assistant_response=False,
            )

        return ResponseCheckResult()

    def post_process_text(self, text: str, has_tool_calls: bool) -> str:
        """Strip JSON debris from beginning of text when tool calls are present."""
        if not has_tool_calls or not text:
            return text

        brace_idx = text.find("{")
        if brace_idx >= 0:
            cleaned = text[:brace_idx]
            cleaned = re.sub(r'```(?:json)?\s*$', '', cleaned)
            return cleaned.strip()
        return text


register_plugin("thinking_only_handler", ThinkingOnlyHandlerPlugin)
