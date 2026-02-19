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
)
from app.config import get_settings
from app.models.openai import OpenAIMessage
from app.prompts.phase_prompts import (
    detect_phase_from_messages,
    get_completion_markers,
    get_verification_prompt,
)
from app.services.vllm_client import get_vllm_client

logger = logging.getLogger(__name__)


class RepetitionDetector:
    """Detect token/pattern repetition in streaming output to prevent infinite loops."""

    def __init__(self, token_threshold: int = 10, pattern_threshold: int = 5, pattern_max_len: int = 30):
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
        if "block" in params and isinstance(params["block"], str):
            params["block"] = params["block"].lower() in ("true", "1", "yes")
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
    if not fp.startswith("/"):
        return None
    if fp.lower().startswith(working_dir.lower()):
        return None
    logger.warning(f"Path guard BLOCKED: {tool_name} {fp} is outside {working_dir}")
    return f"Error: file_path '{fp}' is outside working directory '{working_dir}'."


def _emit_tool_call_events(tool_name, tool_id, params, current_block_index):
    """Helper to build tool_use SSE events for a single tool call."""
    events = []
    events.append(("content_block_start", build_tool_use_block_start_event(
        index=current_block_index, tool_id=tool_id, tool_name=tool_name,
    )))
    events.append(("content_block_delta", build_tool_use_delta_event(
        index=current_block_index, partial_json=json.dumps(params),
    )))
    events.append(("content_block_stop", build_content_block_stop_event(index=current_block_index)))
    return events


router = APIRouter()


