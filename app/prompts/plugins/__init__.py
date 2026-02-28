"""
Plugin system for proxy-level checks.

Two hook types:
- ToolCheckPlugin: safety checks before tool call execution (e.g. path guard, git safety)
- ResponseCheckPlugin: retry decisions after response completion (e.g. completion verify, thinking-only)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class ToolCheckResult:
    allowed: bool = True
    error_message: str | None = None


@dataclass
class ResponseContext:
    full_text: str
    has_tool_calls: bool
    thinking_only: bool
    phase: str


@dataclass
class ResponseCheckResult:
    triggered: bool = False
    retry_prompt: str | None = None
    retry_config: dict | None = None
    include_assistant_response: bool = True


# ---------------------------------------------------------------------------
# Abstract base classes
# ---------------------------------------------------------------------------

class ToolCheckPlugin(ABC):
    def __init__(self, params: dict[str, str]):
        self.params = params

    @abstractmethod
    def check(self, tool_name: str, params: dict, working_dir: str | None) -> ToolCheckResult:
        ...


class ResponseCheckPlugin(ABC):
    def __init__(self, params: dict[str, str]):
        self.params = params

    @abstractmethod
    def check(self, ctx: ResponseContext) -> ResponseCheckResult:
        ...

    def post_process_text(self, text: str, has_tool_calls: bool) -> str:
        """Post-process retry output text. Default: pass through."""
        return text


# ---------------------------------------------------------------------------
# Plugin registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, type[ToolCheckPlugin | ResponseCheckPlugin]] = {}


def register_plugin(name: str, cls: type) -> None:
    _REGISTRY[name] = cls


def get_plugin_class(name: str) -> type | None:
    return _REGISTRY.get(name)


def list_plugins() -> list[str]:
    """Return names of all registered plugins."""
    _ensure_plugins_loaded()
    return list(_REGISTRY.keys())


def _ensure_plugins_loaded() -> None:
    """Lazily import all plugin modules to trigger registration."""
    if _REGISTRY:
        return
    from app.prompts.plugins import (  # noqa: F401
        path_guard,
        git_safety,
        completion_verifier,
        thinking_only_handler,
        stall_detector,
    )
