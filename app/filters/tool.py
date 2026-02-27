"""Tool call pipeline filters — vLLM tool_call → Claude tool_use."""

from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.pipeline import ToolCallContext

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Rewrite-mode only
# ---------------------------------------------------------------------------

def fix_tool_params(ctx: ToolCallContext) -> None:
    """Fill in missing required parameters and correct misnamed tools."""
    tool_name = ctx.tool_name
    params = ctx.params

    # Fix misnamed tools: model calls "Task" with TaskOutput params
    if tool_name == "Task" and "task_id" in params and "prompt" not in params:
        tool_name = "TaskOutput"

    if tool_name == "Task":
        if "description" not in params and "prompt" in params:
            words = params["prompt"].split()[:5]
            params["description"] = " ".join(words)
        if "subagent_type" not in params:
            params["subagent_type"] = "general-purpose"

    elif tool_name == "Bash":
        if "command" not in params and "cmd" in params:
            params["command"] = params.pop("cmd")

    elif tool_name == "Read":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")
        fp = params.get("file_path", "")
        if fp.startswith("/tmp/claude-") and not os.path.exists(fp):
            fixed = re.sub(
                r'^(/tmp/claude-\d+/)(.+)',
                lambda m: m.group(1) + m.group(2).rsplit('/', 1)[0].replace('_', '-') + '/' + m.group(2).rsplit('/', 1)[-1] if '/' in m.group(2) else m.group(1) + m.group(2).replace('_', '-'),
                fp,
            )
            if fixed != fp and os.path.exists(fixed):
                logger.info(f"Fixed tmp path: {fp} -> {fixed}")
                params["file_path"] = fixed

    elif tool_name == "Write":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")

    elif tool_name == "Edit":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")

    elif tool_name == "Glob":
        if "pattern" not in params and "glob" in params:
            params["pattern"] = params.pop("glob")

    elif tool_name == "Grep":
        if "pattern" not in params and "query" in params:
            params["pattern"] = params.pop("query")

    elif tool_name == "TodoWrite":
        if "todos" not in params:
            params["todos"] = []

    elif tool_name == "TaskOutput":
        if "task_id" not in params and "id" in params:
            params["task_id"] = params.pop("id")
        if "block" in params and isinstance(params["block"], str):
            params["block"] = params["block"].lower() in ("true", "1", "yes")
        if "timeout" in params and isinstance(params["timeout"], str):
            try:
                params["timeout"] = int(params["timeout"])
            except ValueError:
                params["timeout"] = 30000

    ctx.tool_name = tool_name
    ctx.params = params


# ---------------------------------------------------------------------------
# Common filters (both modes)
# ---------------------------------------------------------------------------

def pkill_protection(ctx: ToolCallContext) -> None:
    """Protect proxy from pkill/killall targeting uvicorn."""
    if ctx.tool_name != "Bash" or "command" not in ctx.params:
        return

    cmd = ctx.params["command"]
    m = re.search(r'pkill\s+-f\s+["\']([^"\']+)["\']', cmd)
    if m and "uvicorn" in m.group(1):
        proxy_pid = os.getpid()
        pattern = m.group(1)
        safe_kill = (
            f'pgrep -f "{pattern}" | '
            f'grep -v "^{proxy_pid}$" | '
            f'xargs -r kill 2>/dev/null || true'
        )
        ctx.params["command"] = re.sub(
            r'pkill\s+-f\s+["\'][^"\']+["\'](\s*\|\|\s*true)?',
            safe_kill,
            cmd,
        )
        logger.info(f"Rewrote pkill to protect proxy (PID {proxy_pid}): {ctx.params['command'][:200]}")


def block_cd_command(ctx: ToolCallContext) -> None:
    """Block cd commands in Bash to prevent working directory mismatch."""
    if ctx.tool_name != "Bash" or "command" not in ctx.params:
        return
    cmd = ctx.params["command"]
    if re.match(r'^\s*cd\s+', cmd) or re.search(r'[;&|]\s*cd\s+', cmd):
        ctx.blocked = True
        ctx.error_message = (
            f"Error: 'cd' is not allowed. Working directory: {ctx.working_dir}\n"
            f"Use relative paths from the working directory, or absolute paths.\n"
            f"Example: 'backend/venv/bin/python backend/app/main.py'"
        )


def path_guard_check(ctx: ToolCallContext) -> None:
    """Block Write/Edit to paths outside working directory."""
    from app.prompts.phase_config import get_tool_checks_for

    for check_def, plugin in get_tool_checks_for(ctx.tool_name, ctx.phase):
        if check_def.plugin_name != "path_guard":
            continue
        result = plugin.check(ctx.tool_name, ctx.params, ctx.working_dir)
        if not result.allowed:
            logger.warning(f"ToolCheck '{check_def.id}' blocked: {ctx.tool_name}")
            ctx.blocked = True
            ctx.error_message = result.error_message
            return


def git_safety_check(ctx: ToolCallContext) -> None:
    """Block dangerous git/shell commands."""
    from app.prompts.phase_config import get_tool_checks_for

    for check_def, plugin in get_tool_checks_for(ctx.tool_name, ctx.phase):
        if check_def.plugin_name != "git_safety":
            continue
        result = plugin.check(ctx.tool_name, ctx.params, ctx.working_dir)
        if not result.allowed:
            logger.warning(f"ToolCheck '{check_def.id}' blocked: {ctx.tool_name}")
            ctx.blocked = True
            ctx.error_message = result.error_message
            return
