"""Request pipeline filters — Claude Request → OpenAI Request."""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

from app.models.openai import OpenAIFunction, OpenAIMessage, OpenAITool

if TYPE_CHECKING:
    from app.pipeline import RequestContext

logger = logging.getLogger(__name__)

# Working directory for path_guard.
# Updated only by main session requests; subagent requests are ignored.
# Detection: main session = "You are Claude Code", subagent = "You are an agent for Claude Code"
_project_root: str | None = None


def get_working_dir() -> str | None:
    """Return the project root directory for path_guard."""
    return _project_root


def _is_subagent(system_content: str) -> bool:
    """Detect if this request is from a Task subagent (not the main session)."""
    return "You are an agent for Claude Code" in system_content


# ---------------------------------------------------------------------------
# Shared helpers (used by multiple filters)
# ---------------------------------------------------------------------------

def _convert_content_to_text(content) -> str:
    """Convert Claude content to plain text."""
    if isinstance(content, str):
        return content

    text_parts = []
    for block in content:
        if isinstance(block, dict):
            block_type = block.get("type", "text")
            if block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "tool_use":
                tool_name = block.get("name", "unknown")
                tool_input = block.get("input", {})
                text_parts.append(f"[Tool Call: {tool_name}]\n{json.dumps(tool_input, indent=2)}")
            elif block_type == "tool_result":
                tool_content = block.get("content", "")
                if isinstance(tool_content, list):
                    tool_content = " ".join(
                        item.get("text", "") for item in tool_content if item.get("type") == "text"
                    )
                text_parts.append(f"[Tool Result]\n{tool_content}")
        elif hasattr(block, "type"):
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                text_parts.append(f"[Tool Call: {block.name}]\n{json.dumps(block.input, indent=2)}")
            elif block.type == "tool_result":
                content_text = block.content
                if isinstance(content_text, list):
                    content_text = " ".join(
                        item.text for item in content_text if hasattr(item, "text")
                    )
                text_parts.append(f"[Tool Result]\n{content_text}")

    return "\n".join(text_parts) if text_parts else ""


def _extract_environment_info(system_content: str) -> dict:
    """Extract dynamic environment info from Claude Code's native system prompt."""
    info = {}

    m = re.search(r'Primary working directory:\s*(\S+)', system_content)
    if m:
        info['working_dir'] = m.group(1)

    m = re.search(r'Platform:\s*(\S+)', system_content)
    if m:
        info['platform'] = m.group(1)

    m = re.search(r'Current branch:\s*(\S+)', system_content)
    if m:
        info['branch'] = m.group(1)

    m = re.search(r'Status:\n((?:.*\n)*?)(?:\n(?=[A-Z])|\Z)', system_content)
    if m:
        info['git_status'] = m.group(1).strip()

    return info


