"""Converter between Claude and OpenAI API formats."""
import json
import logging
import uuid
from typing import Any

from app.config import get_settings
from app.prompts.behavior_instructions import (
    CLAUDE_BEHAVIOR_PROMPT,
    DOCUMENTATION_ENGINEER_PROMPT,
    detect_documentation_mode,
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


def sanitize_tool_call_patterns(text: str) -> str:
    """
    Sanitize tool call patterns in user input to prevent prompt injection.

    If user input contains patterns like <function=Read> or <tool_call>,
    Nemotron may echo them back in its output, causing the proxy to
    misparse them as actual tool calls. This function escapes such
    patterns by inserting zero-width spaces to break the pattern match
    while preserving readability for the LLM.
    """
    # Escape patterns that the output parser uses for tool call detection
    # (see routers/messages.py: "<tool_call>", "<function=", "</function>",
    #  "<parameter=", "</parameter>")
    text = text.replace('<function=', '<\u200bfunction=')
    text = text.replace('</function>', '</\u200bfunction>')
    text = text.replace('<tool_call>', '<\u200btool_call>')
    text = text.replace('</tool_call>', '</\u200btool_call>')
    text = text.replace('<parameter=', '<\u200bparameter=')
    text = text.replace('</parameter>', '</\u200bparameter>')
    return text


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
                # Convert tool_use to text representation
                tool_name = block.get("name", "unknown")
                tool_input = block.get("input", {})
                text_parts.append(f"[Tool Call: {tool_name}]\n{json.dumps(tool_input, indent=2)}")
            elif block_type == "tool_result":
                # Convert tool_result to text representation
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


def _patch_task_instructions(system_content: str) -> str:
    """
    Rewrite Task/TaskOutput descriptions in the system prompt to prevent
    the model from calling TaskOutput after foreground Task calls.
    """
    import re

    # Replace the misleading "agent is done" paragraph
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

    # Also patch TaskOutput description to clarify when to use it
    system_content = re.sub(
        r'(Retrieves output from a running or completed task)',
        r'\1. IMPORTANT: Only use this tool for tasks started with run_in_background=true. '
        r'For normal (foreground) Task calls, the result is already in the tool_result - do NOT call TaskOutput',
        system_content,
    )

    return system_content


def build_tool_instructions(tools: list | None) -> str:
    """ツールがある場合、モデルに出力形式を指示するプロンプトを生成"""
    if not tools:
        return ""

    # ツール名一覧をログ出力
    tool_names = [t.get("name", "") if isinstance(t, dict) else t.name for t in tools]
    logger.info(f"Available tools ({len(tool_names)}): {tool_names}")

    tool_descriptions = []
    for tool in tools:
        if isinstance(tool, dict):
            name = tool.get("name", "")
            description = tool.get("description", "")
            input_schema = tool.get("input_schema", {})
        else:
            name = tool.name
            description = tool.description
            input_schema = tool.input_schema

        # パラメータの説明を生成
        params = input_schema.get("properties", {})
        required = input_schema.get("required", [])
        param_list = []
        for param_name, param_info in params.items():
            req_mark = "(required)" if param_name in required else "(optional)"
            param_list.append(f"  - {param_name}: {param_info.get('description', '')} {req_mark}")

        tool_descriptions.append(f"- {name}: {description}\n" + "\n".join(param_list))

    instructions = """

[Tool Usage Instructions]
When you need to use a tool, output it in the following format:
<tool_call><function=ToolName><parameter=param_name>value</parameter></function></tool_call>

Available tools:
""" + "\n".join(tool_descriptions) + """

Example:
<tool_call><function=Glob><parameter=pattern>*.py</parameter></function></tool_call>
<tool_call><function=Read><parameter=file_path>/path/to/file.txt</parameter></function></tool_call>

Important: Output the tool_call tag AFTER your thinking (after </think>), not inside the thinking block.
"""
    return instructions


def convert_claude_to_openai(request: ClaudeMessagesRequest) -> OpenAIChatRequest:
    """Convert Claude messages request to OpenAI chat request."""
    openai_messages: list[OpenAIMessage] = []

    # Handle system message
    system_content = ""
    if request.system:
        if isinstance(request.system, str):
            system_content = request.system
        elif isinstance(request.system, list):
            # System can be a list of content blocks
            system_content = " ".join(
                item.get("text", "") for item in request.system if item.get("type") == "text"
            )
        else:
            system_content = str(request.system)

    # システムプロンプト内のTask/TaskOutputの説明を補正
    # Nemotronがフォアグラウンドタスク後に不要なTaskOutputを呼ぶのを防ぐ
    system_content = _patch_task_instructions(system_content)

    # 行動プロンプトをシステムプロンプト末尾にも追加
    system_content = system_content + CLAUDE_BEHAVIOR_PROMPT

    # ドキュメントモード検出: ユーザーメッセージにONキーワードがあれば有効化
    if detect_documentation_mode(request.messages):
        logger.info("Documentation mode: ACTIVE")
        system_content = system_content + DOCUMENTATION_ENGINEER_PROMPT
    else:
        logger.info("Documentation mode: off")

    # ツールがある場合、形式指示を追加
    tool_instructions = build_tool_instructions(request.tools)
    if tool_instructions:
        system_content = system_content + tool_instructions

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
                    # Convert to OpenAI tool message
                    tool_use_id = block_dict.get("tool_use_id", "")
                    tool_content = block_dict.get("content", "")
                    if isinstance(tool_content, list):
                        tool_content = " ".join(
                            item.get("text", "") for item in tool_content
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    content_str = str(tool_content)
                    logger.info(f"tool_result (tool_use_id={tool_use_id}): {content_str[:300]}")
                    openai_messages.append(
                        OpenAIMessage(
                            role="tool",
                            content=content_str,
                            tool_call_id=tool_use_id,
                        )
                    )
                elif block_dict.get("type") == "text":
                    user_text = block_dict.get("text", "")
                    user_text = sanitize_tool_call_patterns(user_text)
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
                    tool_calls.append({
                        "id": block_dict.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block_dict.get("name", ""),
                            "arguments": json.dumps(block_dict.get("input", {})),
                        },
                    })
            openai_messages.append(
                OpenAIMessage(
                    role="assistant",
                    content="\n".join(text_parts) if text_parts else None,
                    tool_calls=tool_calls if tool_calls else None,
                )
            )
        else:
            text_content = convert_content_to_text(content)
            if role == "user":
                text_content = sanitize_tool_call_patterns(text_content)
            openai_messages.append(
                OpenAIMessage(role=role, content=text_content)
            )

    # Map model name
    vllm_model = map_model_name(request.model)

    max_output_tokens = request.max_tokens
    logger.info(f"max_tokens from client: {max_output_tokens}")

    # テキストベースのツール呼び出しを使用するため、vLLMにはツールを渡さない
    # ツール形式はシステムプロンプトで指示済み

    return OpenAIChatRequest(
        model=vllm_model,
        messages=openai_messages,
        max_tokens=max_output_tokens,
        temperature=request.temperature,
        top_p=request.top_p,
        stop=request.stop_sequences,
        stream=request.stream,
    )


def convert_openai_to_claude(
    openai_response: OpenAIChatResponse,
    original_model: str,
) -> ClaudeMessagesResponse:
    """Convert OpenAI chat response to Claude messages response."""
    content_blocks: list[ContentBlock] = []
    parsed_tool_calls = None

    # Extract the assistant message content and tool_calls
    if openai_response.choices:
        choice = openai_response.choices[0]
        if choice.message:
            content_text = choice.message.content or ""

            # Check for tool_calls from API
            if choice.message.tool_calls:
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
            # If no tool_calls from API, try to parse from text content
            elif content_text:
                # First, parse thinking from text
                thinking_text, remaining_text = parse_thinking_from_text(content_text)

                # Add thinking block if present
                if thinking_text:
                    content_blocks.append(ThinkingContent(type="thinking", thinking=thinking_text))

                # Try to parse tool calls from remaining text
                parsed_tool_calls = parse_tool_calls_from_response(remaining_text)
                if parsed_tool_calls:
                    # Remove tool call markup from text for cleaner output
                    import re
                    clean_text = re.sub(r'<tool_call>.*?</tool_call>', '', remaining_text, flags=re.DOTALL)
                    clean_text = clean_text.strip()

                    if clean_text:
                        content_blocks.append(TextContent(type="text", text=clean_text))

                    for tc in parsed_tool_calls:
                        content_blocks.append(
                            ToolUseContent(
                                type="tool_use",
                                id=tc["id"],
                                name=tc["name"],
                                input=tc["input"],
                            )
                        )
                elif remaining_text:
                    # No tool calls found, just add text content
                    content_blocks.append(TextContent(type="text", text=remaining_text))

            # Add text content if we have tool_calls from API but also have text
            if choice.message.tool_calls and content_text:
                thinking_text, remaining_text = parse_thinking_from_text(content_text)
                if thinking_text:
                    content_blocks.insert(0, ThinkingContent(type="thinking", thinking=thinking_text))
                if remaining_text:
                    idx = 1 if thinking_text else 0
                    content_blocks.insert(idx, TextContent(type="text", text=remaining_text))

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

    # Check if we have tool_use blocks
    has_tool_use = any(isinstance(b, ToolUseContent) or (isinstance(b, dict) and b.get("type") == "tool_use") for b in content_blocks)
    if has_tool_use:
        stop_reason = "tool_use"

    # Build usage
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
        "usage": {"output_tokens": output_tokens},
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


def parse_tool_calls_from_response(response_content: str) -> list[dict] | None:
    """
    Try to parse tool calls from model response text.

    Some models output tool calls as text in various formats.
    This function attempts to extract them.
    """
    import re

    tool_calls = []

    # Pattern 1: Nemotron format - <function=name><parameter=key>value</parameter></function>
    nemotron_pattern = r'<function=(\w+)>(.*?)</function>'
    nemotron_matches = re.findall(nemotron_pattern, response_content, re.DOTALL)

    if nemotron_matches:
        for match in nemotron_matches:
            tool_name = match[0]
            params_content = match[1]

            # Parse <parameter=key>value</parameter> format
            param_pattern = r'<parameter=(\w+)>\s*(.*?)\s*</parameter>'
            param_matches = re.findall(param_pattern, params_content, re.DOTALL)

            tool_input = {}
            for param_name, param_value in param_matches:
                # Try to parse as JSON, otherwise keep as string
                param_value = param_value.strip()
                try:
                    tool_input[param_name] = json.loads(param_value)
                except json.JSONDecodeError:
                    tool_input[param_name] = param_value

            tool_calls.append({
                "id": f"toolu_{uuid.uuid4().hex[:24]}",
                "name": tool_name,
                "input": tool_input,
            })
        return tool_calls if tool_calls else None

    # Pattern 2: JSON format - {"tool": "name", "input": {...}}
    json_pattern = r'\{"tool":\s*"(\w+)".*?"input":\s*(\{[^}]+\})\}'
    json_matches = re.findall(json_pattern, response_content, re.DOTALL)

    if json_matches:
        for match in json_matches:
            tool_name = match[0]
            try:
                tool_input = json.loads(match[1])
            except json.JSONDecodeError:
                tool_input = {}

            tool_calls.append({
                "id": f"toolu_{uuid.uuid4().hex[:24]}",
                "name": tool_name,
                "input": tool_input,
            })
        return tool_calls if tool_calls else None

    # Pattern 3: [Tool Call: name]\n{...}
    bracket_pattern = r'\[Tool Call:\s*(\w+)\]\s*(\{[^}]+\})'
    bracket_matches = re.findall(bracket_pattern, response_content, re.DOTALL)

    if bracket_matches:
        for match in bracket_matches:
            tool_name = match[0]
            try:
                tool_input = json.loads(match[1])
            except json.JSONDecodeError:
                tool_input = {}

            tool_calls.append({
                "id": f"toolu_{uuid.uuid4().hex[:24]}",
                "name": tool_name,
                "input": tool_input,
            })
        return tool_calls if tool_calls else None

    return None
