"""
Phase configuration loader — reads all config from a single playbook.md file.

File format (app/prompts/phases/playbook.md):
  # Common              → common prompt rules (checkbox format) + runtime checks
  # Phase: {id}         → phase definition (metadata → --- → prompt body)
  # Verification: {id}  → completion verification prompt
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

CHECKS_MD_PATH = Path(__file__).parent / "phases" / "playbook.md"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class SamplingConfig:
    temperature: float = 0.6
    top_p: float = 0.95
    top_k: int = 20
    thinking_budget: int = 2000


@dataclass
class CommonConfig:
    prompt_rules: list[str]         # checked rules text (for system prompt)
    git_safety_patterns: list[str]  # GIT SAFETY enabled patterns (runtime check)
    thinking_retry_enabled: bool    # THINKING RETRY enabled/disabled
    strip_think_tags: bool = False  # STRIP THINK TAGS: remove <think>...</think> from response
    excluded_tools: list[str] = field(default_factory=list)  # tools to remove from definitions
    sampling: SamplingConfig = field(default_factory=SamplingConfig)  # SAMPLING params
    runtime_values: dict[str, str] = field(default_factory=dict)  # generic text values keyed by label


@dataclass
class PhaseToolConfig:
    name: str
    enabled: bool


@dataclass
class PhaseDefinition:
    id: str
    name: str
    keywords: list[str]
    prompt: str  # core body + auto-generated completion section
    role: str | None = None
    completion: str | None = None
    deliverable: str | None = None
    choices: list[str] = field(default_factory=list)
    completion_triggers: list[str] = field(default_factory=list)
    verification_prompt: str | None = None
    tools: list[PhaseToolConfig] = field(default_factory=list)


@dataclass
class UnifiedConfig:
    common: CommonConfig
    default_phase: str = "normal"
    phases: dict[str, PhaseDefinition] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Check definition classes (kept for plugin API compatibility)
# ---------------------------------------------------------------------------

@dataclass
class ToolCheckDefinition:
    id: str
    plugin_name: str
    tools: list[str]
    params: dict[str, str]
    description: str


@dataclass
class ResponseCheckDefinition:
    id: str
    plugin_name: str
    phase: str | None
    params: dict[str, str]
    prompt: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_HEADER_RE = re.compile(r"^#\s+(.+)$")


def _parse_csv(value: str) -> list[str]:
    """Split a comma-separated value string, stripping whitespace."""
    return [v.strip() for v in value.split(",") if v.strip()]


# ---------------------------------------------------------------------------
# Common section parser
# ---------------------------------------------------------------------------

# Special labels that are NOT included in prompt text — they drive runtime checks
_RUNTIME_ONLY_LABELS = {"GIT SAFETY", "THINKING RETRY", "EXCLUDED TOOLS", "STRIP THINK TAGS", "SAMPLING", "THINKING INSTRUCTION", "WORKING DIR INSTRUCTION"}

# Labels that store their text content generically in runtime_values dict.
# Adding a new text-injection item to playbook.md only requires adding the label here
# and one entry in RUNTIME_HANDLERS (app/filters/request.py).
_TEXT_LABELS = {"THINKING INSTRUCTION", "WORKING DIR INSTRUCTION"}


def _parse_common_section(body: str) -> CommonConfig:
    """Parse the # Common section with checkbox format.

    - [x] LABEL: text  → enabled (included in prompt unless runtime-only)
    - [ ] LABEL: text   → disabled (excluded)
    Child lines (2-space indent) belong to the parent checkbox.
    GIT SAFETY children are parsed as blocked patterns.
    THINKING RETRY is a boolean flag.
    """
    prompt_rules: list[str] = []
    git_safety_patterns: list[str] = []
    excluded_tools: list[str] = []
    thinking_retry_enabled = False
    strip_think_tags = False
    sampling = SamplingConfig()
    runtime_values: dict[str, str] = {}

    lines = body.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        # Top-level checkbox: "- [x] LABEL: text" or "- [ ] LABEL: text"
        m = re.match(r'^- \[([ xX])\]\s+(.+)$', line)
        if m:
            checked = m.group(1).lower() == 'x'
            rest = m.group(2)

            # Extract label (word(s) before first colon)
            label_match = re.match(r'^([A-Z][A-Z /]+?):\s*(.*)$', rest)
            label = label_match.group(1).strip() if label_match else ""

            # Collect child lines (indented by 2+ spaces under this checkbox)
            children: list[str] = []
            j = i + 1
            while j < len(lines):
                child_line = lines[j]
                if child_line.startswith("  ") and not re.match(r'^- \[', child_line):
                    children.append(child_line)
                    j += 1
                else:
                    break
            i = j

            if not checked:
                continue

            if label == "GIT SAFETY":
                # Parse child checkboxes as blocked patterns
                for child in children:
                    cm = re.match(r'^\s+- \[([ xX])\]\s+(.+)$', child)
                    if cm and cm.group(1).lower() == 'x':
                        git_safety_patterns.append(cm.group(2).strip())
            elif label == "EXCLUDED TOOLS":
                # Parse child checkboxes as tool names to exclude
                for child in children:
                    cm = re.match(r'^\s+- \[([ xX])\]\s+(.+)$', child)
                    if cm and cm.group(1).lower() == 'x':
                        excluded_tools.append(cm.group(2).strip())
            elif label == "THINKING RETRY":
                thinking_retry_enabled = True
            elif label == "STRIP THINK TAGS":
                strip_think_tags = True
            elif label in _TEXT_LABELS:
                value = label_match.group(2) if label_match else ""
                if children:
                    value += "\n" + "\n".join(c.strip() for c in children)
                runtime_values[label] = value
            elif label == "SAMPLING":
                # Parse "temperature=0.6, top_p=0.95, top_k=20"
                value_text = label_match.group(2) if label_match else ""
                for pair in value_text.split(","):
                    pair = pair.strip()
                    if "=" not in pair:
                        continue
                    k, v = pair.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if k == "temperature":
                        sampling.temperature = float(v)
                    elif k == "top_p":
                        sampling.top_p = float(v)
                    elif k == "top_k":
                        sampling.top_k = int(v)
                    elif k == "thinking_budget":
                        sampling.thinking_budget = int(v)
            else:
                # Regular rule — include in prompt
                rule_text = rest
                if children:
                    rule_text += "\n" + "\n".join(children)
                prompt_rules.append(rule_text)
        else:
            i += 1

    return CommonConfig(
        prompt_rules=prompt_rules,
        git_safety_patterns=git_safety_patterns,
        thinking_retry_enabled=thinking_retry_enabled,
        strip_think_tags=strip_think_tags,
        excluded_tools=excluded_tools,
        sampling=sampling,
        runtime_values=runtime_values,
    )


# ---------------------------------------------------------------------------
# Phase section parser
# ---------------------------------------------------------------------------

def _parse_phase_tools(lines: list[str]) -> list[PhaseToolConfig]:
    """Parse tool checkbox lines from phase metadata.

    Format: - [x] ToolName, path_guard   or   - [ ] ToolName
    """
    tools: list[PhaseToolConfig] = []
    for line in lines:
        m = re.match(r'^\s*- \[([ xX])\]\s+(.+)$', line.strip())
        if not m:
            continue
        enabled = m.group(1).lower() == 'x'
        parts = [p.strip() for p in m.group(2).split(",")]
        name = parts[0]
        tools.append(PhaseToolConfig(name=name, enabled=enabled))
    return tools


def _parse_phase_section(phase_id: str, body: str) -> PhaseDefinition:
    """Parse a single phase section (metadata + --- + prompt body)."""
    lines = body.split("\n")

    metadata: dict[str, str] = {}
    tool_lines: list[str] = []
    prompt_lines: list[str] = []
    found_separator = False
    in_tools = False

    for line in lines:
        if not found_separator:
            stripped = line.strip()
            if stripped == "---":
                found_separator = True
                in_tools = False
                continue

            if stripped.lower().startswith("- tools:"):
                in_tools = True
                continue

            if in_tools:
                # Tool checkbox lines are indented under "- tools:"
                if re.match(r'^- \[', stripped):
                    tool_lines.append(stripped)
                    continue
                elif stripped:
                    in_tools = False

            # Parse "- key: value"
            meta_match = re.match(r"^-\s+(\w+)\s*:\s*(.+)$", stripped)
            if meta_match:
                metadata[meta_match.group(1).strip()] = meta_match.group(2).strip()
        else:
            prompt_lines.append(line)

    name = metadata.get("name", phase_id)
    keywords = _parse_csv(metadata.get("keywords", ""))
    role = metadata.get("role")
    completion = metadata.get("completion")
    deliverable = metadata.get("deliverable")
    choices = _parse_csv(metadata.get("choices", ""))
    completion_triggers = _parse_csv(metadata.get("completion_triggers", ""))
    tools = _parse_phase_tools(tool_lines)

    prompt_text = "\n".join(prompt_lines).strip()

    return PhaseDefinition(
        id=phase_id,
        name=name,
        keywords=keywords,
        prompt=prompt_text,
        role=role,
        completion=completion,
        deliverable=deliverable,
        choices=choices,
        completion_triggers=completion_triggers,
        tools=tools,
    )


# ---------------------------------------------------------------------------
# Unified parser
# ---------------------------------------------------------------------------

def parse_config_md(text: str) -> UnifiedConfig:
    """Parse the unified playbook.md into UnifiedConfig."""
    config = UnifiedConfig(
        common=CommonConfig(prompt_rules=[], git_safety_patterns=[], thinking_retry_enabled=False),
    )

    # Split into sections by top-level headers
    sections: list[tuple[str, str]] = []
    current_header = ""
    current_lines: list[str] = []

    for line in text.split("\n"):
        m = _HEADER_RE.match(line)
        if m:
            if current_header or current_lines:
                sections.append((current_header, "\n".join(current_lines)))
            current_header = m.group(1).strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_header or current_lines:
        sections.append((current_header, "\n".join(current_lines)))

    # Collect verification prompts separately, then attach to phases
    verification_prompts: dict[str, str] = {}

    for header, body in sections:
        header_lower = header.lower()

        if header_lower == "common":
            config.common = _parse_common_section(body)

        elif header_lower.startswith("phase:"):
            phase_id = header.split(":", 1)[1].strip().lower()
            phase_def = _parse_phase_section(phase_id, body)
            config.phases[phase_id] = phase_def

        elif header_lower.startswith("verification:"):
            verify_id = header.split(":", 1)[1].strip().lower()
            verification_prompts[verify_id] = body.strip()

    # Attach verification prompts to phases
    for vid, vprompt in verification_prompts.items():
        if vid in config.phases:
            config.phases[vid].verification_prompt = vprompt

    return config


# ---------------------------------------------------------------------------
# Singleton loader
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _get_config() -> UnifiedConfig:
    """Load and cache the unified configuration from playbook.md."""
    md_path = CHECKS_MD_PATH
    if not md_path.exists():
        logger.error(f"Config not found: {md_path}")
        return UnifiedConfig(
            common=CommonConfig(prompt_rules=[], git_safety_patterns=[], thinking_retry_enabled=False),
        )

    text = md_path.read_text(encoding="utf-8")
    config = parse_config_md(text)
    logger.info(
        f"Loaded {len(config.phases)} phases from {md_path}: "
        f"{list(config.phases.keys())}"
    )
    return config


def reload_phase_config() -> UnifiedConfig:
    """Force-reload the configuration (clears cache)."""
    _get_config.cache_clear()
    return _get_config()


# ---------------------------------------------------------------------------
# Check plugin API
# ---------------------------------------------------------------------------

def _ensure_plugins_loaded() -> None:
    """Lazily import plugin modules to trigger registration."""
    from app.prompts.plugins import _ensure_plugins_loaded as _load
    _load()


def get_tool_checks_for(tool_name: str, phase: str = "normal") -> list[tuple[ToolCheckDefinition, any]]:
    """Get all tool checks applicable to the given tool name and phase, with instantiated plugins."""
    from app.prompts.plugins import get_plugin_class
    _ensure_plugins_loaded()

    config = _get_config()
    results = []

    # Global git_safety
    if tool_name == "Bash" and config.common.git_safety_patterns:
        params = {"blocked_patterns": ", ".join(config.common.git_safety_patterns)}
        check_def = ToolCheckDefinition(
            id="git_safety",
            plugin_name="git_safety",
            tools=["Bash"],
            params=params,
            description="Block dangerous git commands",
        )
        cls = get_plugin_class("git_safety")
        if cls:
            results.append((check_def, cls(params)))

    return results


def get_response_checks(phase: str) -> list[tuple[ResponseCheckDefinition, any]]:
    """Get all response checks applicable to the given phase, with instantiated plugins."""
    from app.prompts.plugins import get_plugin_class
    _ensure_plugins_loaded()

    config = _get_config()
    results = []

    # 1. Global thinking_only
    if config.common.thinking_retry_enabled:
        check_def = ResponseCheckDefinition(
            id="thinking_only_retry",
            plugin_name="thinking_only_handler",
            phase=None,
            params={},
            prompt="",
        )
        cls = get_plugin_class("thinking_only_handler")
        if cls:
            results.append((check_def, cls({})))

    # 2. Per-phase completion_verify
    phase_def = config.phases.get(phase)
    if phase_def and phase_def.completion_triggers:
        params = {"triggers": ", ".join(phase_def.completion_triggers)}
        check_def = ResponseCheckDefinition(
            id=f"completion_verify_{phase}",
            plugin_name="completion_verifier",
            phase=phase,
            params=params,
            prompt=phase_def.verification_prompt or "",
        )
        cls = get_plugin_class("completion_verifier")
        if cls:
            results.append((check_def, cls(params)))

    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_excluded_tools() -> set[str]:
    """Get set of tool names to exclude from tool definitions (rewrite mode)."""
    config = _get_config()
    return set(config.common.excluded_tools)


def get_runtime_value(label: str) -> str:
    """Get a runtime text value by playbook.md label (empty string if not set)."""
    config = _get_config()
    return config.common.runtime_values.get(label, "")


def get_sampling_params() -> SamplingConfig:
    """Get sampling parameters from playbook.md SAMPLING config."""
    config = _get_config()
    return config.common.sampling


def get_strip_think_tags() -> bool:
    """Whether to strip <think>...</think> tags from response content."""
    config = _get_config()
    return config.common.strip_think_tags


def get_critical_prefix() -> str:
    """Get the critical prefix (common rules) to place at the beginning of system prompt."""
    config = _get_config()
    return "\n".join(config.common.prompt_rules)


def get_phase_prompt(phase: str) -> str:
    """Get the prompt for a specific phase (with auto-generated completion section)."""
    config = _get_config()
    phase_def = config.phases.get(phase)
    if phase_def is None:
        phase_def = config.phases.get(config.default_phase)
    if phase_def is None:
        return ""
    return phase_def.prompt


def get_phase_name(phase: str) -> str:
    """Get display name for a phase."""
    config = _get_config()
    phase_def = config.phases.get(phase)
    return phase_def.name if phase_def else phase


def detect_phase_switch(text: str) -> str | None:
    """Detect phase switch keyword in text.

    When multiple phase keywords appear in the same text, the one with the
    latest position wins.  e.g. "計画フェーズ完了…実装フェーズに進む" →
    "実装フェーズ" appears later → returns implementation.
    """
    config = _get_config()
    text_lower = text.lower()

    best_phase: str | None = None
    best_pos: int = -1

    for phase_id, phase_def in config.phases.items():
        for kw in phase_def.keywords:
            pos = text_lower.rfind(kw.lower())
            if pos != -1 and pos > best_pos:
                best_pos = pos
                best_phase = phase_id

    return best_phase


def detect_phase_from_messages(messages: list) -> str:
    """
    Scan all messages to find the last phase switch.
    Returns the current phase (default: "normal").
    """
    current_phase = "normal"

    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role", "")
            content = msg.get("content", "")
        else:
            role = getattr(msg, "role", "")
            content = getattr(msg, "content", "")

        if role != "user":
            continue

        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            if content:
                first_block = content[0]
                logger.info(
                    f"Phase detection - first block type: {type(first_block).__name__}, "
                    f"block: {str(first_block)[:200]}"
                )
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        text += block.get("text", "") + " "
                    elif block.get("type") == "tool_result":
                        tr_content = block.get("content", "")
                        if isinstance(tr_content, str):
                            text += tr_content + " "
                elif hasattr(block, "type"):
                    if block.type == "text":
                        text += getattr(block, "text", "") + " "
                    elif block.type == "tool_result":
                        tr_content = getattr(block, "content", "")
                        if isinstance(tr_content, str):
                            text += tr_content + " "

        logger.info(
            f"Phase detection - role={role}, content_type={type(content).__name__}, "
            f"text_len={len(text)}"
        )
        if text:
            logger.info(f"Phase detection - text: {text[:200]}")

        detected = detect_phase_switch(text)
        if detected:
            logger.info(f"Phase detected: {detected}")
            current_phase = detected

    return current_phase


def list_phases() -> list[dict]:
    """List all available phases with descriptions."""
    config = _get_config()
    return [
        {"id": pid, "name": p.name, "description": p.prompt[:60]}
        for pid, p in config.phases.items()
    ]


def get_completion_markers(phase: str) -> list[str]:
    """Get completion markers for a phase — derived from phase definition."""
    config = _get_config()
    phase_def = config.phases.get(phase)
    if phase_def and phase_def.completion_triggers:
        return phase_def.completion_triggers
    return []


def get_verification_prompt(phase: str) -> str | None:
    """Get verification prompt for a phase — derived from phase definition."""
    config = _get_config()
    phase_def = config.phases.get(phase)
    if phase_def:
        return phase_def.verification_prompt
    return None


# Backward compatibility alias
def get_phase_config() -> UnifiedConfig:
    """Get the unified config (backward-compatible name)."""
    return _get_config()
