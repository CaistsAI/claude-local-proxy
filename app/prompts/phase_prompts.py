"""
Phase prompts — backward-compatible re-export layer.

All configuration is now loaded from app/prompts/phases/playbook.md
via the phase_config module.  This file re-exports the public API so
that existing imports continue to work without changes.
"""

from app.prompts.phase_config import (  # noqa: F401
    detect_phase_from_messages,
    detect_phase_switch,
    get_completion_markers,
    get_critical_prefix,
    get_phase_config,
    get_phase_name,
    get_phase_prompt,
    get_response_checks,
    get_tool_checks_for,
    get_verification_prompt,
    list_phases,
    reload_phase_config,
)