def _build_environment_prompt(env_info: dict) -> str:
    """Build dynamic environment info string."""
    lines = ["# Environment"]
    if env_info.get('working_dir'):
        lines.append(f"Working directory: {env_info['working_dir']}")
    if env_info.get('platform'):
        lines.append(f"Platform: {env_info['platform']}")
    if env_info.get('branch'):
        lines.append(f"Git branch: {env_info['branch']}")
    if env_info.get('git_status'):
        lines.append(f"Git status:\n{env_info['git_status']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Common filters (both modes)
# ---------------------------------------------------------------------------

def extract_system_prompt(ctx: RequestContext) -> None:
    """Extract system prompt text from the request."""
    if ctx.request.system:
        if isinstance(ctx.request.system, str):
            ctx.system_content = ctx.request.system
        elif isinstance(ctx.request.system, list):
            ctx.system_content = " ".join(
                item.get("text", "") for item in ctx.request.system if item.get("type") == "text"
            )
        else:
            ctx.system_content = str(ctx.request.system)

    logger.info(f"Original system prompt: {len(ctx.system_content)} chars, preview: {ctx.system_content[:200]}")


def cache_working_dir(ctx: RequestContext) -> None:
    """Extract working directory from system prompt and track project root.

    Only main session requests update _project_root.
    Subagent requests (detected by "You are an agent for Claude Code") are ignored.
    """
    global _project_root
    m = re.search(r'Primary working directory:\s*(\S+)', ctx.system_content)
    if not m:
        ctx.working_dir = _project_root
        return

    current_dir = m.group(1)

    if _is_subagent(ctx.system_content):
        logger.info(f"Subagent request: working_dir={current_dir} (project_root={_project_root})")
        ctx.working_dir = _project_root
        return

    # Main session — update project root
    if _project_root != current_dir:
        logger.info(f"Project root: {_project_root} -> {current_dir}")
        _project_root = current_dir

    ctx.working_dir = _project_root


def detect_model_type(ctx: RequestContext) -> None:
    """Detect if this is a haiku (lightweight) request."""
    ctx.is_haiku = "haiku" in ctx.request.model.lower()


def convert_messages(ctx: RequestContext) -> None:
    """Convert Claude messages to OpenAI format."""
    # Add system message
    if ctx.system_content:
        logger.info(f"System prompt length: {len(ctx.system_content)} chars")
        ctx.openai_messages.append(
            OpenAIMessage(role="system", content=ctx.system_content)
        )

    for msg in ctx.request.messages:
        if isinstance(msg, dict):
            role = msg.get("role", "user")
            content = msg.get("content", "")
        else:
            role = msg.role
            content = msg.content

        # Handle tool_result messages (user role with tool_result content)
        if role == "user" and isinstance(content, list):
            for block in content:
                block_dict = block if isinstance(block, dict) else block.model_dump()
                if block_dict.get("type") == "tool_result":
                    tool_use_id = block_dict.get("tool_use_id", "")
                    tool_content = block_dict.get("content", "")
                    if isinstance(tool_content, list):
                        tool_content = " ".join(
                            item.get("text", "") for item in tool_content
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    content_str = str(tool_content)

                    ctx.openai_messages.append(
                        OpenAIMessage(
                            role="tool",
                            content=content_str,
                            tool_call_id=tool_use_id,
                        )
                    )
                elif block_dict.get("type") == "text":
                    user_text = block_dict.get("text", "")
                    ctx.openai_messages.append(
                        OpenAIMessage(role="user", content=user_text)
                    )
        # Handle assistant messages with tool_use
        elif role == "assistant" and isinstance(content, list):
            text_parts = []
            tool_calls = []
            for block in content:
                block_dict = block if isinstance(block, dict) else block.model_dump()
                if block_dict.get("type") == "text":
                    text_parts.append(block_dict.get("text", ""))
                elif block_dict.get("type") == "tool_use":
                    tool_calls.append({
                        "id": block_dict.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block_dict.get("name", ""),
                            "arguments": json.dumps(block_dict.get("input", {})),
                        },
                    })
            if text_parts or tool_calls:
                ctx.openai_messages.append(
                    OpenAIMessage(
                        role="assistant",
                        content="\n".join(text_parts) if text_parts else None,
                        tool_calls=tool_calls if tool_calls else None,
                    )
                )
        else:
            text_content = _convert_content_to_text(content)
            ctx.openai_messages.append(
                OpenAIMessage(role=role, content=text_content)
            )


def convert_tools(ctx: RequestContext) -> None:
    """Convert Claude tool definitions to OpenAI format."""
    if not ctx.request.tools:
        return

    # In rewrite mode, exclude tools configured in playbook.md
    excluded: set[str] = set()
    if not ctx.settings.passthrough_system_prompt:
        from app.prompts.phase_config import get_excluded_tools
        excluded = get_excluded_tools()

    openai_tools = []
    for tool in ctx.request.tools:
        if isinstance(tool, dict):
            name = tool.get("name", "")
            description = tool.get("description", "")
            input_schema = tool.get("input_schema", {})
        else:
            name = tool.name
            description = tool.description
            input_schema = tool.input_schema

        if name in excluded:
            continue

        openai_tools.append(
            OpenAITool(
                type="function",
                function=OpenAIFunction(
                    name=name,
                    description=description,
                    parameters=input_schema,
                ),
            )
        )

    ctx.openai_tools = openai_tools if openai_tools else None
    input_count = len(ctx.request.tools) if ctx.request.tools else 0
    output_count = len(openai_tools)
    tool_names = [ot.function.name for ot in openai_tools]
    logger.info(f"Available tools ({output_count}): {tool_names}")
    if input_count != output_count:
        logger.warning(f"Tools filtered: {input_count} -> {output_count} (excluded: {excluded})")

    # Convert tool_choice
    if ctx.openai_tools and ctx.request.tool_choice:
        tc = ctx.request.tool_choice
        choice_type = tc.get("type", "auto")
        if choice_type == "auto":
            ctx.openai_tool_choice = "auto"
        elif choice_type == "any":
            ctx.openai_tool_choice = "required"
        elif choice_type == "tool":
            tool_name = tc.get("name", "")
            ctx.openai_tool_choice = {"type": "function", "function": {"name": tool_name}}
        else:
            ctx.openai_tool_choice = "auto"



def map_model(ctx: RequestContext) -> None:
    """Map Claude model name to vLLM model name."""
    ctx.vllm_model = ctx.settings.model_mapping.get(
        ctx.request.model, ctx.settings.default_vllm_model
    )


def _inject_to_system(ctx: RequestContext, _label: str, value: str) -> None:
    """Generic handler: append text value to system prompt."""
    ctx.system_content = ctx.system_content + "\n\n" + value


# ---------------------------------------------------------------------------
# Runtime handler registry: {mode → {playbook.md label → handler(ctx, label, value)}}
#
# To add a new text-injection item:
#   1. Add "- [x] MY LABEL: text..." to playbook.md
#   2. Add "MY LABEL" to _TEXT_LABELS in phase_config.py
#   3. Add one entry here in the appropriate mode dict
# ---------------------------------------------------------------------------
RUNTIME_HANDLERS: dict[str, dict[str, callable]] = {
    "passthrough": {
        "THINKING INSTRUCTION": _inject_to_system,
        "WORKING DIR INSTRUCTION": _inject_to_system,
    },
    "rewrite": {
        # System prompt is rebuilt in rewrite mode; add handlers here if needed
    },
}


def apply_runtime_handlers(ctx: RequestContext) -> None:
    """Execute all runtime handlers for the current mode."""
    from app.prompts.phase_config import get_runtime_value

    mode = "passthrough" if ctx.is_passthrough else "rewrite"
    handlers = RUNTIME_HANDLERS.get(mode, {})
    for label, handler in handlers.items():
        value = get_runtime_value(label)
        if value:
            handler(ctx, label, value)


_PHASE_THINKING_BUDGETS = {
    "planning": 8000,
    "verification": 8000,
    "normal": 4000,
    "implementation": 2000,
    "report": 4000,
}


def apply_thinking_config(ctx: RequestContext) -> None:
    """Set enable_thinking and thinking_budget based on mode, model type, and phase."""
    if ctx.is_haiku or ctx.is_compaction:
        ctx.enable_thinking = False
        ctx.thinking_budget = None
    else:
        ctx.enable_thinking = ctx.settings.enable_thinking
        if ctx.enable_thinking:
            ctx.thinking_budget = _PHASE_THINKING_BUDGETS.get(ctx.phase, 4000)
    logger.info(f"enable_thinking: {ctx.enable_thinking}, thinking_budget: {ctx.thinking_budget}, phase: {ctx.phase}")


def apply_sampling_params(ctx: RequestContext) -> None:
    """Apply temperature/top_p/top_k from playbook.md SAMPLING config."""
    from app.prompts.phase_config import get_sampling_params

    sampling = get_sampling_params()
    ctx.temperature = sampling.temperature
    ctx.top_p = sampling.top_p
    ctx.top_k = sampling.top_k

    logger.info(f"max_tokens from client: {ctx.max_tokens}, sampling: temp={ctx.temperature}, top_p={ctx.top_p}, top_k={ctx.top_k}")


# ---------------------------------------------------------------------------
# Rewrite-mode only filters
# ---------------------------------------------------------------------------

def build_phase_prompt(ctx: RequestContext) -> None:
    """Build phase-specific system prompt (rewrite mode, non-haiku only)."""
    if ctx.is_haiku:
        logger.info("Haiku suggestion request: skipping phase prompts and tool instructions")
        return

    from app.prompts.phase_prompts import (
        detect_phase_from_messages,
        get_critical_prefix,
        get_phase_name,
        get_phase_prompt,
    )

    ctx.phase = detect_phase_from_messages(ctx.request.messages)
    phase_prompt = get_phase_prompt(ctx.phase)
    logger.info(f"Phase: {get_phase_name(ctx.phase)}")

    critical_prefix = get_critical_prefix()
    ctx.env_info = _extract_environment_info(ctx.system_content)
    environment_prompt = _build_environment_prompt(ctx.env_info)
    ctx.system_content = critical_prefix + "\n\n" + phase_prompt + "\n\n" + environment_prompt


def patch_task_instructions(ctx: RequestContext) -> None:
    """Rewrite Task/TaskOutput descriptions in the system prompt (rewrite mode, non-haiku only)."""
    if ctx.is_haiku:
        return

    ctx.system_content = re.sub(
        r'When the agent is done, it will return a single message back to you.*?'
        r'You can use this ID to resume the agent later if needed for follow-up work\.',
        'When the agent is done, the result is returned directly in the tool_result. '
        'The response also includes an agentId for resuming later, but you do NOT need '
        'to call TaskOutput to get the result. The result is already in the tool_result. '
        'Only use TaskOutput when you set run_in_background=true.',
        ctx.system_content,
        flags=re.DOTALL,
    )

    ctx.system_content = re.sub(
        r'(Retrieves output from a running or completed task)',
        r'\1. IMPORTANT: Only use this tool for tasks started with run_in_background=true. '
        r'For normal (foreground) Task calls, the result is already in the tool_result - do NOT call TaskOutput',
        ctx.system_content,
    )


def expand_deferred_tools(ctx: RequestContext) -> None:
    """Expand deferred tools from <available-deferred-tools> tags.

    Claude Code v2.1.63+ sends most tools as deferred (name-only in
    <available-deferred-tools> tags in user messages).  vLLM doesn't
    support defer_loading, so we inject the full tool schemas from our
    registry into ctx.request.tools before convert_tools runs.
    """
    from app.models.claude import ToolDefinition
    from app.tools.tool_schemas import get_tool_schema

    # Collect tool names already present in the tools array
    existing: set[str] = set()
    if ctx.request.tools:
        for t in ctx.request.tools:
            name = t.get("name", "") if isinstance(t, dict) else t.name
            existing.add(name)

    # Scan all messages for <available-deferred-tools> tags
    deferred_names: list[str] = []
    tag_re = re.compile(
        r"<available-deferred-tools>(.*?)</available-deferred-tools>",
        re.DOTALL,
    )

    for msg in ctx.request.messages:
        content = msg.get("content", "") if isinstance(msg, dict) else msg.content
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    texts.append(block.get("text", ""))
                elif hasattr(block, "type") and block.type == "text":
                    texts.append(block.text)
        else:
            continue

        for text in texts:
            for m in tag_re.finditer(text):
                raw = m.group(1).strip()
                for line in raw.splitlines():
                    name = line.strip().rstrip(",").strip()
                    if name and name not in existing:
                        deferred_names.append(name)
                        existing.add(name)

    if not deferred_names:
        return

    # Inject tool definitions from schema registry
    if ctx.request.tools is None:
        ctx.request.tools = []

    injected = []
    missing = []
    for name in deferred_names:
        schema = get_tool_schema(name)
        if schema:
            ctx.request.tools.append(
                ToolDefinition(
                    name=name,
                    description=schema["description"],
                    input_schema=schema["input_schema"],
                )
            )
            injected.append(name)
        else:
            missing.append(name)

    logger.info(f"Deferred tools expanded: {len(injected)} injected ({injected})")
    if missing:
        logger.warning(f"Deferred tools missing from registry: {missing}")


def detect_compaction(ctx: RequestContext) -> None:
    """Detect compaction requests from message content."""
    if ctx.openai_messages:
        last_msg = ctx.openai_messages[-1]
        last_content = last_msg.content if hasattr(last_msg, 'content') else ""
        if isinstance(last_content, str) and "Your task is to create a detailed summary" in last_content:
            ctx.is_compaction = True
            logger.info("Compaction request detected")


