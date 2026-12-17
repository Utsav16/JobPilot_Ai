#!/usr/bin/env bash
# One JobPilot agent cycle, then (optionally) one Claude Code brain cycle. Logs go to data/logs/.
#
#   scripts/agent_cycle.sh [--with-claude] [--offline] [--timeout MINUTES] [--max-turns N]
#
# 1. Runs `python -I -m jobpilot agent run --once` from worker/ with the repository venv
#    (.venv/bin/python on macOS/Linux, .venv/Scripts/python.exe on Windows Git Bash; JOBPILOT_PYTHON overrides).
# 2. With --with-claude (and only if the kill switch data/STOP is absent and `claude` is installed), runs the
#    project command /jp-cycle headless with only the jobpilot MCP server from .mcp.json and only the tools listed
#    below. Those tools read, propose lessons and queue agent work; none approves, sends, submits or changes
#    settings. This script never passes --dangerously-skip-permissions or a bypass permission mode. The Claude run
#    is stopped after --timeout minutes (default 15).
#
# On macOS/Linux point .mcp.json at the Unix venv first: export JOBPILOT_PYTHON="$PWD/.venv/bin/python".
# cron example (every 30 minutes):  */30 * * * * /path/to/jobpilot/scripts/agent_cycle.sh --with-claude
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WITH_CLAUDE=0
OFFLINE=""
TIMEOUT_MIN=15
MAX_TURNS=30
while [ $# -gt 0 ]; do
  case "$1" in
    --with-claude) WITH_CLAUDE=1 ;;
    --offline) OFFLINE="--offline" ;;
    --timeout) shift; TIMEOUT_MIN="${1:?--timeout needs minutes}" ;;
    --max-turns) shift; MAX_TURNS="${1:?--max-turns needs a number}" ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 64 ;;
  esac
  shift
done
case "$TIMEOUT_MIN$MAX_TURNS" in *[!0-9]*) echo "--timeout and --max-turns take whole numbers" >&2; exit 64 ;; esac

if [ -n "${JOBPILOT_PYTHON:-}" ]; then
  PY="$JOBPILOT_PYTHON"
elif [ -x "$REPO/.venv/bin/python" ]; then
  PY="$REPO/.venv/bin/python"
else
  PY="$REPO/.venv/Scripts/python.exe"
fi
LOG_DIR="$REPO/data/logs"
mkdir -p "$LOG_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
LOG="$LOG_DIR/agent_cycle-$STAMP.log"
log() { printf '%s %s\n' "$(date +%Y-%m-%dT%H:%M:%S%z)" "$*" >>"$LOG"; }

# The jobpilot tools /jp-cycle may use (keep in sync with .claude/commands/jp-cycle.md).
ALLOWED_TOOLS="mcp__jobpilot__agent_status,mcp__jobpilot__next_up,mcp__jobpilot__list_opportunities,\
mcp__jobpilot__opportunity_detail,mcp__jobpilot__list_lessons,mcp__jobpilot__get_playbook,\
mcp__jobpilot__propose_lesson,mcp__jobpilot__queue_task"

if [ ! -x "$PY" ] && [ ! -f "$PY" ]; then
  log "python not found at $PY (create the venv, or set JOBPILOT_PYTHON)"
  exit 2
fi

# ---- 1. one agent cycle
log "agent cycle: start"
agent_code=0
(cd "$REPO/worker" && PYTHONIOENCODING=utf-8 "$PY" -I -m jobpilot agent run --once ${OFFLINE:+"$OFFLINE"}) \
  >>"$LOG" 2>&1 || agent_code=$?
log "agent cycle: exit code $agent_code"

# ---- 2. optional Claude Code brain cycle
[ "$WITH_CLAUDE" -eq 1 ] || exit "$agent_code"
if [ -e "$REPO/data/STOP" ]; then
  log "claude: skipped (kill switch data/STOP is present)"
  exit "$agent_code"
fi
if ! command -v claude >/dev/null 2>&1; then
  log "claude: skipped (Claude Code CLI not found on PATH)"
  exit "$agent_code"
fi

OUT="$LOG_DIR/claude_cycle-$STAMP.log"
log "claude: start (timeout ${TIMEOUT_MIN} min, max turns ${MAX_TURNS})"
cd "$REPO"
CLAUDE_CMD=(claude -p "/jp-cycle" --mcp-config .mcp.json --strict-mcp-config --allowedTools "$ALLOWED_TOOLS"
            --max-turns "$MAX_TURNS" --output-format text)
claude_code=0
if command -v timeout >/dev/null 2>&1; then
  timeout --signal=TERM "${TIMEOUT_MIN}m" "${CLAUDE_CMD[@]}" >>"$OUT" 2>&1 || claude_code=$?
else
  # No GNU timeout (stock macOS): a watchdog stops the run after TIMEOUT_MIN minutes.
  "${CLAUDE_CMD[@]}" >>"$OUT" 2>&1 &
  claude_pid=$!
  ( sleep $((TIMEOUT_MIN * 60)); kill -TERM "$claude_pid" 2>/dev/null ) &
  watchdog=$!
  wait "$claude_pid" || claude_code=$?
  kill "$watchdog" 2>/dev/null || true
  [ "$claude_code" -eq 143 ] && claude_code=124
fi
if [ "$claude_code" -eq 124 ]; then
  log "claude: timed out after ${TIMEOUT_MIN} min and was stopped"
  exit 124
fi
log "claude: exit code $claude_code (output in $(basename "$OUT"))"
exit "$agent_code"
