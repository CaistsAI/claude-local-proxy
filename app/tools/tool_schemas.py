"""Tool schema registry for deferred tool expansion.

Claude Code v2.1.63+ sends most tools as deferred (name-only in
<available-deferred-tools> tags).  This module loads full JSON-Schema
definitions from tool_schemas.json so the proxy can inject them into
the tools array before forwarding to vLLM.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).parent / "tool_schemas.json"


@lru_cache(maxsize=1)
def _load_schemas() -> dict[str, dict]:
    """Load tool schemas from JSON file (cached)."""
    if not _SCHEMA_PATH.exists():
        logger.error(f"Tool schemas not found: {_SCHEMA_PATH}")
        return {}
    data = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    logger.info(f"Loaded {len(data)} tool schemas from {_SCHEMA_PATH.name}")
    return data


def get_tool_schema(name: str) -> dict | None:
    """Return the schema for a tool by name, or None if unknown."""
    return _load_schemas().get(name)


def get_all_tool_names() -> list[str]:
    """Return all registered tool names."""
    return list(_load_schemas().keys())
