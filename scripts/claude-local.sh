#!/usr/bin/env bash
# Claude Code with local proxy (claude-local-proxy)
# Usage: claude-local.sh [claude options...]
# Example: claude-local.sh --continue
#          claude-local.sh -p "hello"

export ANTHROPIC_BASE_URL="http://localhost:8082"
export CLAUDE_CODE_DISABLE_1M_CONTEXT=true

exec claude "$@"
