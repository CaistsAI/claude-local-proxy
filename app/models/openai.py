"""OpenAI API schema definitions."""
from typing import Any, Literal

from pydantic import BaseModel


class OpenAIMessage(BaseModel):
    """A message in OpenAI format."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class OpenAIFunction(BaseModel):
    """Function definition for OpenAI tools."""

    name: str
    description: str
    parameters: dict[str, Any]


class OpenAITool(BaseModel):
    """Tool definition for OpenAI."""

    type: Literal["function"] = "function"
    function: OpenAIFunction


class OpenAIChatRequest(BaseModel):
    """Request to OpenAI /v1/chat/completions endpoint."""

    model: str
    messages: list[OpenAIMessage]
    max_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    stop: list[str] | None = None
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    tools: list[OpenAITool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    chat_template_kwargs: dict[str, Any] | None = None
    thinking_budget: int | None = None


class OpenAIChoice(BaseModel):
    """A choice in OpenAI response."""

    index: int
    message: OpenAIMessage | None = None
    delta: dict[str, Any] | None = None
    finish_reason: str | None = None


class OpenAIUsage(BaseModel):
    """Token usage in OpenAI format."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class OpenAIChatResponse(BaseModel):
    """Response from OpenAI /v1/chat/completions endpoint."""

    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[OpenAIChoice]
    usage: OpenAIUsage | None = None


class OpenAIStreamChunk(BaseModel):
    """Streaming chunk from OpenAI."""

    id: str
    object: str = "chat.completion.chunk"
    created: int
    model: str
    choices: list[OpenAIChoice]
