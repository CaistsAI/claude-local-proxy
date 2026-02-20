"""ToolCheck plugin: block Write/Edit to absolute paths outside working directory."""

from __future__ import annotations

import logging

from app.prompts.plugins import (
    ToolCheckPlugin,
    ToolCheckResult,
    register_plugin,
)

logger = logging.getLogger(__name__)


class PathGuardPlugin(ToolCheckPlugin):
    def check(self, tool_name: str, params: dict, working_dir: str | None) -> ToolCheckResult:
        if not working_dir:
            return ToolCheckResult()

        fp = params.get("file_path", "")
        if not fp:
            return ToolCheckResult()

        # Relative paths are always allowed (resolve within working_dir)
        if not fp.startswith("/"):
            return ToolCheckResult()

        # Absolute path within working_dir is OK
        if fp.lower().startswith(working_dir.lower()):
            return ToolCheckResult()

        logger.warning(f"Path guard BLOCKED: {tool_name} {fp} is outside {working_dir}")
        return ToolCheckResult(
            allowed=False,
            error_message=f"Error: file_path '{fp}' is outside working directory '{working_dir}'.",
        )


register_plugin("path_guard", PathGuardPlugin)
