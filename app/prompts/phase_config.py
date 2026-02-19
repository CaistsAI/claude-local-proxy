"""
Phase configuration loader — reads phase definitions from a single Markdown file.

File format (app/prompts/phases/phases.md):
  # Common           → common prefix (prompt text follows immediately)
  # Phase: {id}      → phase definition (metadata lines → --- → prompt body)
  # Verification: {id} → verification prompt (prompt text follows immediately)

Metadata keys (under # Phase):
  - name (required)
  - keywords (required, comma-separated)
  - completion, deliverable, choices, completion_markers (optional)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

PHASES_MD_PATH = Path(__file__).parent / "phases" / "phases.md"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class PhaseDefinition:
    id: str
    name: str
    keywords: list[str]
    prompt: str  # core body + auto-generated completion section
    completion: str | None = None
    deliverable: str | None = None
    choices: list[str] = field(default_factory=list)
    completion_markers: list[str] = field(default_factory=list)
    verification_prompt: str | None = None


@dataclass
class PhaseConfig:
    common_prefix: str
    default_phase: str  # "normal"
    phases: dict[str, PhaseDefinition] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

_HEADER_RE = re.compile(r"^#\s+(.+)$")


def _parse_csv(value: str) -> list[str]:
    """Split a comma-separated value string, stripping whitespace."""
    return [v.strip() for v in value.split(",") if v.strip()]


def _build_completion_section(phase: PhaseDefinition) -> str:
    """Generate the completion banner + AskUserQuestion block."""
    if not phase.completion:
        return ""

    lines = [
        "",
        "### フェーズ完了",
        "",
        "Output this banner:",
        f"===== {phase.completion} =====",
    ]
    if phase.deliverable:
        lines.append(phase.deliverable)
    lines.append("=" * (len(f"===== {phase.completion} =====") ))
    lines.append("")
    if phase.choices:
        lines.append("Then call AskUserQuestion tool to let the user choose:")
        for choice in phase.choices:
            lines.append(f"- {choice}")
    return "\n".join(lines)


def parse_phases_md(text: str) -> PhaseConfig:
    """Parse the phases.md content into a PhaseConfig."""
    config = PhaseConfig(common_prefix="", default_phase="normal")

    # Split into sections by top-level headers (# ...)
    sections: list[tuple[str, str]] = []  # (header_text, body)
    current_header = ""
    current_lines: list[str] = []

    for line in text.split("\n"):
        m = _HEADER_RE.match(line)
        if m:
            # Save previous section
            if current_header or current_lines:
                sections.append((current_header, "\n".join(current_lines)))
            current_header = m.group(1).strip()
            current_lines = []
        else:
            current_lines.append(line)

    # Save last section
    if current_header or current_lines:
        sections.append((current_header, "\n".join(current_lines)))

    # Temporary storage for verification prompts
    verifications: dict[str, str] = {}

    for header, body in sections:
        header_lower = header.lower()

        if header_lower == "common":
            config.common_prefix = body.strip()

        elif header_lower.startswith("phase:"):
            phase_id = header.split(":", 1)[1].strip().lower()
            _parse_phase_section(config, phase_id, body)

        elif header_lower.startswith("verification:"):
            target_phase = header.split(":", 1)[1].strip().lower()
            verifications[target_phase] = body.strip()

    # Attach verification prompts to their phases
    for phase_id, v_prompt in verifications.items():
        if phase_id in config.phases:
            config.phases[phase_id].verification_prompt = v_prompt

    # Auto-generate completion sections
    for phase in config.phases.values():
        if phase.completion:
            completion_section = _build_completion_section(phase)
            phase.prompt = phase.prompt.rstrip() + "\n" + completion_section

    return config


def _parse_phase_section(config: PhaseConfig, phase_id: str, body: str) -> None:
    """Parse a single phase section (metadata + --- + prompt body)."""
    lines = body.split("\n")

    metadata: dict[str, str] = {}
    prompt_lines: list[str] = []
    found_separator = False

    for line in lines:
        if not found_separator:
            stripped = line.strip()
            if stripped == "---":
                found_separator = True
                continue
            # Parse "- key: value"
            meta_match = re.match(r"^-\s+(\w+)\s*:\s*(.+)$", stripped)
            if meta_match:
                metadata[meta_match.group(1).strip()] = meta_match.group(2).strip()
            # Skip blank lines before separator
        else:
            prompt_lines.append(line)

    name = metadata.get("name", phase_id)
    keywords = _parse_csv(metadata.get("keywords", ""))
    completion = metadata.get("completion")
    deliverable = metadata.get("deliverable")
    choices = _parse_csv(metadata.get("choices", ""))
    completion_markers = _parse_csv(metadata.get("completion_markers", ""))

    prompt_text = "\n".join(prompt_lines).strip()

    phase = PhaseDefinition(
        id=phase_id,
        name=name,
        keywords=keywords,
        prompt=prompt_text,
        completion=completion,
        deliverable=deliverable,
        choices=choices,
        completion_markers=completion_markers,
    )
    config.phases[phase_id] = phase


# ---------------------------------------------------------------------------
# Singleton loader
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_phase_config() -> PhaseConfig:
    """Load and cache the phase configuration from phases.md."""
    md_path = PHASES_MD_PATH
    if not md_path.exists():
        logger.error(f"Phase config not found: {md_path}")
        # Return minimal fallback
        return PhaseConfig(common_prefix="", default_phase="normal")

    text = md_path.read_text(encoding="utf-8")
    config = parse_phases_md(text)
    logger.info(
        f"Loaded {len(config.phases)} phases from {md_path}: "
        f"{list(config.phases.keys())}"
    )
    return config


def reload_phase_config() -> PhaseConfig:
    """Force-reload the phase configuration (clears cache)."""
    get_phase_config.cache_clear()
    return get_phase_config()


# ---------------------------------------------------------------------------
# Public API (same signatures as the old phase_prompts.py)
# ---------------------------------------------------------------------------

def get_critical_prefix() -> str:
    """Get the critical prefix to place at the beginning of system prompt."""
    return get_phase_config().common_prefix


def get_phase_prompt(phase: str) -> str:
    """Get the prompt for a specific phase (with auto-generated completion section)."""
    config = get_phase_config()
    phase_def = config.phases.get(phase)
    if phase_def is None:
        # Fall back to normal phase
        phase_def = config.phases.get(config.default_phase)
    if phase_def is None:
        return ""
    return phase_def.prompt


def get_phase_name(phase: str) -> str:
    """Get display name for a phase."""
    config = get_phase_config()
    phase_def = config.phases.get(phase)
    return phase_def.name if phase_def else phase


def detect_phase_switch(text: str) -> str | None:
    """Detect phase switch keyword in text. Returns phase id if found, None otherwise."""
    config = get_phase_config()
    text_lower = text.lower()

    for phase_id, phase_def in config.phases.items():
        for kw in phase_def.keywords:
            if kw.lower() in text_lower:
                return phase_id
    return None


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
    config = get_phase_config()
    return [
        {"id": pid, "name": p.name, "description": p.prompt[:60]}
        for pid, p in config.phases.items()
    ]


def get_completion_markers(phase: str) -> list[str]:
    """Get completion markers for a phase (used for auto-verification triggering)."""
    config = get_phase_config()
    phase_def = config.phases.get(phase)
    return phase_def.completion_markers if phase_def else []


def get_verification_prompt(phase: str) -> str | None:
    """Get verification prompt for a phase."""
    config = get_phase_config()
    phase_def = config.phases.get(phase)
    return phase_def.verification_prompt if phase_def else None
