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

# Cache for working directory extracted from Claude Code's system prompt.
_cached_working_dir: str | None = None


def get_working_dir() -> str | None:
    """Return the cached working directory."""
    return _cached_working_dir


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
    """Extract and cache working directory from system prompt."""
    global _cached_working_dir
    if _cached_working_dir is None:
        m = re.search(r'Primary working directory:\s*(\S+)', ctx.system_content)
        if m:
            _cached_working_dir = m.group(1)
            logger.info(f"Cached working directory: {_cached_working_dir}")
    ctx.working_dir = _cached_working_dir


def detect_model_type(ctx: RequestContext) -> None:
    """Detect if this is a haiku (lightweight) request."""
    ctx.is_haiku = "haiku" in ctx.request.model.lower()

    # Debug: dump incoming messages summary
    for idx, msg in enumerate(ctx.request.messages):
        if isinstance(msg, dict):
            _role = msg.get("role", "?")
            _content = msg.get("content", "")
        else:
            _role = getattr(msg, "role", "?")
            _content = getattr(msg, "content", "")
        if isinstance(_content, str):
            _preview = _content[:150].replace("\n", "\\n")
        elif isinstance(_content, list):
            _types = [
                (b.get("type", "?") if isinstance(b, dict) else getattr(b, "type", "?"))
                for b in _content[:5]
            ]
            _first_text = ""
            for b in _content:
                b_dict = b if isinstance(b, dict) else (b.model_dump() if hasattr(b, "model_dump") else {})
                if b_dict.get("type") == "text":
                    _first_text = str(b_dict.get("text", ""))[:150].replace("\n", "\\n")
                    break
            _preview = f"blocks={len(_content)} types={_types} first_text={_first_text}"
        else:
            _preview = str(_content)[:150]
        logger.info(f"MSG[{idx}] role={_role} {_preview}")


def convert_messages(ctx: RequestContext) -> None:
    """Convert Claude messages to OpenAI format, applying suggestion_tool_ids filtering."""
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
                    if tool_use_id in ctx.suggestion_tool_ids:
                        logger.info(f"Filtered suggestion-mode tool_result (id={tool_use_id})")
                        continue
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
                    if block_dict.get("id", "") in ctx.suggestion_tool_ids:
                        continue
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

    if ctx.openai_tools:
        tool_names = [t.function.name for t in ctx.openai_tools]
        logger.info(f"Available tools ({len(tool_names)}): {tool_names}")


def map_model(ctx: RequestContext) -> None:
    """Map Claude model name to vLLM model name."""
    ctx.vllm_model = ctx.settings.model_mapping.get(
        ctx.request.model, ctx.settings.default_vllm_model
    )


def apply_thinking_config(ctx: RequestContext) -> None:
    """Set enable_thinking and thinking_budget based on mode, model type, and phase."""
    if ctx.is_haiku or ctx.is_compaction:
        ctx.enable_thinking = False
        ctx.thinking_budget = None
    else:
        ctx.enable_thinking = ctx.settings.enable_thinking
        if ctx.enable_thinking:
            THINKING_BUDGETS = {
                "planning": 8000,
                "verification": 8000,
                "normal": 4000,
                "implementation": 2000,
                "report": 4000,
            }
            ctx.thinking_budget = THINKING_BUDGETS.get(ctx.phase, 4000)
    logger.info(f"enable_thinking: {ctx.enable_thinking}, thinking_budget: {ctx.thinking_budget}, phase: {ctx.phase}")


def apply_sampling_params(ctx: RequestContext) -> None:
    """Apply temperature/top_p/top_k — passthrough uses client values, rewrite uses defaults."""
    is_passthrough = ctx.settings.passthrough_system_prompt
    if is_passthrough:
        ctx.temperature = ctx.request.temperature
        ctx.top_p = ctx.request.top_p
    else:
        ctx.temperature = ctx.request.temperature if ctx.request.temperature is not None else 0.6
        ctx.top_p = ctx.request.top_p if ctx.request.top_p is not None else 0.95
        ctx.top_k = 20

    logger.info(f"max_tokens from client: {ctx.max_tokens}, top_k: {ctx.top_k}")


# ---------------------------------------------------------------------------
# Rewrite-mode only filters
# ---------------------------------------------------------------------------

def filter_suggestion_tools(ctx: RequestContext) -> None:
    """Pre-scan messages to find suggestion-mode tool_use_ids for filtering."""
    for msg in ctx.request.messages:
        if isinstance(msg, dict):
            msg_role = msg.get("role", "user")
            msg_content = msg.get("content", "")
        else:
            msg_role = msg.role
            msg_content = msg.content
        if msg_role == "user" and isinstance(msg_content, list):
            for block in msg_content:
                block_dict = block if isinstance(block, dict) else (
                    block.model_dump() if hasattr(block, "model_dump") else {}
                )
                if block_dict.get("type") == "tool_result":
                    tc = block_dict.get("content", "")
                    if isinstance(tc, list):
                        tc = " ".join(
                            item.get("text", "") for item in tc
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    if "No tools needed for suggestion" in str(tc):
                        ctx.suggestion_tool_ids.add(block_dict.get("tool_use_id", ""))
    if ctx.suggestion_tool_ids:
        logger.info(f"Filtering {len(ctx.suggestion_tool_ids)} suggestion-mode tool results from conversation")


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


def detect_compaction(ctx: RequestContext) -> None:
    """Detect compaction requests from message content."""
    if ctx.openai_messages:
        last_msg = ctx.openai_messages[-1]
        last_content = last_msg.content if hasattr(last_msg, 'content') else ""
        if isinstance(last_content, str) and "Your task is to create a detailed summary" in last_content:
            ctx.is_compaction = True
            logger.info("Compaction request detected")


def apply_haiku_limits(ctx: RequestContext) -> None:
    """Limit max_tokens and remove tools for haiku/compaction requests."""
    if ctx.is_haiku:
        ctx.max_tokens = min(ctx.max_tokens, 500)
        ctx.openai_tools = None
        ctx.openai_tool_choice = None
        logger.info(f"Haiku sub-task: max_tokens={ctx.max_tokens}")

    if ctx.is_compaction:
        ctx.openai_tools = None
        ctx.openai_tool_choice = None
