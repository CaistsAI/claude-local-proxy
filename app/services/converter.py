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


def _get_error_recovery_hint(tool_name: str, error_text: str) -> str:
    """Return specific recovery instructions based on tool name and error content."""
    error_lower = error_text.lower()

    if tool_name == "Edit":
        if "not found in file" in error_lower or "string to replace" in error_lower:
            return (
                "RECOVERY: Your old_string did not match the file content. "
                "Do NOT guess the content. Instead:\n"
                "1. Use Read tool to see the actual file content\n"
                "2. Use Write tool to overwrite the entire file with corrected content"
            )
        if "old_string and new_string are" in error_lower and "same" in error_lower:
            return (
                "RECOVERY: old_string and new_string were identical — no change was made. "
                "Read the file again and provide a different new_string."
            )
        return (
            "RECOVERY: Edit failed. Use Read to check the file, then use Write to overwrite it."
        )

    if tool_name == "Read":
        if "eisdir" in error_lower or "directory" in error_lower:
            return (
                "RECOVERY: You tried to Read a directory, not a file. "
                "Use Glob to find the specific file, then Read that file path."
            )
        if "enoent" in error_lower or "no such file" in error_lower:
            return (
                "RECOVERY: File does not exist. Use Glob(**/<filename>) to search for it."
            )
        return "RECOVERY: Read failed. Check the file path and try again."

    if tool_name == "Bash":
        if "command not found" in error_lower or "exit code 127" in error_lower or "no such file or directory" in error_lower:
            return (
                "RECOVERY: Path or command not found. The directory/file name may be wrong "
                "(e.g., '.venv' vs 'venv', 'src' vs 'app').\n"
                "1. Use `ls -la <parent_dir>/` to see what actually exists\n"
                "2. Use `find <project_dir> -type f -name '<filename>' | head -5` to search\n"
                "3. Use the FOUND path in your next command\n"
                "Do NOT repeat the same path that failed."
            )
        if "permission denied" in error_lower:
            return (
                "RECOVERY: Permission denied.\n"
                "1. Check permissions: `ls -la <path>`\n"
                "2. Make executable if needed: `chmod +x <path>`"
            )
        return "RECOVERY: Command failed. Read the error output and fix the issue."

    if tool_name == "Write":
        if "eisdir" in error_lower or "directory" in error_lower:
            return "RECOVERY: You specified a directory, not a file path. Add a filename."
        return "RECOVERY: Write failed. Check the file path and content."

    if tool_name == "AskUserQuestion":
        return (
            "RECOVERY: AskUserQuestion failed. Do NOT retry AskUserQuestion. "
            "Skip the question and continue with your current task."
        )

    return "RECOVERY: Tool call failed. Read the error and retry with a corrected approach."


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


def _inject_error_reminder(content: str) -> str:
    """
    If a tool result contains error indicators (build errors, runtime errors),
    append a reminder telling the LLM to re-read the actual file before fixing.
    This prevents the LLM from relying on cached/memorized file contents.
    """
    import re

    content_lower = content.lower()

    # Check for error indicators
    has_error = any(keyword in content_lower for keyword in [
        "error:", "error during build", "build failed",
        "failed to compile", "syntaxerror", "typeerror",
        "cannot find module", "unexpected token",
        "expected", "unterminated",
    ])

    # Check for file references (e.g., "Dashboard.tsx:53:10")
    has_file_ref = bool(re.search(r'\.\w{2,4}:\d+', content))

    if has_error and has_file_ref:
        reminder = (
            "\n\n[IMPORTANT: This result contains build/syntax errors with file references. "
            "You MUST use Read tool with offset/limit around the error line to see the ACTUAL file content. "
            "Do NOT rely on your memory of the file. The file may differ from what you remember. "
            "After reading, use Edit tool to fix the specific line, then re-run the build.]"
        )
        content += reminder
        logger.info("Injected error reminder into tool result")

    return content


