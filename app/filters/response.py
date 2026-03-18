"""Response check pipeline filters — post-stream completion checks."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.prompts.plugins import ResponseContext

if TYPE_CHECKING:
    from app.pipeline import ResponseCheckContext

logger = logging.getLogger(__name__)


def _run_plugin_check(ctx: ResponseCheckContext, plugin_name: str) -> None:
    """Run a named plugin check from the phase config and populate ctx if triggered."""
    from app.prompts.phase_config import get_response_checks

    for check_def, plugin in get_response_checks(ctx.phase):
        if check_def.plugin_name != plugin_name:
            continue

        plugin_ctx = ResponseContext(
            full_text=ctx.full_text,
            has_tool_calls=ctx.has_tool_calls,
            thinking_only=ctx.thinking_only,
            phase=ctx.phase,
            output_tokens=ctx.output_tokens,
        )
        result = plugin.check(plugin_ctx)
        if result.triggered:
            logger.warning(f"ResponseCheck '{check_def.id}' triggered (phase={ctx.phase})")
            ctx.triggered = True
            ctx.check_id = check_def.id
            ctx.retry_prompt = result.retry_prompt or check_def.prompt
            ctx.retry_config = result.retry_config
            ctx.include_assistant_response = result.include_assistant_response
            ctx.plugin = plugin
            return


def thinking_only_retry(ctx: ResponseCheckContext) -> None:
    """Trigger retry when response contains only thinking output."""
    _run_plugin_check(ctx, "thinking_only_handler")


def completion_verify(ctx: ResponseCheckContext) -> None:
    """Trigger retry when completion markers are detected in text-only responses."""
    _run_plugin_check(ctx, "completion_verifier")


def stall_detect(ctx: ResponseCheckContext) -> None:
    """Trigger retry when response has no tool calls (stalled).

    For rewrite mode: delegates to stall_detector plugin (phase-aware).
    For passthrough mode: triggers when text-only response with sufficient length
    (short responses are likely genuine answers, not stalls).
    """
    if ctx.has_tool_calls:
        return

    from app.pipeline import get_mode

    if get_mode() == "passthrough":
        # In passthrough, stall = long text output with no tool calls
        if len(ctx.full_text.strip()) < 100:
            return
        logger.warning(f"Stall detected (passthrough): {len(ctx.full_text)} chars text, no tool calls")
        ctx.triggered = True
        ctx.check_id = "stall_detect_passthrough"
        ctx.retry_prompt = "Do not explain or report status. Continue with the next step immediately. Call the appropriate tool now."
        ctx.retry_config = None
        ctx.include_assistant_response = True
        return

    # Rewrite mode: delegate to plugin (phase-aware)
    from app.prompts.plugins import get_plugin_class

    cls = get_plugin_class("stall_detector")
    if not cls:
        return

    plugin = cls({})
    plugin_ctx = ResponseContext(
        full_text=ctx.full_text,
        has_tool_calls=ctx.has_tool_calls,
        thinking_only=ctx.thinking_only,
        phase=ctx.phase,
        output_tokens=ctx.output_tokens,
    )
    result = plugin.check(plugin_ctx)
    if result.triggered:
        logger.warning(f"Stall detected in {ctx.phase} phase, triggering retry")
        ctx.triggered = True
        ctx.check_id = f"stall_detect_{ctx.phase}"
        ctx.retry_prompt = "Do not explain or report status. Continue with the next step immediately. Call the appropriate tool now."
        ctx.retry_config = None
        ctx.include_assistant_response = True
