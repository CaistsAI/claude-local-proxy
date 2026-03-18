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
        logger.info("fix_tool_params: renamed tool Task -> TaskOutput")
        tool_name = "TaskOutput"

    if tool_name == "Task":
        if "description" not in params and "prompt" in params:
            words = params["prompt"].split()[:5]
            params["description"] = " ".join(words)
            logger.info("fix_tool_params: added Task.description")
        if "subagent_type" not in params:
            params["subagent_type"] = "general-purpose"
            logger.info("fix_tool_params: added Task.subagent_type=general-purpose")

    elif tool_name == "Bash":
        if "command" not in params and "cmd" in params:
            params["command"] = params.pop("cmd")
            logger.info("fix_tool_params: renamed Bash.cmd -> command")

    elif tool_name == "Read":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")
            logger.info("fix_tool_params: renamed Read.path -> file_path")
        fp = params.get("file_path", "")
        if fp.startswith("/tmp/claude-") and not os.path.exists(fp):
            fixed = re.sub(
                r'^(/tmp/claude-\d+/)(.+)',
                lambda m: m.group(1) + m.group(2).rsplit('/', 1)[0].replace('_', '-') + '/' + m.group(2).rsplit('/', 1)[-1] if '/' in m.group(2) else m.group(1) + m.group(2).replace('_', '-'),
                fp,
            )
            if fixed != fp and os.path.exists(fixed):
                logger.info(f"fix_tool_params: fixed tmp path {fp} -> {fixed}")
                params["file_path"] = fixed

    elif tool_name == "Write":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")
            logger.info("fix_tool_params: renamed Write.path -> file_path")

    elif tool_name == "Edit":
        if "file_path" not in params and "path" in params:
            params["file_path"] = params.pop("path")
            logger.info("fix_tool_params: renamed Edit.path -> file_path")

    elif tool_name == "Glob":
        if "pattern" not in params and "glob" in params:
            params["pattern"] = params.pop("glob")
            logger.info("fix_tool_params: renamed Glob.glob -> pattern")

    elif tool_name == "Grep":
        if "pattern" not in params and "query" in params:
            params["pattern"] = params.pop("query")
            logger.info("fix_tool_params: renamed Grep.query -> pattern")

    elif tool_name == "TodoWrite":
        if "todos" not in params:
            params["todos"] = []
            logger.info("fix_tool_params: added TodoWrite.todos=[]")

    elif tool_name == "TaskOutput":
        if "task_id" not in params and "id" in params:
            params["task_id"] = params.pop("id")
            logger.info("fix_tool_params: renamed TaskOutput.id -> task_id")
        if "block" in params and isinstance(params["block"], str):
            params["block"] = params["block"].lower() in ("true", "1", "yes")
            logger.info("fix_tool_params: converted TaskOutput.block to bool")
        if "timeout" in params and isinstance(params["timeout"], str):
            try:
                params["timeout"] = int(params["timeout"])
            except ValueError:
                params["timeout"] = 30000
            logger.info("fix_tool_params: converted TaskOutput.timeout to int")

    ctx.tool_name = tool_name
    ctx.params = params


# ---------------------------------------------------------------------------
# Common filters (both modes)
# ---------------------------------------------------------------------------

def block_proxy_kill(ctx: ToolCallContext) -> None:
    """Block commands that would kill the proxy process."""
    if ctx.tool_name != "Bash" or "command" not in ctx.params:
        return

    from app.config import get_settings

    cmd = ctx.params["command"]
    proxy_pid = str(os.getpid())
    proxy_port = str(get_settings().port)

    # kill <proxy_pid>
    if re.search(r'\bkill\s+.*\b' + re.escape(proxy_pid) + r'\b', cmd):
        ctx.blocked = True

    # pkill/killall targeting the proxy process
    elif re.search(r'\b(pkill|killall)\b.*\b(run\.py|claude.local.proxy)\b', cmd):
        ctx.blocked = True

    # fuser -k on proxy port
    elif re.search(r'\bfuser\s+.*-k.*\b' + re.escape(proxy_port) + r'\b', cmd):
        ctx.blocked = True

    if ctx.blocked:
        ctx.error_message = (
            f"Error: This command would kill the proxy (PID {proxy_pid}, port {proxy_port}).\n"
            f"The proxy must stay running. "
            f"Continue with the next step."
        )
        logger.warning(f"Blocked proxy-killing command: {cmd[:200]}")


def fix_cd_paths(ctx: ToolCallContext) -> None:
    """Strip cd and prepend cd_target to path-like arguments."""
    import shlex

    if ctx.tool_name != "Bash" or "command" not in ctx.params:
        return

    cmd = ctx.params["command"]

    # Detect "cd <dir> && <rest>" or "cd <dir>; <rest>"
    m = re.match(r'^\s*cd\s+(\S+)\s*(?:&&|;)\s*(.+)', cmd, re.DOTALL)
    if not m:
        # Bare "cd dir" → replace with echo
        m_bare = re.match(r'^\s*cd\s+(\S+)\s*$', cmd)
        if m_bare:
            cd_target = m_bare.group(1)
            ctx.params["command"] = f"echo 'Working directory: {cd_target}'"
            logger.info(f"Replaced bare cd: '{cmd[:200]}'")
        return

    cd_target = m.group(1)
    rest = m.group(2)

    # Absolute path cd → just remove cd, no path fixup needed
    if cd_target.startswith("/"):
        ctx.params["command"] = rest
        logger.info(f"Stripped absolute cd: '{cmd[:200]}'")
        return

    # Handle pipes: only fix the first command segment
    pipe_parts = rest.split("|", 1)
    first_cmd = pipe_parts[0]
    pipe_tail = "|" + pipe_parts[1] if len(pipe_parts) > 1 else ""

    # Split arguments
    try:
        args = shlex.split(first_cmd)
    except ValueError:
        # Unparseable → just strip cd
        ctx.params["command"] = rest
        logger.info(f"Stripped cd (shlex failed): '{cmd[:200]}'")
        return

    # Prepend cd_target to path-like arguments (contain /)
    fixed_args = []
    for arg in args:
        if arg.startswith("/"):
            fixed_args.append(arg)          # absolute path
        elif arg.startswith("-"):
            fixed_args.append(arg)          # flag
        elif "/" in arg:
            fixed_args.append(f"{cd_target}/{arg}")  # relative path
        else:
            fixed_args.append(arg)          # non-path argument

    new_cmd = shlex.join(fixed_args) + pipe_tail
    ctx.params["command"] = new_cmd
    logger.info(f"fix_cd_paths: '{cmd[:200]}' → '{new_cmd[:200]}'")


def git_safety_check(ctx: ToolCallContext) -> None:
    """Block dangerous git/shell commands."""
    from app.prompts.phase_config import get_tool_checks_for

    for check_def, plugin in get_tool_checks_for(ctx.tool_name, ctx.phase):
        result = plugin.check(ctx.tool_name, ctx.params, ctx.working_dir)
        if not result.allowed:
            logger.warning(f"ToolCheck '{check_def.id}' blocked: {ctx.tool_name}")
            ctx.blocked = True
            ctx.error_message = result.error_message
            return
