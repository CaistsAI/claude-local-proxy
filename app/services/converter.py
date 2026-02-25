"""Converter between Claude and OpenAI API formats."""
import json
import logging
import uuid
from typing import Any

from app.config import get_settings
from app.prompts.phase_prompts import (
    detect_phase_from_messages,
    get_critical_prefix,
    get_phase_prompt,
    get_phase_name,
)
from app.models.claude import (
    ClaudeMessage,
    ClaudeMessagesRequest,
    ClaudeMessagesResponse,
    ContentBlock,
    TextContent,
    ThinkingContent,
    ToolResultContent,
    ToolUseContent,
    Usage,
)
from app.models.openai import (
    OpenAIChatRequest,
    OpenAIChatResponse,
    OpenAIFunction,
    OpenAIMessage,
    OpenAITool,
)

logger = logging.getLogger(__name__)

# Cache for working directory extracted from Claude Code's system prompt.
# Set once on first main request, reused for all subsequent requests.
_cached_working_dir: str | None = None



def get_working_dir() -> str | None:
    """Return the cached working directory extracted from Claude Code's system prompt."""
    return _cached_working_dir



def parse_thinking_from_text(text: str) -> tuple[str | None, str]:
    """
    Parse thinking content from model response.

    Nemotron outputs thinking in format: "thinking content</think>actual response"

    Returns:
        tuple of (thinking_text, response_text)
    """
    import re

    # Look for </think> marker
    think_pattern = r'^(.*?)</think>\s*(.*)$'
    match = re.match(think_pattern, text, re.DOTALL)

    if match:
        thinking = match.group(1).strip()
        response = match.group(2).strip()
        return thinking, response

    # No thinking marker found
    return None, text


def generate_message_id() -> str:
    """Generate a unique message ID."""
    return f"msg_{uuid.uuid4().hex[:24]}"


def map_model_name(claude_model: str) -> str:
    """Map Claude model name to vLLM model name."""
    settings = get_settings()
    return settings.model_mapping.get(claude_model, settings.default_vllm_model)






def convert_content_to_text(content: str | list[ContentBlock]) -> str:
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


def convert_claude_tools_to_openai(tools: list | None) -> list[OpenAITool] | None:
    """Convert Claude tool definitions to OpenAI format."""
    if not tools:
        return None

    openai_tools = []
    for tool in tools:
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

    return openai_tools if openai_tools else None


def convert_claude_tool_choice_to_openai(tool_choice: dict | None) -> str | dict | None:
    """Convert Claude tool_choice to OpenAI format."""
    if not tool_choice:
        return None

    choice_type = tool_choice.get("type", "auto")

    if choice_type == "auto":
        return "auto"
    elif choice_type == "any":
        return "required"
    elif choice_type == "tool":
        tool_name = tool_choice.get("name", "")
        return {"type": "function", "function": {"name": tool_name}}

    return "auto"


def _extract_environment_info(system_content: str) -> dict:
    """Extract dynamic environment info from Claude Code's native system prompt."""
    import re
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
    """Build dynamic environment info only. Static rules are in checks.md Common section."""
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


def _patch_task_instructions(system_content: str) -> str:
    """
    Rewrite Task/TaskOutput descriptions in the system prompt to prevent
    the model from calling TaskOutput after foreground Task calls.
    """
    import re

    system_content = re.sub(
        r'When the agent is done, it will return a single message back to you.*?'
        r'You can use this ID to resume the agent later if needed for follow-up work\.',
        'When the agent is done, the result is returned directly in the tool_result. '
        'The response also includes an agentId for resuming later, but you do NOT need '
        'to call TaskOutput to get the result. The result is already in the tool_result. '
        'Only use TaskOutput when you set run_in_background=true.',
        system_content,
        flags=re.DOTALL,
    )

    system_content = re.sub(
        r'(Retrieves output from a running or completed task)',
        r'\1. IMPORTANT: Only use this tool for tasks started with run_in_background=true. '
        r'For normal (foreground) Task calls, the result is already in the tool_result - do NOT call TaskOutput',
        system_content,
    )

    return system_content


