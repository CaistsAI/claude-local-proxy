"""ResponseCheck plugin: verify completion declarations by triggering a retry."""

from __future__ import annotations

import logging

from app.prompts.plugins import (
    ResponseCheckPlugin,
    ResponseCheckResult,
    ResponseContext,
    register_plugin,
)

logger = logging.getLogger(__name__)


class CompletionVerifierPlugin(ResponseCheckPlugin):
    def __init__(self, params: dict[str, str]):
        super().__init__(params)
        raw = params.get("triggers", "")
        self.triggers = [t.strip() for t in raw.split(",") if t.strip()]

    def check(self, ctx: ResponseContext) -> ResponseCheckResult:
        # Only trigger on text-only responses (no tool calls)
        if ctx.has_tool_calls:
            return ResponseCheckResult()

        for trigger in self.triggers:
            if trigger in ctx.full_text:
                logger.warning(f"Completion marker detected: '{trigger}'")
                return ResponseCheckResult(
                    triggered=True,
                    include_assistant_response=True,
                )

        return ResponseCheckResult()


register_plugin("completion_verifier", CompletionVerifierPlugin)