def _contains_japanese(text: str) -> bool:
    """Check if text contains Japanese characters (hiragana, katakana, or kanji)."""
    import re
    return bool(re.search(r'[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]', text))


def _inject_language_reminder(openai_messages: list) -> None:
    """
    If the last user message contains Japanese, append a short system reminder
    to respond in Japanese. This prevents the LLM from drifting to English
    due to the large English context (system prompt, tool definitions, etc.).
    """
    # Find the last user message
    last_user_text = ""
    for msg in reversed(openai_messages):
        role = msg.role if hasattr(msg, 'role') else msg.get('role', '')
        content = msg.content if hasattr(msg, 'content') else msg.get('content', '')
        if role == "user" and isinstance(content, str):
            last_user_text = content
            break

    if last_user_text and _contains_japanese(last_user_text):
        openai_messages.append(
            OpenAIMessage(role="system", content="[REMINDER: ユーザーは日本語で質問しています。必ず日本語で回答してください。]")
        )
        logger.info("Injected Japanese language reminder")



def _find_tool_info_by_id(messages: list, tool_use_id: str) -> dict | None:
    """
    Find tool_use information (name, input) from message history by tool_use_id.

    Returns:
        dict with 'name' and 'input' keys, or None if not found
    """
    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role", "")
            content = msg.get("content", [])
        else:
            role = msg.role
            content = msg.content

        if role == "assistant" and isinstance(content, list):
            for block in content:
                block_dict = block if isinstance(block, dict) else (
                    block.model_dump() if hasattr(block, "model_dump") else {}
                )
                if block_dict.get("type") == "tool_use" and block_dict.get("id") == tool_use_id:
                    return {
                        "name": block_dict.get("name", "unknown"),
                        "input": block_dict.get("input", {}),
                    }
    return None


def _format_tool_result_with_tag(tool_name: str, tool_input: dict, result: str) -> str:
    """
    Format tool result with execution tracking tags.

    This helps the LLM distinguish between described actions and actually executed actions.

    Tags:
    - [BASH_EXECUTED] for Bash commands
    - [FILE_WRITTEN] for Write operations
    - [FILE_EDITED] for Edit operations
    - [FILE_READ] for Read operations
    - [SEARCH_EXECUTED] for Glob/Grep operations
    """
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        return f"""[BASH_EXECUTED]
Command: {command}
Result:
{result}
[/BASH_EXECUTED]"""

    elif tool_name == "Write":
        file_path = tool_input.get("file_path", "")
        content = tool_input.get("content", "")
        # Ensure content is a string before slicing
        if not isinstance(content, str):
            content = str(content)
        # Show first 500 chars of content to avoid huge messages
        content_preview = content[:500] + ("..." if len(content) > 500 else "")
        return f"""[FILE_WRITTEN]
Path: {file_path}
Content written:
{content_preview}
Result: {result}
[/FILE_WRITTEN]"""

    elif tool_name == "Edit":
        file_path = tool_input.get("file_path", "")
        old_string = tool_input.get("old_string", "")
        new_string = tool_input.get("new_string", "")
        return f"""[FILE_EDITED]
Path: {file_path}
Removed: {repr(old_string[:200])}{"..." if len(old_string) > 200 else ""}
Added: {repr(new_string[:200])}{"..." if len(new_string) > 200 else ""}
Result: {result}
[/FILE_EDITED]"""

    elif tool_name == "Read":
        file_path = tool_input.get("file_path", "")
        return f"""[FILE_READ]
Path: {file_path}
Content:
{result}
[/FILE_READ]"""

    elif tool_name in ("Glob", "Grep"):
        pattern = tool_input.get("pattern", "")
        return f"""[SEARCH_EXECUTED]
Tool: {tool_name}
Pattern: {pattern}
Result:
{result}
[/SEARCH_EXECUTED]"""

    else:
        # For other tools, use generic tag
        return f"""[TOOL_EXECUTED: {tool_name}]
Input: {json.dumps(tool_input, ensure_ascii=False)[:300]}
Result:
{result}
[/TOOL_EXECUTED]"""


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
    # Also escape <tools> tags that the model sometimes uses for tool calls
    # (these pollute conversation history and teach the model bad patterns)
    text = text.replace('<tools>', '<\u200btools>')
    text = text.replace('</tools>', '</\u200btools>')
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

    # Extract git status block (from "Status:" to next blank line or section)
    m = re.search(r'Status:\n((?:.*\n)*?)(?:\n(?=[A-Z])|\Z)', system_content)
    if m:
        info['git_status'] = m.group(1).strip()

    return info