def convert_claude_to_openai(request: ClaudeMessagesRequest) -> OpenAIChatRequest:
    """Convert Claude messages request to OpenAI chat request."""
    openai_messages: list[OpenAIMessage] = []

    # Handle system message
    system_content = ""
    if request.system:
        if isinstance(request.system, str):
            system_content = request.system
        elif isinstance(request.system, list):
            system_content = " ".join(
                item.get("text", "") for item in request.system if item.get("type") == "text"
            )
        else:
            system_content = str(request.system)

    logger.info(f"Original system prompt: {len(system_content)} chars, preview: {system_content[:200]}")

    # Extract and cache working directory from Claude Code system prompt
    global _cached_working_dir
    if _cached_working_dir is None:
        import re as _re
        _cwd_match = _re.search(r'Primary working directory:\s*(\S+)', system_content)
        if _cwd_match:
            _cached_working_dir = _cwd_match.group(1)
            logger.info(f"Cached working directory: {_cached_working_dir}")

    is_haiku = "haiku" in request.model.lower()

    # Debug: dump incoming messages summary
    for idx, msg in enumerate(request.messages):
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

    settings = get_settings()
    is_passthrough = settings.passthrough_system_prompt

    # Pre-scan: find tool_use_ids from suggestion mode (rewrite mode only)
    suggestion_tool_ids = set()
    if not is_passthrough:
        for msg in request.messages:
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
                            suggestion_tool_ids.add(block_dict.get("tool_use_id", ""))
        if suggestion_tool_ids:
            logger.info(f"Filtering {len(suggestion_tool_ids)} suggestion-mode tool results from conversation")
    if is_passthrough:
        logger.info("Passthrough mode: using Claude Code's system prompt as-is")
    elif is_haiku:
        logger.info("Haiku suggestion request: skipping phase prompts and tool instructions")
    else:
        system_content = _patch_task_instructions(system_content)

        current_phase = detect_phase_from_messages(request.messages)
        phase_prompt = get_phase_prompt(current_phase)
        logger.info(f"Phase: {get_phase_name(current_phase)}")

        critical_prefix = get_critical_prefix()
        env_info = _extract_environment_info(system_content)
        environment_prompt = _build_environment_prompt(env_info)
        system_content = critical_prefix + "\n\n" + phase_prompt + "\n\n" + environment_prompt

    if system_content:
        logger.info(f"System prompt length: {len(system_content)} chars")
        openai_messages.append(
            OpenAIMessage(role="system", content=system_content)
        )

    # Convert messages
    for msg in request.messages:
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
                    if tool_use_id in suggestion_tool_ids:
                        logger.info(f"Filtered suggestion-mode tool_result (id={tool_use_id})")
                        continue
                    tool_content = block_dict.get("content", "")
                    if isinstance(tool_content, list):
                        tool_content = " ".join(
                            item.get("text", "") for item in tool_content
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    content_str = str(tool_content)

                    openai_messages.append(
                        OpenAIMessage(
                            role="tool",
                            content=content_str,
                            tool_call_id=tool_use_id,
                        )
                    )
                elif block_dict.get("type") == "text":
                    user_text = block_dict.get("text", "")
                    openai_messages.append(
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
                    if block_dict.get("id", "") in suggestion_tool_ids:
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
                openai_messages.append(
                    OpenAIMessage(
                        role="assistant",
                        content="\n".join(text_parts) if text_parts else None,
                        tool_calls=tool_calls if tool_calls else None,
                    )
                )
        else:
            text_content = convert_content_to_text(content)
            openai_messages.append(
                OpenAIMessage(role=role, content=text_content)
            )

    # Map model name
    vllm_model = map_model_name(request.model)

    max_output_tokens = request.max_tokens
    logger.info(f"max_tokens from client: {max_output_tokens}")

    if is_passthrough:
        # Passthrough mode: pass through client values as-is
        enable_thinking = settings.enable_thinking
        openai_tools = convert_claude_tools_to_openai(request.tools) if request.tools else None
        temperature = request.temperature
        top_p = request.top_p
    else:
        # Rewrite mode: apply model-specific defaults and filtering
        if is_haiku:
            max_output_tokens = min(max_output_tokens, 500)
            logger.info(f"Haiku sub-task: max_tokens={max_output_tokens}")

        is_compaction = False
        if openai_messages:
            last_msg = openai_messages[-1]
            last_content = last_msg.content if hasattr(last_msg, 'content') else ""
            if isinstance(last_content, str) and "Your task is to create a detailed summary" in last_content:
                is_compaction = True
                logger.info("Compaction request detected")

        if is_haiku or is_compaction:
            enable_thinking = False
        else:
            enable_thinking = settings.enable_thinking

        openai_tools = convert_claude_tools_to_openai(request.tools) if request.tools and not is_haiku and not is_compaction else None
        temperature = request.temperature if request.temperature is not None else 1.0
        top_p = request.top_p if request.top_p is not None else 0.95

    logger.info(f"enable_thinking: {enable_thinking}")

    openai_tool_choice = convert_claude_tool_choice_to_openai(request.tool_choice) if openai_tools else None

    if openai_tools:
        tool_names = [t.function.name for t in openai_tools]
        logger.info(f"Available tools ({len(tool_names)}): {tool_names}")

    return OpenAIChatRequest(
        model=vllm_model,
        messages=openai_messages,
        tools=openai_tools,
        tool_choice=openai_tool_choice,
        max_tokens=max_output_tokens,
        temperature=temperature,
        top_p=top_p,
        stop=request.stop_sequences,
        stream=request.stream,
        chat_template_kwargs={"enable_thinking": enable_thinking},
    )


def convert_openai_to_claude(
    openai_response: OpenAIChatResponse,
    original_model: str,
) -> ClaudeMessagesResponse:
    """Convert OpenAI chat response to Claude messages response."""
    content_blocks: list[ContentBlock] = []

    if openai_response.choices:
        choice = openai_response.choices[0]
        if choice.message:
            content_text = choice.message.content or ""

            # Handle native tool_calls from API
            if choice.message.tool_calls:
                # Add text/thinking content first
                if content_text:
                    thinking_text, remaining_text = parse_thinking_from_text(content_text)
                    if thinking_text:
                        content_blocks.append(ThinkingContent(type="thinking", thinking=thinking_text))
                    if remaining_text:
                        content_blocks.append(TextContent(type="text", text=remaining_text))

                for tc in choice.message.tool_calls:
                    tool_id = tc.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                    function = tc.get("function", {})
                    tool_name = function.get("name", "")
                    try:
                        tool_input = json.loads(function.get("arguments", "{}"))
                    except json.JSONDecodeError:
                        tool_input = {}

                    content_blocks.append(
                        ToolUseContent(
                            type="tool_use",
                            id=tool_id,
                            name=tool_name,
                            input=tool_input,
                        )
                    )
            # No tool_calls - text only response
            elif content_text:
                thinking_text, remaining_text = parse_thinking_from_text(content_text)
                if thinking_text:
                    content_blocks.append(ThinkingContent(type="thinking", thinking=thinking_text))
                if remaining_text:
                    content_blocks.append(TextContent(type="text", text=remaining_text))

    # If no content blocks, add empty text
    if not content_blocks:
        content_blocks.append(TextContent(type="text", text=""))

    # Map finish reason
    stop_reason = "end_turn"
    if openai_response.choices:
        finish_reason = openai_response.choices[0].finish_reason
        if finish_reason == "length":
            stop_reason = "max_tokens"
        elif finish_reason == "stop":
            stop_reason = "end_turn"
        elif finish_reason == "tool_calls":
            stop_reason = "tool_use"

    has_tool_use = any(isinstance(b, ToolUseContent) or (isinstance(b, dict) and b.get("type") == "tool_use") for b in content_blocks)
    if has_tool_use:
        stop_reason = "tool_use"

    usage = Usage(
        input_tokens=openai_response.usage.prompt_tokens if openai_response.usage else 0,
        output_tokens=openai_response.usage.completion_tokens if openai_response.usage else 0,
    )

    return ClaudeMessagesResponse(
        id=generate_message_id(),
        type="message",
        role="assistant",
        content=content_blocks,
        model=original_model,
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=usage,
    )


def build_message_start_event(message_id: str, model: str) -> dict[str, Any]:
    """Build message_start SSE event data."""
    return {
        "type": "message_start",
        "message": {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": model,
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        },
    }


def build_content_block_start_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_start SSE event data."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {"type": "text", "text": ""},
    }


def build_content_block_delta_event(text: str, index: int = 0) -> dict[str, Any]:
    """Build content_block_delta SSE event data."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {"type": "text_delta", "text": text},
    }


def build_content_block_stop_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_stop SSE event data."""
    return {
        "type": "content_block_stop",
        "index": index,
    }


def build_thinking_block_start_event(index: int = 0) -> dict[str, Any]:
    """Build content_block_start SSE event for thinking."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {"type": "thinking", "thinking": ""},
    }


def build_thinking_delta_event(thinking: str, index: int = 0) -> dict[str, Any]:
    """Build content_block_delta SSE event for thinking."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {"type": "thinking_delta", "thinking": thinking},
    }


def build_message_delta_event(
    stop_reason: str = "end_turn",
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> dict[str, Any]:
    """Build message_delta SSE event data."""
    return {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def build_message_stop_event() -> dict[str, Any]:
    """Build message_stop SSE event data."""
    return {"type": "message_stop"}


def build_tool_use_block_start_event(index: int, tool_id: str, tool_name: str) -> dict[str, Any]:
    """Build content_block_start SSE event for tool_use."""
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {
            "type": "tool_use",
            "id": tool_id,
            "name": tool_name,
            "input": {},
        },
    }


def build_tool_use_delta_event(index: int, partial_json: str) -> dict[str, Any]:
    """Build content_block_delta SSE event for tool_use input."""
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {
            "type": "input_json_delta",
            "partial_json": partial_json,
        },
    }
