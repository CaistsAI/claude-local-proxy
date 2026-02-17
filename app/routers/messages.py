"""Messages router - Claude API compatible endpoints."""
import json
import logging
import os
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from app.models.claude import (
    ClaudeMessagesRequest,
    ClaudeMessagesResponse,
    CountTokensRequest,
    CountTokensResponse,
)
from app.services.converter import (
    build_content_block_delta_event,
    build_content_block_start_event,
    build_content_block_stop_event,
    build_message_delta_event,
    build_message_start_event,
    build_message_stop_event,
    build_thinking_block_start_event,
    build_thinking_delta_event,
    build_tool_use_block_start_event,
    build_tool_use_delta_event,
    convert_claude_to_openai,
    convert_openai_to_claude,
    generate_message_id,
    get_working_dir,
    parse_tool_calls_from_response,
)
from app.services.vllm_client import get_vllm_client

logger = logging.getLogger(__name__)


class RepetitionDetector:
    """Detect token/pattern repetition in streaming output to prevent infinite loops."""

    def __init__(self, token_threshold: int = 10, pattern_threshold: int = 5, pattern_max_len: int = 30):
        """
        Args:
            token_threshold: Trigger if the same token appears this many times consecutively.
            pattern_threshold: Trigger if a short pattern repeats this many times.
            pattern_max_len: Maximum pattern length to check for repetition.
        """
        self.recent_tokens: list[str] = []
        self.recent_text = ""
        self.token_threshold = token_threshold
        self.pattern_threshold = pattern_threshold
        self.pattern_max_len = pattern_max_len

    def check(self, text: str) -> bool:
        """Add text and return True if repetition is detected.
        Currently disabled due to false positives with markdown tables and separators.
        """
        return False


def _fill_missing_tool_params(tool_name: str, params: dict) -> tuple[str, dict]:
    """
    Fill in missing required parameters for known Claude Code tools.
    Also corrects tool name when the LLM uses the wrong one.

    Returns (corrected_tool_name, corrected_params).
    """
    # Fix misnamed tools: model calls "Task" with TaskOutput params
    if tool_name == "Task" and "task_id" in params and "prompt" not in params:
        tool_name = "TaskOutput"

    if tool_name == "Task":
        if "description" not in params and "prompt" in params:
            # Generate short description from first 5 words of prompt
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
        # Fix tmp task output paths: Claude Code converts _ to - in directory names
        fp = params.get("file_path", "")
        if fp.startswith("/tmp/claude-") and not os.path.exists(fp):
            fixed = re.sub(r'^(/tmp/claude-\d+/)(.+)', lambda m: m.group(1) + m.group(2).rsplit('/', 1)[0].replace('_', '-') + '/' + m.group(2).rsplit('/', 1)[-1] if '/' in m.group(2) else m.group(1) + m.group(2).replace('_', '-'), fp)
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
        # Ensure block is boolean
        if "block" in params and isinstance(params["block"], str):
            params["block"] = params["block"].lower() in ("true", "1", "yes")
        # Ensure timeout is integer
        if "timeout" in params and isinstance(params["timeout"], str):
            try:
                params["timeout"] = int(params["timeout"])
            except ValueError:
                params["timeout"] = 30000

    # Auto-inject cd for Bash commands
    working_dir = get_working_dir()
    if tool_name == "Bash" and working_dir and "command" in params:
        cmd = params["command"]
        if working_dir.lower() not in cmd.lower():
            params["command"] = f"cd {working_dir} && {cmd}"
            logger.info(f"Auto-injected cd: {params['command'][:200]}")

    return tool_name, params