def _build_slim_native_prompt(env_info: dict) -> str:
    """Build a slim replacement for the native system prompt (~2000 chars)."""
    lines = [
        "# Environment",
    ]
    if env_info.get('working_dir'):
        lines.append(f"Working directory: {env_info['working_dir']}")
    if env_info.get('platform'):
        lines.append(f"Platform: {env_info['platform']}")
    if env_info.get('branch'):
        lines.append(f"Git branch: {env_info['branch']}")
    if env_info.get('git_status'):
        lines.append(f"Git status:\n{env_info['git_status']}")

    lines.append("")
    lines.append("# Tool Usage Rules")
    lines.append("- Use Read tool to read files (NOT cat/head/tail)")
    lines.append("- Use Write tool to create files (NOT echo/cat heredoc)")
    lines.append("- IMPORTANT: Before using Write on an EXISTING file, you MUST Read it first. For NEW files, Write directly.")
    lines.append("- Use Edit tool to modify files (NOT sed/awk)")
    lines.append("- Use Glob tool to find files by pattern (NOT find)")
    lines.append("- Use Grep tool to search content (NOT grep/rg)")
    lines.append("- Use Bash ONLY for system commands that require shell execution")
    lines.append("- If a tool call is denied, do not retry the same call. Adjust your approach.")
    lines.append("- If Read fails (file not found), use Glob to search for the file, then Read the found path.")
    lines.append("")
    lines.append("# Working Directory")
    lines.append("All file_path in Read/Write/Edit/Glob/Grep use RELATIVE paths from your working directory.")
    lines.append("Example: src/main.py, docs/plan.md (NOT absolute paths)")
    lines.append("Bash commands also start from your working directory.")
    lines.append("")
    lines.append("# Bash Commands")
    lines.append("Before running Bash commands, understand the directory structure first (use `ls` to check).")
    lines.append("Verify paths, module names, and working directories before executing.")
    lines.append("If a command fails, do NOT retry the same command. Check the directory structure and fix the command.")
    lines.append("")
    lines.append("# Thinking")
    lines.append("Do NOT deliberate on formatting. If going in circles, STOP and act.")
    lines.append("NEVER output tool calls inside <think> block. First close thinking with </think>, then call tools.")
    lines.append("")
    lines.append("# Task/TaskOutput")
    lines.append("Task tool returns result directly. NEVER call TaskOutput after Task.")
    lines.append("TaskOutput is ONLY for Bash(run_in_background=true).")
    lines.append("")
    lines.append("# AskUserQuestion")
    lines.append("Call AskUserQuestion with this exact parameter structure:")
    lines.append('questions: [{"question": "Choose next step", "header": "Next", "options": [{"label": "Option A", "description": "Do A"}, {"label": "Option B", "description": "Do B"}], "multiSelect": false}]')
    lines.append("Do NOT output AskUserQuestion as text or JSON. Call it as a tool.")
    lines.append("")
    lines.append("# Tool Rejection")
    lines.append("If a tool call is rejected, retry with corrected parameters or ask user.")
    lines.append("When instructed to save to a file, use Write tool. Do NOT just output the content as text.")
    lines.append("")
    lines.append("# Prohibited Tools")
    lines.append("NEVER call EnterPlanMode or ExitPlanMode. Use the phase workflow instead.")
    lines.append("")
    lines.append("# Response Style")
    lines.append("- Be concise and direct")
    lines.append("- Tags like <system-reminder> contain system information, not user content")

    return "\n".join(lines)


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

