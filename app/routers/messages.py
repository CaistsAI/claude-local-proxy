"""Messages router - Claude API compatible endpoints."""
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from app.models.claude import (
    ClaudeMessagesRequest,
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
    serialize_messages_for_tokenize,
    serialize_request_for_tokenize,
)
from app.config import get_settings
from app.models.openai import OpenAIMessage
from app.pipeline import (
    PipelineResult,
    ResponseCheckContext,
    ToolCallContext,
    get_mode,
    run_response_checks,
    run_tool_pipeline,
)
from app.services.vllm_client import get_vllm_client

logger = logging.getLogger(__name__)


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


def _parse_tool_args(arguments: str) -> dict:
    """Parse tool call arguments JSON, returning empty dict on failure."""
    try:
        return json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        return {}


async def _stream_retry(client, request, start_block_index, label, plugin=None, phase: str = "normal"):
    """Common retry streaming helper.

    Streams from vLLM, buffers text + tool calls, strips <think> tags,
    applies plugin.post_process_text(), then yields SSE events.
    Final sentinel: ("__meta__", {"block_index": ..., "tool_names": [...]})
    """
    import uuid

    mode = get_mode()

    retry_buffer = ""
    retry_tool_calls: dict[int, dict] = {}
    try:
        async for chunk in client.chat_completion_stream(request):
            if "choices" in chunk and chunk["choices"]:
                delta = chunk["choices"][0].get("delta", {})
                content = delta.get("content", "")
                if content:
                    retry_buffer += content
                for tc_delta in delta.get("tool_calls", []):
                    tc_idx = tc_delta.get("index", 0)
                    if tc_idx not in retry_tool_calls:
                        tc_id = tc_delta.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                        retry_tool_calls[tc_idx] = {"id": tc_id, "name": "", "arguments": ""}
                    tc_data = retry_tool_calls[tc_idx]
                    func_delta = tc_delta.get("function", {})
                    if "name" in func_delta:
                        tc_data["name"] = func_delta["name"]
                    if "arguments" in func_delta:
                        tc_data["arguments"] += func_delta["arguments"]
    except Exception as e:
        logger.error(f"Retry '{label}' failed: {e}")

    # Strip <think> tags
    retry_buffer = re.sub(r'<think>.*?</think>', '', retry_buffer, flags=re.DOTALL).strip()

    # Apply plugin post-processing
    if plugin is not None:
        retry_buffer = plugin.post_process_text(retry_buffer, bool(retry_tool_calls))

    block_index = start_block_index
    tool_names = []

    # Emit text content
    if retry_buffer:
        event_data = build_content_block_start_event(index=block_index)
        yield ("content_block_start", event_data)
        event_data = build_content_block_delta_event(retry_buffer, index=block_index)
        yield ("content_block_delta", event_data)
        event_data = build_content_block_stop_event(index=block_index)
        yield ("content_block_stop", event_data)
        block_index += 1

    # Emit tool calls
    for tc_idx in sorted(retry_tool_calls):
        tc_data = retry_tool_calls[tc_idx]
        tool_name = tc_data["name"]
        tool_id = tc_data["id"]
        params = _parse_tool_args(tc_data["arguments"])

        tc_ctx = ToolCallContext(
            tool_name=tool_name,
            tool_id=tool_id,
            params=params,
            working_dir=get_working_dir(),
            phase=phase,
        )
        run_tool_pipeline(tc_ctx, mode)

        if tc_ctx.blocked:
            logger.warning(f"ToolCheck blocked ({label}): {tc_ctx.tool_name}")
            event_data = build_content_block_start_event(index=block_index)
            yield ("content_block_start", event_data)
            event_data = build_content_block_delta_event(tc_ctx.error_message, index=block_index)
            yield ("content_block_delta", event_data)
            event_data = build_content_block_stop_event(index=block_index)
            yield ("content_block_stop", event_data)
            block_index += 1
            continue

        logger.info(f"Retry '{label}' tool call: {tc_ctx.tool_name}({tc_ctx.params})")
        for ev_name, ev_data in _emit_tool_call_events(tc_ctx.tool_name, tc_ctx.tool_id, tc_ctx.params, block_index):
            yield (ev_name, ev_data)
        block_index += 1
        tool_names.append(tc_ctx.tool_name)

    # If nothing was produced, emit empty text block
    if block_index == start_block_index:
        if retry_tool_calls:
            logger.info(f"Retry '{label}' produced {len(retry_tool_calls)} tool call(s).")
        else:
            logger.warning(f"Retry '{label}' produced no output. Emitting empty text block.")
        event_data = build_content_block_start_event(index=block_index)
        yield ("content_block_start", event_data)
        event_data = build_content_block_delta_event("", index=block_index)
        yield ("content_block_delta", event_data)
        event_data = build_content_block_stop_event(index=block_index)
        yield ("content_block_stop", event_data)
        block_index += 1

    if retry_tool_calls:
        logger.info(f"Retry '{label}' produced {len(retry_tool_calls)} tool call(s).")
    elif retry_buffer:
        logger.info(f"Retry '{label}' produced {len(retry_buffer)} chars of text.")

    # Sentinel with metadata
    yield ("__meta__", {"block_index": block_index, "tool_names": tool_names})