@router.post("/messages")
async def create_message(request: Request):
    """
    Create a message (Claude API compatible).

    Supports both streaming and non-streaming modes.
    """
    try:
        body = await request.json()
        claude_request = ClaudeMessagesRequest(**body)

        logger.info(f"Received request for model: {claude_request.model}")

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

    Text content is streamed directly. Tool calls arrive via OpenAI native
    tool_calls in the delta and are emitted after the stream completes
    (to apply auto-cd / path guard transforms).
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

    # Whether we've started a text content block for incremental streaming
    text_block_started = False

    # Accumulate full text for completion detection
    full_text = ""

    # OpenAI native tool_calls
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None

    is_haiku = "haiku" in claude_request.model.lower()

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
                    if not thinking_ended:
                        think_buffer += content
                        thinking_token_count += 1

                        if "</think>" in think_buffer:
                            parts = think_buffer.split("</think>", 1)
                            thinking_part = parts[0]
                            text_part = parts[1] if len(parts) > 1 else ""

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

                            if thinking_block_started:
                                event_data = build_content_block_stop_event(index=current_block_index)
                                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                                current_block_index += 1

                            thinking_ended = True
                            think_buffer = ""

                            # Emit any text that came after </think> in the same chunk
                            if text_part.strip():
                                full_text += text_part
                                if not text_block_started:
                                    event_data = build_content_block_start_event(index=current_block_index)
                                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                    text_block_started = True
                                event_data = build_content_block_delta_event(text_part, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        else:
                            # Still in thinking, stream it
                            if not thinking_block_started:
                                event_data = build_thinking_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                thinking_block_started = True
                            thinking_content += content
                            event_data = build_thinking_delta_event(content, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                    # Phase 2: After thinking - stream text directly
                    else:
                        if repetition_detector.check(content):
                            logger.warning(
                                f"Repetition detected in text output at token {output_tokens}. "
                                f"Last token: {repr(content)}"
                            )
                            repetition_detected = True
                            break

                        full_text += content
                        if not text_block_started:
                            event_data = build_content_block_start_event(index=current_block_index)
                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                            text_block_started = True
                        event_data = build_content_block_delta_event(content, index=current_block_index)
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
                input_tokens = usage.get("prompt_tokens", input_tokens) * 2
                output_tokens = usage.get("completion_tokens", output_tokens)

        # If repetition was detected, close open blocks and end
        if repetition_detected:
            if text_block_started:
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
            elif current_block_index == 0:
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

        # Close open text block before emitting tool calls
        if text_block_started:
            event_data = build_content_block_stop_event(index=current_block_index)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1
            text_block_started = False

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

            tool_name, params = _fill_missing_tool_params(tool_name, params)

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
                continue

            logger.info(f"Tool call: {tool_name}({params})")
            streamed_tools.append({"name": tool_name})

            for event_name, event_data in _emit_tool_call_events(tool_name, tool_id, params, current_block_index):
                yield {"event": event_name, "data": json.dumps(event_data)}
            current_block_index += 1

        # If only thinking was emitted (no text or tool_use), retry with thinking disabled
        has_text_or_tool = text_block_started or streamed_tools or tool_calls
        if not has_text_or_tool and thinking_block_started:
            logger.warning(
                f"Response had only thinking ({thinking_token_count} tokens), no text/tool output. "
                f"Retrying with enable_thinking=False."
            )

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
                logger.info(f"Retry produced {len(retry_native_tool_calls)} native tool call(s).")
                # Emit text content first, stripping JSON noise that duplicates tool call params
                if retry_buffer:
                    brace_idx = retry_buffer.find('{')
                    if brace_idx >= 0:
                        cleaned = retry_buffer[:brace_idx]
                        cleaned = re.sub(r'```(?:json)?\s*$', '', cleaned)
                        retry_buffer = cleaned.strip()
                if retry_buffer:
                    event_data = build_content_block_start_event(index=current_block_index)
                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                    event_data = build_content_block_delta_event(retry_buffer, index=current_block_index)
                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    event_data = build_content_block_stop_event(index=current_block_index)
                    yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                    current_block_index += 1
                # Emit each tool call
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
                        logger.warning(f"Path guard blocked (retry): {tool_name}")
                        event_data = build_content_block_start_event(index=current_block_index)
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        event_data = build_content_block_delta_event(path_error, index=current_block_index)
                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        event_data = build_content_block_stop_event(index=current_block_index)
                        yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                        current_block_index += 1
                        continue

                    logger.info(f"Retry tool call: {tool_name}({params})")
                    for event_name, event_data in _emit_tool_call_events(tool_name, tool_id, params, current_block_index):
                        yield {"event": event_name, "data": json.dumps(event_data)}
                    current_block_index += 1
                    streamed_tools.append({"name": tool_name})
                logger.info("Retry with thinking disabled succeeded (native tool_calls).")
            elif retry_buffer:
                logger.info(f"Retry produced {len(retry_buffer)} chars of text.")
                event_data = build_content_block_start_event(index=current_block_index)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_delta_event(retry_buffer, index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
                logger.info("Retry with thinking disabled succeeded.")
            else:
                logger.warning("Retry with thinking disabled also produced no content. Emitting empty text block.")
                event_data = build_content_block_start_event(index=current_block_index)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_delta_event("", index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1

        # Phase completion verification (generic)
        # When model declares completion with text-only (no tool calls),
        # retry with verification prompt to force actual checking
        # (only active when phase prompts are enabled, i.e. not passthrough mode)
        if not (tool_calls or streamed_tools) and not get_settings().passthrough_system_prompt:
            current_phase = detect_phase_from_messages(claude_request.messages)
            markers = get_completion_markers(current_phase)
            verification_prompt_text = get_verification_prompt(current_phase)
            if markers and verification_prompt_text:
                is_completion = any(marker in full_text for marker in markers)
                if is_completion:
                    logger.warning(
                        f"{current_phase} phase completion declared without tool calls. "
                        "Triggering verification retry."
                    )
                    # Build verification request:
                    # original messages + assistant's completion + user verification prompt
                    verification_messages = list(openai_request.messages)
                    verification_messages.append(
                        OpenAIMessage(role="assistant", content=full_text)
                    )
                    verification_messages.append(
                        OpenAIMessage(role="user", content=verification_prompt_text)
                    )
                    verification_request = openai_request.model_copy(
                        update={"messages": verification_messages}
                    )

                    # Stream verification response (same pattern as thinking-only retry)
                    verify_buffer = ""
                    verify_native_tool_calls: dict[int, dict] = {}
                    try:
                        async for v_chunk in client.chat_completion_stream(verification_request):
                            if "choices" in v_chunk and v_chunk["choices"]:
                                v_delta = v_chunk["choices"][0].get("delta", {})
                                v_content = v_delta.get("content", "")
                                if v_content:
                                    # Strip thinking tags from verification output
                                    verify_buffer += v_content
                                for tc_delta in v_delta.get("tool_calls", []):
                                    tc_idx = tc_delta.get("index", 0)
                                    if tc_idx not in verify_native_tool_calls:
                                        tc_id = tc_delta.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                                        verify_native_tool_calls[tc_idx] = {"id": tc_id, "name": "", "arguments": ""}
                                    tc_data = verify_native_tool_calls[tc_idx]
                                    func_delta = tc_delta.get("function", {})
                                    if "name" in func_delta:
                                        tc_data["name"] = func_delta["name"]
                                    if "arguments" in func_delta:
                                        tc_data["arguments"] += func_delta["arguments"]
                    except Exception as e:
                        logger.error(f"Verification retry failed: {e}")

                    # Strip <think> tags from verification output
                    verify_buffer = re.sub(r'<think>.*?</think>', '', verify_buffer, flags=re.DOTALL).strip()

                    # Emit verification text content
                    if verify_buffer:
                        event_data = build_content_block_start_event(index=current_block_index)
                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                        event_data = build_content_block_delta_event(verify_buffer, index=current_block_index)
                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                        event_data = build_content_block_stop_event(index=current_block_index)
                        yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                        current_block_index += 1

                    # Emit verification tool calls
                    for tc_idx in sorted(verify_native_tool_calls):
                        tc_data = verify_native_tool_calls[tc_idx]
                        tool_name = tc_data["name"]
                        tool_id = tc_data["id"]
                        try:
                            params = json.loads(tc_data["arguments"]) if tc_data["arguments"] else {}
                        except json.JSONDecodeError:
                            params = {}

                        tool_name, params = _fill_missing_tool_params(tool_name, params)

                        path_error = _check_file_path_guard(tool_name, params)
                        if path_error:
                            logger.warning(f"Path guard blocked (verification): {tool_name}")
                            event_data = build_content_block_start_event(index=current_block_index)
                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                            event_data = build_content_block_delta_event(path_error, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                            event_data = build_content_block_stop_event(index=current_block_index)
                            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                            current_block_index += 1
                            continue

                        logger.info(f"Verification tool call: {tool_name}({params})")
                        for event_name, event_data in _emit_tool_call_events(tool_name, tool_id, params, current_block_index):
                            yield {"event": event_name, "data": json.dumps(event_data)}
                        current_block_index += 1
                        streamed_tools.append({"name": tool_name})

                    if verify_native_tool_calls:
                        logger.info(f"Verification retry produced {len(verify_native_tool_calls)} tool call(s).")
                    elif verify_buffer:
                        logger.info(f"Verification retry produced {len(verify_buffer)} chars of text.")
                    else:
                        logger.warning("Verification retry produced no output.")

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

        total_text = ""

        if count_request.system:
            if isinstance(count_request.system, str):
                total_text += count_request.system
            elif isinstance(count_request.system, list):
                for item in count_request.system:
                    if item.get("type") == "text":
                        total_text += item.get("text", "")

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

        if count_request.tools:
            for tool in count_request.tools:
                if isinstance(tool, dict):
                    total_text += tool.get("name", "")
                    total_text += tool.get("description", "")
                else:
                    total_text += tool.name
                    total_text += tool.description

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
