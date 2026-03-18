"""Pipeline/filter pattern for request, tool call, and response processing.

Each pipeline is a list of filter functions that operate on a shared context object.
Mode (passthrough / rewrite) selects which filter list to use.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings, get_settings
from app.models.claude import ClaudeMessagesRequest
from app.models.openai import OpenAIChatRequest

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Context dataclasses
# ---------------------------------------------------------------------------

@dataclass
class RequestContext:
    """Shared state for request pipeline filters."""

    # Input
    request: ClaudeMessagesRequest
    settings: Settings

    # State (set by filters)
    system_content: str = ""
    env_info: dict = field(default_factory=dict)
    working_dir: str | None = None
    phase: str = "normal"
    is_haiku: bool = False
    is_compaction: bool = False

    # Output (built by filters)
    openai_messages: list = field(default_factory=list)
    openai_tools: list | None = None
    openai_tool_choice: str | dict | None = None
    max_tokens: int = 4096
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    enable_thinking: bool = False
    thinking_budget: int | None = None
    vllm_model: str = ""

    @property
    def is_passthrough(self) -> bool:
        return self.settings.passthrough_system_prompt

    def build_openai_request(self) -> OpenAIChatRequest:
        """Build the final OpenAI request from accumulated state."""
        return OpenAIChatRequest(
            model=self.vllm_model,
            messages=self.openai_messages,
            tools=self.openai_tools,
            tool_choice=self.openai_tool_choice if self.openai_tools else None,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            stop=self.request.stop_sequences,
            stream=self.request.stream,
            stream_options={"include_usage": True} if self.request.stream else None,
            chat_template_kwargs={"enable_thinking": self.enable_thinking},
            thinking_budget=self.thinking_budget,
        )


@dataclass
class PipelineResult:
    """Result of the request pipeline."""

    openai_request: OpenAIChatRequest
    phase: str
    is_compaction: bool
    is_haiku: bool
    is_passthrough: bool


@dataclass
class ToolCallContext:
    """Shared state for tool call pipeline filters."""

    tool_name: str
    tool_id: str
    params: dict
    working_dir: str | None
    phase: str
    blocked: bool = False
    error_message: str | None = None


@dataclass
class ResponseCheckContext:
    """Shared state for response check pipeline filters."""

    full_text: str
    has_tool_calls: bool
    thinking_only: bool
    phase: str
    output_tokens: int = 0
    is_compaction: bool = False

    # Set by filter if retry is needed
    triggered: bool = False
    check_id: str = ""
    retry_prompt: str | None = None
    retry_config: dict | None = None
    include_assistant_response: bool = True
    plugin: Any = None  # The plugin instance for post_process_text


# ---------------------------------------------------------------------------
# Filter lists
# ---------------------------------------------------------------------------

# Lazy imports to avoid circular dependencies — populated on first access.
_filters_loaded = False


def _load_filters() -> None:
    global _filters_loaded
    if _filters_loaded:
        return

    from app.filters.request import (
        apply_runtime_handlers,
        apply_sampling_params,
        apply_thinking_config,
        build_phase_prompt,
        cache_working_dir,
        convert_messages,
        convert_tools,
        detect_compaction,
        detect_model_type,
        expand_deferred_tools,
        extract_system_prompt,
        map_model,
        patch_task_instructions,
    )
    from app.filters.tool import (
        fix_cd_paths,
        block_proxy_kill,
        fix_tool_params,
        git_safety_check,
    )
    from app.filters.response import (
        thinking_only_retry,
        completion_verify,
        stall_detect,
    )

    global REQUEST_FILTERS, TOOL_FILTERS, RESPONSE_FILTERS

    REQUEST_FILTERS.update({
        "passthrough": [
            extract_system_prompt,
            cache_working_dir,
            detect_model_type,
            apply_runtime_handlers,
            patch_task_instructions,
            expand_deferred_tools,
            convert_messages,
            convert_tools,
            map_model,
            detect_compaction,
            apply_thinking_config,
            apply_sampling_params,
        ],
        "rewrite": [
            extract_system_prompt,
            cache_working_dir,
            detect_model_type,
            build_phase_prompt,
            apply_runtime_handlers,
            patch_task_instructions,
            expand_deferred_tools,
            convert_messages,
            convert_tools,
            map_model,
            detect_compaction,
            apply_thinking_config,
            apply_sampling_params,
        ],
    })

    TOOL_FILTERS.update({
        "passthrough": [
            block_proxy_kill,
            git_safety_check,
        ],
        "rewrite": [
            fix_tool_params,
            block_proxy_kill,
            fix_cd_paths,
            git_safety_check,
        ],
    })

    RESPONSE_FILTERS.update({
        "passthrough": [
            thinking_only_retry,
            stall_detect,
        ],
        "rewrite": [
            thinking_only_retry,
            completion_verify,
            stall_detect,
        ],
    })

    _filters_loaded = True


REQUEST_FILTERS: dict[str, list] = {}
TOOL_FILTERS: dict[str, list] = {}
RESPONSE_FILTERS: dict[str, list] = {}


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------

def get_mode() -> str:
    """Determine current mode from settings."""
    return "passthrough" if get_settings().passthrough_system_prompt else "rewrite"


def run_request_pipeline(request: ClaudeMessagesRequest) -> PipelineResult:
    """Run the request pipeline and return a PipelineResult."""
    _load_filters()
    mode = get_mode()
    ctx = RequestContext(request=request, settings=get_settings())
    ctx.max_tokens = request.max_tokens
    for filter_fn in REQUEST_FILTERS[mode]:
        filter_fn(ctx)
    return PipelineResult(
        openai_request=ctx.build_openai_request(),
        phase=ctx.phase,
        is_compaction=ctx.is_compaction,
        is_haiku=ctx.is_haiku,
        is_passthrough=ctx.is_passthrough,
    )


def run_tool_pipeline(ctx: ToolCallContext, mode: str) -> None:
    """Run the tool call pipeline. Sets ctx.blocked / ctx.error_message if blocked."""
    _load_filters()
    for filter_fn in TOOL_FILTERS[mode]:
        filter_fn(ctx)
        if ctx.blocked:
            break


def run_response_checks(ctx: ResponseCheckContext, mode: str) -> None:
    """Run response checks. Sets ctx.triggered if a retry is needed."""
    _load_filters()
    for filter_fn in RESPONSE_FILTERS[mode]:
        if ctx.is_compaction:
            continue
        filter_fn(ctx)
        if ctx.triggered:
            break
