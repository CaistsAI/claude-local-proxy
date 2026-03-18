"""Claude API schema definitions."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# Content block types — extra="allow" for forward compatibility (e.g. cache_control)
class TextContent(BaseModel):
    """Text content block."""
    model_config = ConfigDict(extra="allow")

    type: Literal["text"] = "text"
    text: str


class ImageSource(BaseModel):
    """Image source for image content."""

    type: Literal["base64", "url"] = "base64"
    media_type: str = "image/png"
    data: str


class ImageContent(BaseModel):
    """Image content block."""
    model_config = ConfigDict(extra="allow")

    type: Literal["image"] = "image"
    source: ImageSource


class ThinkingContent(BaseModel):
    """Thinking content block (extended thinking)."""
    model_config = ConfigDict(extra="allow")

    type: Literal["thinking"] = "thinking"
    thinking: str


class ToolUseContent(BaseModel):
    """Tool use content block (from assistant)."""
    model_config = ConfigDict(extra="allow")

    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any]


class ToolResultContent(BaseModel):
    """Tool result content block (from user)."""
    model_config = ConfigDict(extra="allow")

    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: str | list[dict[str, Any]] = ""
    is_error: bool = False


# ContentBlock accepts any dict as fallback for forward compatibility
# with new Claude API types (e.g. tool_reference, document, etc.)
ContentBlock = TextContent | ImageContent | ThinkingContent | ToolUseContent | ToolResultContent | dict[str, Any]


# Message types
class ClaudeMessage(BaseModel):
    """A message in the conversation."""

    role: Literal["user", "assistant"]
    content: str | list[ContentBlock]


class ToolDefinition(BaseModel):
    """Tool definition for Claude."""
    model_config = ConfigDict(extra="allow")

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    type: str = "custom"
    defer_loading: bool | None = None


# Request
class ClaudeMessagesRequest(BaseModel):
    """Request to /v1/messages endpoint."""

    model: str
    messages: list[ClaudeMessage]
    max_tokens: int = 4096
    system: str | list[dict[str, Any]] | None = None
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    stop_sequences: list[str] | None = None
    stream: bool = False
    tools: list[ToolDefinition] | None = None
    tool_choice: dict[str, Any] | None = None
    thinking: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


# Response types
class Usage(BaseModel):
    """Token usage information."""

    input_tokens: int
    output_tokens: int


class ContentBlockDelta(BaseModel):
    """Delta for content block."""

    type: Literal["text_delta"] = "text_delta"
    text: str


# Non-streaming response
class ClaudeMessagesResponse(BaseModel):
    """Response from /v1/messages endpoint (non-streaming)."""

    id: str
    type: Literal["message"] = "message"
    role: Literal["assistant"] = "assistant"
    content: list[ThinkingContent | TextContent | ToolUseContent]
    model: str
    stop_reason: Literal["end_turn", "max_tokens", "stop_sequence", "tool_use"] | None = None
    stop_sequence: str | None = None
    usage: Usage


# Streaming event types
class MessageStartEvent(BaseModel):
    """message_start event."""

    type: Literal["message_start"] = "message_start"
    message: dict[str, Any]


class ContentBlockStartEvent(BaseModel):
    """content_block_start event."""

    type: Literal["content_block_start"] = "content_block_start"
    index: int
    content_block: dict[str, Any]


class ContentBlockDeltaEvent(BaseModel):
    """content_block_delta event."""

    type: Literal["content_block_delta"] = "content_block_delta"
    index: int
    delta: ContentBlockDelta


class ContentBlockStopEvent(BaseModel):
    """content_block_stop event."""

    type: Literal["content_block_stop"] = "content_block_stop"
    index: int


class MessageDeltaEvent(BaseModel):
    """message_delta event."""

    type: Literal["message_delta"] = "message_delta"
    delta: dict[str, Any]
    usage: dict[str, int]


class MessageStopEvent(BaseModel):
    """message_stop event."""

    type: Literal["message_stop"] = "message_stop"


class PingEvent(BaseModel):
    """ping event."""

    type: Literal["ping"] = "ping"


# Count tokens
class CountTokensRequest(BaseModel):
    """Request to /v1/messages/count_tokens endpoint."""

    model: str
    messages: list[ClaudeMessage]
    system: str | list[dict[str, Any]] | None = None
    tools: list[ToolDefinition] | None = None


class CountTokensResponse(BaseModel):
    """Response from /v1/messages/count_tokens endpoint."""

    input_tokens: int