router = APIRouter()


async def _empty_stream(model: str):
    """Return an empty streaming response for suggestion/haiku requests."""
    message_id = generate_message_id()
    yield {"event": "message_start", "data": json.dumps(build_message_start_event(message_id, model))}
    yield {"event": "content_block_start", "data": json.dumps(build_content_block_start_event(index=0))}
    yield {"event": "content_block_stop", "data": json.dumps(build_content_block_stop_event(index=0))}
    yield {"event": "message_delta", "data": json.dumps(build_message_delta_event(stop_reason="end_turn"))}
    yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}


@router.post("/messages")
async def create_message(request: Request):
    """Create a message (Claude API compatible)."""
    try:
        body = await request.json()

        # Dump raw tools for deferred-loading investigation
        raw_tools = body.get("tools", [])
        if raw_tools:
            tool_summary = []
            for t in raw_tools:
                name = t.get("name", "?")
                has_desc = "description" in t
                has_schema = "input_schema" in t
                defer = t.get("defer_loading", None)
                ttype = t.get("type", "custom")
                tool_summary.append(f"{name}(type={ttype}, desc={has_desc}, schema={has_schema}, defer={defer})")
            logger.info(f"Raw tools ({len(raw_tools)}): {tool_summary}")

        claude_request = ClaudeMessagesRequest(**body)

        logger.info(f"Received request for model: {claude_request.model}")
        logger.info(f"SESSION_REQUEST model={claude_request.model} timestamp={datetime.now(timezone.utc).isoformat()}")

        # Suggestion/haiku requests: return empty response immediately
        if "haiku" in claude_request.model.lower():
            # Log system prompt and messages for analysis
            sys_text = ""
            if claude_request.system:
                if isinstance(claude_request.system, str):
                    sys_text = claude_request.system
                elif isinstance(claude_request.system, list):
                    sys_text = " ".join(item.get("text", "") for item in claude_request.system if isinstance(item, dict))
            # Log first message content for session detection analysis
            msg_preview = ""
            if claude_request.messages:
                first_msg = claude_request.messages[0]
                if isinstance(first_msg, dict):
                    content = first_msg.get("content", "")
                else:
                    content = getattr(first_msg, "content", "")
                if isinstance(content, str):
                    msg_preview = content[:300]
                elif isinstance(content, list):
                    msg_preview = str(content)[:300]
            tool_names = [t.name if hasattr(t, 'name') else t.get('name', '') for t in (claude_request.tools or [])]
            logger.info(f"Haiku request: system={len(sys_text)} chars, messages={len(claude_request.messages)}, tools={len(tool_names)}: {tool_names}, sys_preview={sys_text[:300]}, msg_preview={msg_preview}")
            logger.info("Haiku/suggestion request: returning empty response")
            if claude_request.stream:
                return EventSourceResponse(
                    _empty_stream(claude_request.model),
                    media_type="text/event-stream",
                )
            else:
                return JSONResponse(content={
                    "id": generate_message_id(),
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": claude_request.model,
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                })

        pipeline_result = convert_claude_to_openai(claude_request)

        client = get_vllm_client()

        if claude_request.stream:
            return EventSourceResponse(
                stream_response(claude_request, pipeline_result, client),
                media_type="text/event-stream",
            )
        else:
            return await non_streaming_response(claude_request, pipeline_result.openai_request, client)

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
    pipeline_result: PipelineResult,
    client,
):
    """Stream response in Claude SSE format."""
    import uuid

    openai_request = pipeline_result.openai_request
    current_phase = pipeline_result.phase
    is_compaction = pipeline_result.is_compaction
    is_passthrough = pipeline_result.is_passthrough

    message_id = generate_message_id()
    input_tokens = 0
    output_tokens = 0
    start_time = time.time()
    first_token_time = None

    current_block_index = 0
    thinking_content = ""
    thinking_block_started = False
    thinking_ended = False
    think_buffer = ""
    thinking_token_count = 0

    text_block_started = False
    full_text = ""

    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None

    mode = get_mode()
    settings = get_settings()

    thinking_enabled = settings.enable_thinking and not pipeline_result.is_haiku and not is_compaction

    # Strip <think> tags from content when configured (rewrite mode, thinking disabled)
    strip_think = False
    if not is_passthrough and not thinking_enabled:
        from app.prompts.phase_config import get_strip_think_tags
        strip_think = get_strip_think_tags()
    think_strip_buf = ""  # buffer for cross-chunk tag detection

    try:
        # 1. message_start — count input tokens via vLLM tokenize endpoint
        try:
            messages_text = serialize_messages_for_tokenize(claude_request)
            messages_tokens = await client.tokenize(messages_text)
            request_text = serialize_request_for_tokenize(claude_request)
            token_count = await client.tokenize(request_text)
            fixed_tokens = token_count - messages_tokens  # system + tools
            reported_start_tokens = fixed_tokens + messages_tokens * settings.token_inflation
            logger.info(f"Tokenized input: {token_count} (messages={messages_tokens}, fixed={fixed_tokens}, reported={reported_start_tokens})")
        except Exception as e:
            logger.warning(f"Tokenize failed, using 0: {e}")
            reported_start_tokens = 0
        event_data = build_message_start_event(message_id, claude_request.model, input_tokens=reported_start_tokens)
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
                if reasoning_content and thinking_enabled:
                    output_tokens += 1
                    thinking_token_count += 1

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

                    if thinking_enabled:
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

                                if text_part.strip():
                                    full_text += text_part
                                    if not text_block_started:
                                        event_data = build_content_block_start_event(index=current_block_index)
                                        yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                        text_block_started = True
                                    event_data = build_content_block_delta_event(text_part, index=current_block_index)
                                    yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                            else:
                                if not thinking_block_started:
                                    event_data = build_thinking_block_start_event(index=current_block_index)
                                    yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                    thinking_block_started = True
                                thinking_content += content
                                event_data = build_thinking_delta_event(content, index=current_block_index)
                                yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                        # Phase 2: After thinking - stream text directly
                        else:
                            full_text += content
                            if not text_block_started:
                                event_data = build_content_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                text_block_started = True
                            event_data = build_content_block_delta_event(content, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                    else:
                        # Thinking disabled — stream all content as text directly
                        if strip_think:
                            think_strip_buf += content
                            # Wait for complete <think>...</think> or confirm no tag
                            while True:
                                if "<think>" in think_strip_buf:
                                    before, _, after = think_strip_buf.partition("<think>")
                                    # Emit text before <think>
                                    if before:
                                        full_text += before
                                        if not text_block_started:
                                            event_data = build_content_block_start_event(index=current_block_index)
                                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                            text_block_started = True
                                        event_data = build_content_block_delta_event(before, index=current_block_index)
                                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                                    if "</think>" in after:
                                        _, _, think_strip_buf = after.partition("</think>")
                                        continue  # check for more tags
                                    else:
                                        think_strip_buf = "<think>" + after  # incomplete, keep buffering
                                        break
                                elif think_strip_buf.endswith("<") or think_strip_buf.endswith("<t") or think_strip_buf.endswith("<th") or think_strip_buf.endswith("<thi") or think_strip_buf.endswith("<thin") or think_strip_buf.endswith("<think"):
                                    break  # partial tag, keep buffering
                                else:
                                    # No tag — emit all
                                    if think_strip_buf:
                                        full_text += think_strip_buf
                                        if not text_block_started:
                                            event_data = build_content_block_start_event(index=current_block_index)
                                            yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                            text_block_started = True
                                        event_data = build_content_block_delta_event(think_strip_buf, index=current_block_index)
                                        yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                                        think_strip_buf = ""
                                    break
                        else:
                            full_text += content
                            if not text_block_started:
                                event_data = build_content_block_start_event(index=current_block_index)
                                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                                text_block_started = True
                            event_data = build_content_block_delta_event(content, index=current_block_index)
                            yield {"event": "content_block_delta", "data": json.dumps(event_data)}

                # Handle OpenAI native tool_calls
                tool_calls_delta = delta.get("tool_calls", [])
                for tc_delta in tool_calls_delta:
                    tc_index = tc_delta.get("index", 0)
                    if tc_index not in tool_calls:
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
                input_tokens = usage.get("prompt_tokens", input_tokens)
                output_tokens = usage.get("completion_tokens", output_tokens)

        # Finalize: close any open blocks
        if thinking_block_started and not thinking_ended:
            event_data = build_content_block_stop_event(index=current_block_index)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1

        if text_block_started:
            event_data = build_content_block_stop_event(index=current_block_index)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1
            text_block_started = False

        # Emit buffered tool_calls via pipeline
        streamed_tools = []
        for tc_index in sorted(tool_calls):
            tc_data = tool_calls[tc_index]
            tool_name = tc_data["name"]
            tool_id = tc_data["id"]
            params = _parse_tool_args(tc_data["arguments"])

            tc_ctx = ToolCallContext(
                tool_name=tool_name,
                tool_id=tool_id,
                params=params,
                working_dir=get_working_dir(),
                phase=current_phase,
            )
            run_tool_pipeline(tc_ctx, mode)

            if tc_ctx.blocked:
                event_data = build_content_block_start_event(index=current_block_index)
                yield {"event": "content_block_start", "data": json.dumps(event_data)}
                event_data = build_content_block_delta_event(tc_ctx.error_message, index=current_block_index)
                yield {"event": "content_block_delta", "data": json.dumps(event_data)}
                event_data = build_content_block_stop_event(index=current_block_index)
                yield {"event": "content_block_stop", "data": json.dumps(event_data)}
                current_block_index += 1
                continue

            logger.info(f"Tool call: {tc_ctx.tool_name}({tc_ctx.params})")
            streamed_tools.append({"name": tc_ctx.tool_name})

            for event_name, event_data in _emit_tool_call_events(tc_ctx.tool_name, tc_ctx.tool_id, tc_ctx.params, current_block_index):
                yield {"event": event_name, "data": json.dumps(event_data)}
            current_block_index += 1

        # Response check pipeline
        resp_ctx = ResponseCheckContext(
            full_text=full_text,
            has_tool_calls=bool(tool_calls or streamed_tools),
            thinking_only=bool(
                thinking_block_started
                and not (full_text or streamed_tools or tool_calls)
            ),
            phase=current_phase,
            output_tokens=output_tokens,
            is_compaction=is_compaction,
        )
        run_response_checks(resp_ctx, mode)

        if resp_ctx.triggered:
            logger.warning(
                f"ResponseCheck '{resp_ctx.check_id}' triggered (phase={current_phase})"
            )
            prompt = resp_ctx.retry_prompt
            retry_messages = list(openai_request.messages)
            if resp_ctx.include_assistant_response and full_text:
                retry_messages.append(
                    OpenAIMessage(role="assistant", content=full_text)
                )
            if prompt and prompt.strip():
                retry_messages.append(
                    OpenAIMessage(role="user", content=prompt)
                )
            updates: dict = {"messages": retry_messages}
            if resp_ctx.retry_config:
                updates.update(resp_ctx.retry_config)
            retry_request = openai_request.model_copy(update=updates)

            retry_tool_names: list[str] = []
            async for ev_name, ev_data in _stream_retry(
                client, retry_request, current_block_index,
                resp_ctx.check_id, resp_ctx.plugin, phase=current_phase,
            ):
                if ev_name == "__meta__":
                    current_block_index = ev_data["block_index"]
                    retry_tool_names = ev_data["tool_names"]
                    for tn in retry_tool_names:
                        streamed_tools.append({"name": tn})
                else:
                    yield {"event": ev_name, "data": json.dumps(ev_data)}

            if (
                resp_ctx.check_id == "thinking_only_retry"
                and not retry_tool_names
            ):
                logger.warning(
                    "thinking_only_retry produced no tool calls, "
                    "retrying with thinking enabled + tool nudge"
                )
                nudge_messages = list(openai_request.messages)
                nudge_messages.append(
                    OpenAIMessage(
                        role="user",
                        content=(
                            "You must call a tool now. Do NOT just output text. "
                            "Review the available tools and call the appropriate one."
                        ),
                    )
                )
                nudge_request = openai_request.model_copy(
                    update={"messages": nudge_messages}
                )
                async for ev_name, ev_data in _stream_retry(
                    client, nudge_request, current_block_index,
                    "thinking_only_retry_2nd", resp_ctx.plugin, phase=current_phase,
                ):
                    if ev_name == "__meta__":
                        current_block_index = ev_data["block_index"]
                        for tn in ev_data["tool_names"]:
                            streamed_tools.append({"name": tn})
                    else:
                        yield {"event": ev_name, "data": json.dumps(ev_data)}

        # If no content was emitted at all, emit empty text block
        if current_block_index == 0:
            event_data = build_content_block_start_event(index=0)
            yield {"event": "content_block_start", "data": json.dumps(event_data)}
            event_data = build_content_block_stop_event(index=0)
            yield {"event": "content_block_stop", "data": json.dumps(event_data)}
            current_block_index += 1

        # Determine stop reason (only count tools that were actually emitted, not blocked)
        stop_reason = "end_turn"
        if streamed_tools:
            stop_reason = "tool_use"
        elif finish_reason == "length":
            stop_reason = "max_tokens"

        # Reuse the start-of-stream inflated count (messages-only inflation).
        reported_input_tokens = reported_start_tokens

        event_data = build_message_delta_event(
            stop_reason=stop_reason,
            input_tokens=reported_input_tokens,
            output_tokens=output_tokens,
        )
        yield {"event": "message_delta", "data": json.dumps(event_data)}
        yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}

        total_time = time.time() - start_time
        tokens_per_sec = output_tokens / total_time if total_time > 0 else 0
        logger.info(f"Stream complete: input={input_tokens} (reported={reported_input_tokens}) output={output_tokens} tokens in {total_time:.2f}s ({tokens_per_sec:.1f} tok/s)")
        logger.info(f"SESSION_COMPLETE elapsed={total_time:.2f}s timestamp={datetime.now(timezone.utc).isoformat()}")

    except Exception as e:
        logger.error(f"Streaming error: {e}", exc_info=True)
        yield {"event": "content_block_start", "data": json.dumps(build_content_block_start_event(index=0))}
        yield {"event": "content_block_delta", "data": json.dumps(build_content_block_delta_event(f"[Error: {str(e)}]", index=0))}
        yield {"event": "content_block_stop", "data": json.dumps(build_content_block_stop_event(index=0))}
        yield {"event": "message_delta", "data": json.dumps(build_message_delta_event(stop_reason="end_turn"))}
        yield {"event": "message_stop", "data": json.dumps(build_message_stop_event())}


@router.post("/messages/count_tokens")
async def count_tokens(request: Request):
    """Count tokens for a message (Claude API compatible)."""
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

        response = CountTokensResponse(input_tokens=token_count)
        return JSONResponse(content=response.model_dump())

    except Exception as e:
        logger.error(f"Error counting tokens: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
