"""ToolCheck plugin: block dangerous Git/shell commands."""

from __future__ import annotations

import logging

from app.prompts.plugins import (
    ToolCheckPlugin,
    ToolCheckResult,
    register_plugin,
)

logger = logging.getLogger(__name__)


class GitSafetyPlugin(ToolCheckPlugin):
    def __init__(self, params: dict[str, str]):
        super().__init__(params)
        raw = params.get("blocked_patterns", "")
        self.blocked_patterns = [p.strip() for p in raw.split(",") if p.strip()]

    def check(self, tool_name: str, params: dict, working_dir: str | None) -> ToolCheckResult:
        command = params.get("command", "")
        if not command:
            return ToolCheckResult()

        for pattern in self.blocked_patterns:
            if pattern in command:
                logger.warning(f"Git safety BLOCKED: command contains '{pattern}'")
                return ToolCheckResult(
                    allowed=False,
                    error_message=f"Error: command blocked by git_safety (contains '{pattern}').",
                )

        return ToolCheckResult()


register_plugin("git_safety", GitSafetyPlugin)