def _check_file_path_guard(tool_name: str, params: dict) -> str | None:
    """Check if file_path is within working directory.
    Relative paths are always allowed (they resolve within working_dir).
    Only blocks absolute paths pointing outside working_dir.
    Returns error message if blocked, None if OK."""
    working_dir = get_working_dir()
    if not working_dir:
        return None
    if tool_name not in ("Write", "Edit"):
        return None
    fp = params.get("file_path", "")
    if not fp:
        return None
    # Relative paths are OK (resolved by Claude Code within working_dir)
    if not fp.startswith("/"):
        return None
    # Absolute paths must be within working_dir
    if fp.lower().startswith(working_dir.lower()):
        return None
    logger.warning(f"Path guard BLOCKED: {tool_name} {fp} is outside {working_dir}")
    return f"Error: file_path '{fp}' is outside working directory '{working_dir}'."


router = APIRouter()


@router.post("/messages")
async def create_message(request: Request):
    """
    Create a message (Claude API compatible).

    Supports both streaming and non-streaming modes.
    """
    try:
        # Parse request body
        body = await request.json()
        claude_request = ClaudeMessagesRequest(**body)

        logger.info(f"Received request for model: {claude_request.model}")

        # Convert to OpenAI format
        openai_request = convert_claude_to_openai(claude_request)

        client = get_vllm_client()

        if claude_request.stream:
            return EventSourceResponse(
                stream_response(claude_request, openai_request, client),
                media_type="text/event-stream",
            )
        else:
            return await non_streaming_response(claude_request, openai_request, client)

    except Exception as e:
        logger.error(f"Error processing request: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


async def non_streaming_response(
    claude_request: ClaudeMessagesRequest,
    openai_request,
    client,
) -> JSONResponse:
    """Handle non-streaming response."""
    try:
        openai_response = await client.chat_completion(openai_request)
        claude_response = convert_openai_to_claude(
            openai_response,
            claude_request.model,
        )
        return JSONResponse(content=claude_response.model_dump())
    except Exception as e:
        logger.error(f"Non-streaming request failed: {e}")
        raise HTTPException(status_code=502, detail=f"Backend error: {str(e)}")


async def stream_response(
    claude_request: ClaudeMessagesRequest,
    openai_request,
    client,
):
    """
    Stream response in Claude SSE format.

    Simple approach: buffer all text after </think>, parse tool calls at the end.
    Tool calls via OpenAI native format are handled in real-time.
    """
    import uuid

    message_id = generate_message_id()
    input_tokens = 0
    output_tokens = 0
    start_time = time.time()
    first_token_time = None

    # Track content blocks and state
    current_block_index = 0
    thinking_content = ""
    thinking_block_started = False
    thinking_ended = False
    think_buffer = ""
    thinking_token_count = 0

    # Text buffer for detecting tool call tags (lookahead buffer)
    text_buffer = ""
    # Whether we've started a text content block for incremental streaming
    text_block_started = False

    # OpenAI native tool_calls
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None

    # Possible tool call tag prefixes for lookahead detection
    TOOL_TAG_PREFIXES = ("<tool_call>", "<function=")
    TOOL_TAG_MAX_LEN = len("<tool_call>")  # longest prefix to buffer

    # Haiku requests are for suggestions/autocomplete - don't parse tool calls
    is_haiku = "haiku" in claude_request.model.lower()
    if is_haiku:
        TOOL_TAG_PREFIXES = ()  # Disable tool call detection for suggestion mode

    # Repetition detection
    repetition_detector = RepetitionDetector()
    repetition_detected = False

    try:
        # 1. message_start
        event_data = build_message_start_event(message_id, claude_request.model)
        yield {"event": "message_start", "data": json.dumps(event_data)}

        # Stream from vLLM
        async for chunk in client.chat_completion_stream(openai_request):
            if first_token_time is None:
                first_token_time = time.time()
                ttft = first_token_time - start_time
                logger.info(f"TTFT: {ttft:.3f}s")

            if "choices" in chunk and chunk["choices"]:
                choice = chunk["choices"][0]
                delta = choice.get("delta", {})

                # Handle reasoning_content from vLLM reasoning parser
                reasoning_content = delta.get("reasoning_content", "")
                if reasoning_content:
                    output_tokens += 1
                    thinking_token_count += 1

                    # Check for repetition in reasoning
                    if repetition_detector.check(reasoning_content):
                        logger.warning(
                            f"Repetition detected in reasoning at token {thinking_token_count}. "
                            f"Last tokens: {repr(reasoning_content)}"
                        )
                        if thinking_block_started:
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1
                        thinking_ended = True
                        repetition_detected = True
                        break

                    if not thinking_block_started:
                        event_data = build_thinking_block_start_event(index=current_block_index)
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        thinking_block_started = True
                    thinking_content += reasoning_content
                    think_buffer += reasoning_content
                    event_data = build_thinking_delta_event(reasoning_content, index=current_block_index)
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    continue

                content = delta.get("content", "")
                if content:
                    output_tokens += 1

                    # Phase 1: Thinking phase (before </think>)
                    # Also handles partial reasoning parser case where
                    # reasoning_content captured only the first few tokens
                    # and the rest of thinking arrives via content.
                    if not thinking_ended:
                        think_buffer += content
                        thinking_token_count += 1

                        if "</think>" in think_buffer:
                            parts = think_buffer.split("</think>", 1)
                            thinking_part = parts[0]
                            text_part = parts[1] if len(parts) > 1 else ""

                            # Emit any remaining thinking
                            if not thinking_block_started:
                                event_data = build_thinking_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                thinking_block_started = True

                            already_emitted = len(thinking_content)
                            new_thinking = thinking_part[already_emitted:]
                            if new_thinking:
                                thinking_content += new_thinking
                                event_data = build_thinking_delta_event(new_thinking, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                            # Close thinking block
                            if thinking_block_started:
                                event_data = build_content_block_stop_event(index=current_block_index)
                                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                                current_block_index += 1

                            thinking_ended = True
                            think_buffer = ""
                            text_buffer = text_part
                        else:
                            # Still in thinking, stream it
                            if not thinking_block_started:
                                event_data = build_thinking_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                thinking_block_started = True
                            thinking_content += content
                            event_data = build_thinking_delta_event(content, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                    # Phase 2: After thinking - incremental streaming with tool call detection
                    else:
                        # Check for repetition in text output
                        if repetition_detector.check(content):
                            logger.warning(
                                f"Repetition detected in text output at token {output_tokens}. "
                                f"Last token: {repr(content)}"
                            )
                            repetition_detected = True
                            break

                        text_buffer += content

                        # Try to flush safe text from buffer
                        while text_buffer:
                            # Check if buffer might be the start of a tool call tag
                            might_be_tag = False
                            for prefix in TOOL_TAG_PREFIXES:
                                # If buffer is a prefix of a tag, wait for more data
                                if prefix.startswith(text_buffer) and len(text_buffer) < len(prefix):
                                    might_be_tag = True
                                    break
                                # If buffer contains a complete tag start, stop flushing
                                if prefix in text_buffer:
                                    # Flush text before the tag
                                    tag_pos = text_buffer.find(prefix)
                                    if tag_pos > 0:
                                        flush_text = text_buffer[:tag_pos]
                                        text_buffer = text_buffer[tag_pos:]
                                        if not text_block_started:
                                            event_data = build_content_block_start_event(index=current_block_index)
                                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                            text_block_started = True
                                        event_data = build_content_block_delta_event(flush_text, index=current_block_index)
                                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                                    # Buffer now starts with a tool tag - hold it for end-of-stream parsing
                                    might_be_tag = True
                                    break

                            if might_be_tag:
                                break

                            # Buffer doesn't look like a tag start - check for '<' that could begin one
                            lt_pos = text_buffer.find("<")
                            if lt_pos < 0:
                                # No '<' at all - safe to flush entire buffer
                                flush_text = text_buffer
                                text_buffer = ""
                            elif lt_pos > 0:
                                # Flush up to the '<'
                                flush_text = text_buffer[:lt_pos]
                                text_buffer = text_buffer[lt_pos:]
                            else:
                                # Starts with '<' but not a known prefix - flush just the '<'
                                flush_text = "<"
                                text_buffer = text_buffer[1:]

                            if flush_text:
                                if not text_block_started:
                                    event_data = build_content_block_start_event(index=current_block_index)
                                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                    text_block_started = True
                                event_data = build_content_block_delta_event(flush_text, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                # Handle OpenAI native tool_calls (skip for suggestion mode)
                # Buffer only - emit after stream completes (to apply auto-cd / path guard)
                tool_calls_delta = delta.get("tool_calls", []) if not is_haiku else []
                for tc_delta in tool_calls_delta:
                    tc_index = tc_delta.get("index", 0)
                    if tc_index not in tool_calls:
                        # Close open text block before tool_use blocks
                        if text_block_started:
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1
                            text_block_started = False
                        tool_id = tc_delta.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                        tool_calls[tc_index] = {"id": tool_id, "name": "", "arguments": ""}

                    tc_data = tool_calls[tc_index]
                    function_delta = tc_delta.get("function", {})
                    if "name" in function_delta:
                        tc_data["name"] = function_delta["name"]
                    if "arguments" in function_delta:
                        tc_data["arguments"] += function_delta["arguments"]

                fr = choice.get("finish_reason")
                if fr:
                    finish_reason = fr

            if "usage" in chunk:
                usage = chunk["usage"]
                # Inflate input_tokens to trigger Claude Code's compacting earlier.
                # Local 3B models degrade at large contexts; Claude Code thinks
                # it's talking to a 200K model and won't compact otherwise.
                input_tokens = usage.get("prompt_tokens", input_tokens) * 2
                output_tokens = usage.get("completion_tokens", output_tokens)

        # If repetition was detected, close open blocks and end
        if repetition_detected:
            if text_block_started:
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
            elif current_block_index == 0:
                # No content emitted yet - emit empty text block
                event_data = build_content_block_start_event(index=0)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=0)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1

            event_data = build_message_delta_event(
                stop_reason="end_turn",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
            yield {"event": "message_delta", "data": json.dumps(event_data)}
            yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}

            total_time = time.time() - start_time
            logger.warning(
                f"Stream terminated due to repetition: {output_tokens} tokens in {total_time:.2f}s"
            )
            return

        # Finalize: close any open blocks
        if thinking_block_started and not thinking_ended:
            event_data = build_content_block_stop_event(index=current_block_index)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1

        # Emit buffered OpenAI native tool_calls with transforms (auto-cd, path guard)
        streamed_tools = []
        for tc_index in sorted(tool_calls):
            tc_data = tool_calls[tc_index]
            tool_name = tc_data["name"]
            tool_id = tc_data["id"]
            try:
                params = json.loads(tc_data["arguments"]) if tc_data["arguments"] else {}
            except json.JSONDecodeError:
                params = {}

            # Apply auto-cd and param fixes
            tool_name, params = _fill_missing_tool_params(tool_name, params)

            # Path guard: block Write/Edit outside working directory
            path_error = _check_file_path_guard(tool_name, params)
            if path_error:
                logger.warning(f"Path guard blocked (native): {tool_name}")
                event_data = build_content_block_start_event(index=current_block_index)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_delta_event(path_error, index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
                continue

            logger.info(f"Native tool call: {tool_name}({params})")
            streamed_tools.append({"name": tool_name})

            event_data = build_tool_use_block_start_event(
                index=current_block_index, tool_id=tool_id, tool_name=tool_name,
            )
            yield {"event": "content_block_start", "data": json.dumps(event_data)}
            event_data = build_tool_use_delta_event(
                index=current_block_index, partial_json=json.dumps(params),
            )
            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
            event_data = build_content_block_stop_event(index=current_block_index)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1

        # Parse any remaining text_buffer for tool calls
        logger.info(f"remaining text_buffer ({len(text_buffer)} chars): {repr(text_buffer[:500])}")
        if text_buffer.strip():
            if is_haiku:
                # For suggestion mode, emit remaining text as-is (no tool parsing)
                if not text_block_started:
                    event_data = build_content_block_start_event(index=current_block_index)
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    text_block_started = True
                event_data = build_content_block_delta_event(text_buffer, index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
                text_block_started = False
            else:
                # Close the text block before emitting tool calls
                if text_block_started:
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
                    text_block_started = False

                # Extract tool calls from remaining buffer
                remaining = text_buffer
                while True:
                    # Find tool call start
                    tool_start = -1
                    if "<tool_call>" in remaining:
                        tool_start = remaining.find("<tool_call>")
                    elif "<function=" in remaining:
                        tool_start = remaining.find("<function=")

                    if tool_start < 0:
                        break

                    # Emit text before tool call
                    pre_text = remaining[:tool_start].strip()
                    if pre_text:
                        pre_text = re.sub(r'</?\s*think\s*>', '', pre_text).strip()
                        if pre_text:
                            event_data = build_content_block_start_event(index=current_block_index)
                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                            event_data = build_content_block_delta_event(pre_text, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1

                    # Find tool call end
                    if remaining[tool_start:].startswith("<tool_call>"):
                        end_marker = "</tool_call>"
                        search_start = tool_start + len("<tool_call>")
                    else:
                        end_marker = "</function>"
                        search_start = tool_start

                    end_idx = remaining.find(end_marker, search_start)
                    if end_idx < 0:
                        break  # Incomplete tool call

                    tool_text = remaining[tool_start:end_idx + len(end_marker)]

                    # Parse tool name and params
                    name_match = re.search(r'<function=(\w+)>', tool_text)
                    if name_match:
                        tool_name = name_match.group(1)
                        tool_id = f"toolu_{uuid.uuid4().hex[:24]}"

                        # Parse parameters
                        params = {}
                        for match in re.finditer(r'<parameter=(\w+)>\s*(.*?)\s*</parameter>', tool_text, re.DOTALL):
                            param_name = match.group(1)
                            param_value = match.group(2).strip()
                            if param_value == "True":
                                params[param_name] = True
                            elif param_value == "False":
                                params[param_name] = False
                            elif param_value == "None":
                                params[param_name] = None
                            else:
                                # Keep 'content' and 'file_path' as strings (for Write/Edit tools)
                                if param_name in ("content", "file_path", "old_string", "new_string"):
                                    params[param_name] = param_value
                                else:
                                    try:
                                        params[param_name] = json.loads(param_value)
                                    except json.JSONDecodeError:
                                        params[param_name] = param_value

                        tool_name, params = _fill_missing_tool_params(tool_name, params)

                        # Path guard: block Write/Edit outside working directory
                        path_error = _check_file_path_guard(tool_name, params)
                        if path_error:
                            logger.warning(f"Path guard blocked: {tool_name}")
                            event_data = build_content_block_start_event(index=current_block_index)
                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                            event_data = build_content_block_delta_event(path_error, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1
                            remaining = remaining[end_idx + len(end_marker):]
                            if end_marker == "</function>":
                                remaining = re.sub(r'^\s*</tool_call>', '', remaining)
                            continue

                        logger.info(f"Tool call: {tool_name}({params})")

                        event_data = build_tool_use_block_start_event(
                            index=current_block_index, tool_id=tool_id, tool_name=tool_name,
                        )
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        event_data = build_tool_use_delta_event(
                            index=current_block_index, partial_json=json.dumps(params),
                        )
                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        event_data = build_content_block_stop_event(index=current_block_index)
                        yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                        current_block_index += 1
                        streamed_tools.append({"name": tool_name})

                    remaining = remaining[end_idx + len(end_marker):]
                    if end_marker == "</function>":
                        remaining = re.sub(r'^\s*</tool_call>', '', remaining)

                # Emit remaining text after all tool calls
                final_text = remaining.strip()
                final_text = re.sub(r'</?(?:tool_call|function|parameter|think)[^>]*>', '', final_text).strip()
                if final_text:
                    event_data = build_content_block_start_event(index=current_block_index)
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    event_data = build_content_block_delta_event(final_text, index=current_block_index)
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
        else:
            # No tool calls in buffer - just close the text block
            if text_block_started:
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
                text_block_started = False

        # If only thinking was emitted (no text or tool_use), retry with thinking disabled
        has_text_or_tool = text_block_started or streamed_tools or tool_calls
        if not has_text_or_tool and thinking_block_started:
            logger.warning(
                f"Response had only thinking ({thinking_token_count} tokens), no text/tool output. "
                f"Retrying with enable_thinking=False."
            )

            # Retry with thinking disabled - buffer all content then parse for tool calls
            retry_request = openai_request.model_copy(
                update={"chat_template_kwargs": {"enable_thinking": False}}
            )
            retry_buffer = ""
            retry_native_tool_calls: dict[int, dict] = {}
            try:
                async for retry_chunk in client.chat_completion_stream(retry_request):
                    if "choices" in retry_chunk and retry_chunk["choices"]:
                        retry_delta = retry_chunk["choices"][0].get("delta", {})
                        retry_content = retry_delta.get("content", "")
                        if retry_content:
                            retry_buffer += retry_content
                        # Accumulate native tool_calls
                        for tc_delta in retry_delta.get("tool_calls", []):
                            tc_idx = tc_delta.get("index", 0)
                            if tc_idx not in retry_native_tool_calls:
                                tc_id = tc_delta.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                                retry_native_tool_calls[tc_idx] = {"id": tc_id, "name": "", "arguments": ""}
                            tc_data = retry_native_tool_calls[tc_idx]
                            func_delta = tc_delta.get("function", {})
                            if "name" in func_delta:
                                tc_data["name"] = func_delta["name"]
                            if "arguments" in func_delta:
                                tc_data["arguments"] += func_delta["arguments"]
            except Exception as e:
                logger.error(f"Retry failed: {e}")

            # Strip any <think> tags from retry output
            retry_buffer = re.sub(r'<think>.*?</think>', '', retry_buffer, flags=re.DOTALL).strip()

            if retry_native_tool_calls:
                # Native tool_calls found - emit them directly
                logger.info(f"Retry produced {len(retry_native_tool_calls)} native tool call(s).")
                # Emit any text content first, but strip JSON noise that duplicates tool call params.
                # The model often outputs tool call parameters as both text AND native tool_call,
                # causing duplicate display (e.g., AskUserQuestion JSON + selection UI).
                if retry_buffer:
                    brace_idx = retry_buffer.find('{')
                    if brace_idx >= 0:
                        cleaned = retry_buffer[:brace_idx]
                        # Also strip markdown code block markers that precede JSON
                        cleaned = re.sub(r'```(?:json)?\s*$', '', cleaned)
                        retry_buffer = cleaned.strip()
                        logger.info(f"Stripped JSON noise from retry text, remaining: {len(retry_buffer)} chars")
                if retry_buffer:
                    event_data = build_content_block_start_event(index=current_block_index)
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    event_data = build_content_block_delta_event(retry_buffer, index=current_block_index)
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
                # Emit each tool call with transforms (auto-cd, path guard)
                for tc_idx in sorted(retry_native_tool_calls):
                    tc_data = retry_native_tool_calls[tc_idx]
                    tool_name = tc_data["name"]
                    tool_id = tc_data["id"]
                    try:
                        params = json.loads(tc_data["arguments"]) if tc_data["arguments"] else {}
                    except json.JSONDecodeError:
                        params = {}

                    tool_name, params = _fill_missing_tool_params(tool_name, params)

                    path_error = _check_file_path_guard(tool_name, params)
                    if path_error:
                        logger.warning(f"Path guard blocked (retry native): {tool_name}")
                        event_data = build_content_block_start_event(index=current_block_index)
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        event_data = build_content_block_delta_event(path_error, index=current_block_index)
                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        event_data = build_content_block_stop_event(index=current_block_index)
                        yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                        current_block_index += 1
                        continue

                    logger.info(f"Retry native tool call: {tool_name}({params})")
                    event_data = build_tool_use_block_start_event(
                        index=current_block_index, tool_id=tool_id, tool_name=tool_name,
                    )
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    event_data = build_tool_use_delta_event(
                        index=current_block_index, partial_json=json.dumps(params),
                    )
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
                    streamed_tools.append({"name": tool_name})
                logger.info("Retry with thinking disabled succeeded (native tool_calls).")
            elif retry_buffer:
                logger.info(f"Retry produced {len(retry_buffer)} chars. Parsing for tool calls.")
                # Reuse text_buffer and let the existing tool call parsing handle it
                text_buffer = retry_buffer
                # Re-run tool call parsing on retry buffer
                remaining = text_buffer
                has_tool = "<tool_call>" in remaining or "<function=" in remaining
                if has_tool:
                    while True:
                        tool_start = -1
                        if "<tool_call>" in remaining:
                            tool_start = remaining.find("<tool_call>")
                        elif "<function=" in remaining:
                            tool_start = remaining.find("<function=")
                        if tool_start < 0:
                            break
                        pre_text = remaining[:tool_start].strip()
                        if pre_text:
                            pre_text = re.sub(r'</?\s*think\s*>', '', pre_text).strip()
                            if pre_text:
                                event_data = build_content_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                event_data = build_content_block_delta_event(pre_text, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                                event_data = build_content_block_stop_event(index=current_block_index)
                                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                                current_block_index += 1
                        if remaining[tool_start:].startswith("<tool_call>"):
                            end_marker = "</tool_call>"
                            search_start = tool_start + len("<tool_call>")
                        else:
                            end_marker = "</function>"
                            search_start = tool_start
                        end_idx = remaining.find(end_marker, search_start)
                        if end_idx < 0:
                            break
                        tool_text = remaining[tool_start:end_idx + len(end_marker)]
                        name_match = re.search(r'<function=(\w+)>', tool_text)
                        if name_match:
                            tool_name = name_match.group(1)
                            tool_id = f"toolu_{uuid.uuid4().hex[:24]}"
                            params = {}
                            for match in re.finditer(r'<parameter=(\w+)>\s*(.*?)\s*</parameter>', tool_text, re.DOTALL):
                                param_name = match.group(1)
                                param_value = match.group(2).strip()
                                if param_value == "True":
                                    params[param_name] = True
                                elif param_value == "False":
                                    params[param_name] = False
                                elif param_value == "None":
                                    params[param_name] = None
                                elif param_name in ("content", "file_path", "old_string", "new_string"):
                                    params[param_name] = param_value
                                else:
                                    try:
                                        params[param_name] = json.loads(param_value)
                                    except json.JSONDecodeError:
                                        params[param_name] = param_value
                            tool_name, params = _fill_missing_tool_params(tool_name, params)

                            # Path guard: block Write/Edit outside working directory
                            path_error = _check_file_path_guard(tool_name, params)
                            if path_error:
                                logger.warning(f"Path guard blocked (retry): {tool_name}")
                                event_data = build_content_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                event_data = build_content_block_delta_event(path_error, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                                event_data = build_content_block_stop_event(index=current_block_index)
                                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                                current_block_index += 1
                                remaining = remaining[end_idx + len(end_marker):]
                                if end_marker == "</function>":
                                    remaining = re.sub(r'^\s*</tool_call>', '', remaining)
                                continue

                            logger.info(f"Retry tool call: {tool_name}({params})")
                            event_data = build_tool_use_block_start_event(
                                index=current_block_index, tool_id=tool_id, tool_name=tool_name,
                            )
                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                            event_data = build_tool_use_delta_event(
                                index=current_block_index, partial_json=json.dumps(params),
                            )
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1
                            streamed_tools.append({"name": tool_name})
                        remaining = remaining[end_idx + len(end_marker):]
                        if end_marker == "</function>":
                            remaining = re.sub(r'^\s*</tool_call>', '', remaining)
                    # Emit remaining text after tool calls
                    final_text = remaining.strip()
                    final_text = re.sub(r'</?(?:tool_call|function|parameter|think)[^>]*>', '', final_text).strip()
                    if final_text:
                        event_data = build_content_block_start_event(index=current_block_index)
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        event_data = build_content_block_delta_event(final_text, index=current_block_index)
                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        event_data = build_content_block_stop_event(index=current_block_index)
                        yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                        current_block_index += 1
                else:
                    # No tool calls - emit as text
                    event_data = build_content_block_start_event(index=current_block_index)
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    event_data = build_content_block_delta_event(retry_buffer, index=current_block_index)
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
                logger.info("Retry with thinking disabled succeeded.")
            else:
                # Retry also failed - emit empty text block as last resort
                logger.warning("Retry with thinking disabled also produced no content. Emitting empty text block.")
                event_data = build_content_block_start_event(index=current_block_index)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_delta_event("", index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1

        # If no content was emitted at all, emit empty text block
        if current_block_index == 0:
            event_data = build_content_block_start_event(index=0)
            yield {"event": "content_block_start", "data": json.dumps(event_data)}
            event_data = build_content_block_stop_event(index=0)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1

        # Determine stop reason
        stop_reason = "end_turn"
        if finish_reason == "tool_calls" or tool_calls or streamed_tools:
            stop_reason = "tool_use"
        elif finish_reason == "length":
            stop_reason = "max_tokens"

        event_data = build_message_delta_event(
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        yield {"event": "message_delta", "data": json.dumps(event_data)}
        yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}

        total_time = time.time() - start_time
        tokens_per_sec = output_tokens / total_time if total_time > 0 else 0
        logger.info(f"Stream complete: {output_tokens} tokens in {total_time:.2f}s ({tokens_per_sec:.1f} tok/s)")

    except Exception as e:
        logger.error(f"Streaming error: {e}", exc_info=True)
        yield {"event": "content_block_start", "data": json.dumps(build_content_block_start_event(index=0))}
        yield {"event": "content_block_delta", "data": json.dumps(build_content_block_delta_event(f"[Error: {str(e)}]", index=0))}
        yield {"event": "content_block_stop", "data": json.dumps(build_content_block_stop_event(index=0))}
        yield {"event": "message_delta", "data": json.dumps(build_message_delta_event(stop_reason="end_turn"))}
        yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}


@router.post("/messages/count_tokens")
async def count_tokens(request: Request):
    """
    Count tokens for a message (Claude API compatible).

    Uses tiktoken for approximate token counting.
    """
    try:
        body = await request.json()
        count_request = CountTokensRequest(**body)

        # Count tokens using simple approximation
        total_text = ""

        # Add system prompt
        if count_request.system:
            if isinstance(count_request.system, str):
                total_text += count_request.system
            elif isinstance(count_request.system, list):
                for item in count_request.system:
                    if item.get("type") == "text":
                        total_text += item.get("text", "")

        # Add messages
        for msg in count_request.messages:
            if isinstance(msg, dict):
                content = msg.get("content", "")
            else:
                content = msg.content

            if isinstance(content, str):
                total_text += content
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        total_text += block.get("text", "")
                    elif hasattr(block, "type") and block.type == "text":
                        total_text += block.text

        # Add tools
        if count_request.tools:
            for tool in count_request.tools:
                if isinstance(tool, dict):
                    total_text += tool.get("name", "")
                    total_text += tool.get("description", "")
                else:
                    total_text += tool.name
                    total_text += tool.description

        # Approximate token count (roughly 4 chars per token)
        try:
            import tiktoken
            encoding = tiktoken.get_encoding("cl100k_base")
            token_count = len(encoding.encode(total_text))
        except ImportError:
            token_count = len(total_text) // 4

        # Inflate to match streaming input_tokens inflation (x2)
        response = CountTokensResponse(input_tokens=token_count * 2)
        return JSONResponse(content=response.model_dump())

    except Exception as e:
        logger.error(f"Error counting tokens: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