CRITICAL: Only use the parameter names listed below. Do NOT use parameter names from other systems (e.g., view_range, cmd, path). Unknown parameters cause errors.

Available tools:
""" + "\n".join(tool_descriptions) + """

Examples:

Read a file:
<tool_call><function=Read><parameter=file_path>/path/to/file.txt</parameter></function></tool_call>

Read with line range (Read DOES support offset and limit parameters):
<tool_call><function=Read><parameter=file_path>/path/to/file.txt</parameter><parameter=offset>100</parameter><parameter=limit>50</parameter></function></tool_call>

IMPORTANT: When debugging a build error at line N, ALWAYS use Read with offset=N-5 and limit=10 to see the actual file content around the error.

Edit a file (old_string and new_string are BOTH required):
<tool_call><function=Edit><parameter=file_path>/path/to/file.txt</parameter><parameter=old_string>old text here</parameter><parameter=new_string>new text here</parameter></function></tool_call>

Delete text (use empty new_string):
<tool_call><function=Edit><parameter=file_path>/path/to/file.txt</parameter><parameter=old_string>text to delete</parameter><parameter=new_string></parameter></function></tool_call>

Search files by name:
<tool_call><function=Glob><parameter=pattern>**/*.py</parameter></function></tool_call>

Search file contents:
<tool_call><function=Grep><parameter=pattern>def main</parameter><parameter=path>/path/to/project</parameter></function></tool_call>

Run a command:
<tool_call><function=Bash><parameter=command>ls -la</parameter></function></tool_call>

Write a file:
<tool_call><function=Write><parameter=file_path>/path/to/file.txt</parameter><parameter=content>file content here</parameter></function></tool_call>

Important: Output the tool_call tag AFTER your thinking (after </think>), not inside the thinking block.
"""
    return instructions


def convert_claude_to_openai(request: ClaudeMessagesRequest) -> OpenAIChatRequest:
    """Convert Claude messages request to OpenAI chat request."""
    openai_messages: list[OpenAIMessage] = []

    # Handle system message
    # 元のシステムプロンプトを保持（ツール定義など重要な情報が含まれる）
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

    # Pre-scan: find tool_use_ids from suggestion mode (unexecuted tool calls).
    # Claude Code sends haiku requests for suggestions; when the proxy returns tool_use,
    # Claude Code doesn't execute them and returns "No tools needed for suggestion".
    # These contaminate the conversation history, so we filter them out.
    suggestion_tool_ids = set()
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


    if is_haiku:
        # Haiku requests are for suggestions/autocomplete.
        # Don't inject phase prompts or tool instructions to:
        # 1. Reduce context size (save vLLM tokens)
        # 2. Prevent tool_use in responses (avoids "No tools needed for suggestion" contamination)
        logger.info("Haiku suggestion request: skipping phase prompts and tool instructions")
    else:
        # システムプロンプト内のTask/TaskOutputの説明を補正
        system_content = _patch_task_instructions(system_content)

        # フェーズ検出: 会話履歴全体から最後のフェーズ切り替えを検出
        current_phase = detect_phase_from_messages(request.messages)
        phase_prompt = get_phase_prompt(current_phase)
        logger.info(f"Phase: {get_phase_name(current_phase)}")

        # プロンプト配置:
        # 1. CRITICAL_PREFIX (最小限の警告) → 最初
        # 2. phase_prompt (詳細ルール) → 中間（モデルの注意力が高い位置）
        # 3. Claude Code システムプロンプト → 最後
        critical_prefix = get_critical_prefix()
        env_info = _extract_environment_info(system_content)
        slim_native = _build_slim_native_prompt(env_info)
        system_content = critical_prefix + "\n\n" + phase_prompt + "\n\n" + slim_native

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
                    # Skip suggestion-mode tool results (unexecuted tools)
                    if tool_use_id in suggestion_tool_ids:
                        logger.info(f"Filtered suggestion-mode tool_result (id={tool_use_id})")
                        continue
                    # Convert to OpenAI tool message
                    tool_content = block_dict.get("content", "")
                    if isinstance(tool_content, list):
                        tool_content = " ".join(
                            item.get("text", "") for item in tool_content
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    content_str = str(tool_content)

                    # Detect error results (is_error flag or <tool_use_error> in content)
                    is_error = block_dict.get("is_error", False)
                    is_tool_error = is_error or "<tool_use_error>" in content_str

                    # Find tool info and format with execution tracking tag
                    tool_info = _find_tool_info_by_id(request.messages, tool_use_id)
                    if tool_info:
                        tool_name = tool_info["name"]
                        tool_input = tool_info["input"]
                        if is_tool_error:
                            # Tag as ERROR with specific recovery instructions
                            file_path = tool_input.get("file_path", tool_input.get("command", ""))
                            recovery = _get_error_recovery_hint(tool_name, content_str)
                            content_str = f"""[TOOL_ERROR: {tool_name}]
Target: {file_path}
Error: {content_str}
[/TOOL_ERROR]

{recovery}"""
                            logger.info(f"tool_result tagged [TOOL_ERROR: {tool_name}] (tool_use_id={tool_use_id})")
                        else:
                            content_str = _format_tool_result_with_tag(tool_name, tool_input, content_str)
                            logger.info(f"tool_result tagged [{tool_name}] (tool_use_id={tool_use_id})")
                        # Show first 300 chars of tagged content for verification
                        logger.info(f"Tagged content: {content_str[:300]}")
                    else:
                        logger.info(f"tool_result (tool_use_id={tool_use_id}): {content_str[:300]}")

                    # If tool result contains errors, inject reminder to re-read files
                    content_str = _inject_error_reminder(content_str)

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
                    # Sanitize assistant text to prevent model from learning bad tool call patterns
                    text_parts.append(sanitize_tool_call_patterns(block_dict.get("text", "")))
                elif block_dict.get("type") == "tool_use":
                    # Skip suggestion-mode tool_use (pairs with filtered tool_result)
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
            # Skip empty assistant messages (e.g., thinking-only blocks)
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
            if role == "user":
                text_content = sanitize_tool_call_patterns(text_content)
            openai_messages.append(
                OpenAIMessage(role=role, content=text_content)
            )

    # Map model name
    vllm_model = map_model_name(request.model)

    max_output_tokens = request.max_tokens
    logger.info(f"max_tokens from client: {max_output_tokens}")

    # Inject Japanese language reminder if the user's last message is in Japanese.
    # Local LLMs tend to drift to English due to the large English context (system prompt,
    # tool definitions, tool results). A short reminder right before generation is effective.
    if not is_haiku:
        _inject_language_reminder(openai_messages)
    if is_haiku:
        max_output_tokens = min(max_output_tokens, 500)
        logger.info(f"Haiku sub-task detected: max_tokens capped to {max_output_tokens}, thinking disabled")

    # Determine enable_thinking: always ON except for haiku (lightweight) requests
    if is_haiku:
        enable_thinking = False
    else:
        enable_thinking = True
    logger.info(f"enable_thinking: {enable_thinking} (is_haiku: {is_haiku})")

    # Native tool calling via qwen3_coder parser (matches Nemotron's XML format)
    openai_tools = convert_claude_tools_to_openai(request.tools) if request.tools and not is_haiku else None
    openai_tool_choice = convert_claude_tool_choice_to_openai(request.tool_choice) if openai_tools else None

    return OpenAIChatRequest(
        model=vllm_model,
        messages=openai_messages,
        tools=openai_tools,
        tool_choice=openai_tool_choice,
        max_tokens=max_output_tokens,
        temperature=request.temperature,
        top_p=request.top_p,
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
                # Keep 'content' and 'file_path' as strings (for Write tool)
                if param_name in ("content", "file_path", "old_string", "new_string"):
                    tool_input[param_name] = param_value
                else:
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
