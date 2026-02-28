"""ResponseCheck plugin: detect stalled responses in action-required phases."""

from __future__ import annotations

import logging

from app.prompts.plugins import (
    ResponseCheckPlugin,
    ResponseCheckResult,
    ResponseContext,
    register_plugin,
)

logger = logging.getLogger(__name__)

# Phases where text-only responses (no tool calls) indicate a stall
ACTION_PHASES = {"implementation", "verification"}


class StallDetectorPlugin(ResponseCheckPlugin):
    def check(self, ctx: ResponseContext) -> ResponseCheckResult:
        if ctx.phase not in ACTION_PHASES:
            return ResponseCheckResult()

        if ctx.has_tool_calls:
            return ResponseCheckResult()

        # Text-only response in an action phase → stalled
        logger.warning(f"Stall detected in {ctx.phase} phase: text-only response, no tool calls")
        return ResponseCheckResult(
            triggered=True,
            include_assistant_response=True,
        )


register_plugin("stall_detector", StallDetectorPlugin)
