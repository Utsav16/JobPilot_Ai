<#
.SYNOPSIS
  One JobPilot agent cycle, then (optionally) one Claude Code brain cycle. Logs go to data\logs\.

.DESCRIPTION
  1. Runs `python -I -m jobpilot agent run --once` from worker\ with the repository venv
     (.venv\Scripts\python.exe; set JOBPILOT_PYTHON to use another interpreter).
  2. With -WithClaude (and only if the kill switch data\STOP is absent and `claude` is installed), runs the
     project command /jp-cycle headless:
         claude -p "/jp-cycle" --mcp-config .mcp.json --strict-mcp-config --allowedTools <jobpilot tools>
                --max-turns N --output-format text
     It uses only the jobpilot MCP server from .mcp.json and only the tools listed below. Those tools read, propose
     lessons and queue agent work. None of them approves, sends, submits or changes settings, and this script never
     passes --dangerously-skip-permissions or a bypass permission mode. The Claude run is stopped after
     -ClaudeTimeoutMinutes.

  Schedule it with Task Scheduler (for example every 30 minutes):
      powershell -NoProfile -ExecutionPolicy Bypass -File C:\path\to\jobpilot\scripts\agent_cycle.ps1 -WithClaude

.PARAMETER WithClaude
  Also run the Claude Code brain cycle after the agent cycle.
.PARAMETER Offline
  Pass --offline to the agent cycle (fake LLM, no network) for a dry run.
.PARAMETER ClaudeTimeoutMinutes
  Wall-clock limit for the Claude run (default 15).
.PARAMETER MaxTurns
  Claude's --max-turns (default 30).
#>
[CmdletBinding()]
param(
    [switch]$WithClaude,
    [switch]$Offline,
    [ValidateRange(1, 120)][int]$ClaudeTimeoutMinutes = 15,
    [ValidateRange(1, 200)][int]$MaxTurns = 30
)
$ErrorActionPreference = "Stop"

$Repo = Split-Path -Parent $PSScriptRoot
$Python = if ($env:JOBPILOT_PYTHON) { $env:JOBPILOT_PYTHON } else { Join-Path $Repo ".venv\Scripts\python.exe" }
$LogDir = Join-Path $Repo "data\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$Log = Join-Path $LogDir "agent_cycle-$Stamp.log"

function Write-Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:sszzz"), $Message
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

# The jobpilot tools /jp-cycle may use (keep in sync with .claude/commands/jp-cycle.md). The server has no
# send/approve/submit/settings tool at all; this list is a second fence.
$AllowedTools = @(
    "mcp__jobpilot__agent_status", "mcp__jobpilot__next_up", "mcp__jobpilot__list_opportunities",
    "mcp__jobpilot__opportunity_detail", "mcp__jobpilot__list_lessons", "mcp__jobpilot__get_playbook",
    "mcp__jobpilot__propose_lesson", "mcp__jobpilot__queue_task"
) -join ","

if (-not (Test-Path $Python)) {
    Write-Log "python not found at $Python (create the venv, or set JOBPILOT_PYTHON)"
    exit 2
}

# ---- 1. one agent cycle (stderr is logged, not treated as a script error)
Write-Log "agent cycle: start"
$agentArgs = @("-I", "-m", "jobpilot", "agent", "run", "--once")
if ($Offline) { $agentArgs += "--offline" }
$env:PYTHONIOENCODING = "utf-8"
Push-Location (Join-Path $Repo "worker")
$ErrorActionPreference = "Continue"
try {
    & $Python @agentArgs 2>&1 | ForEach-Object { "$_" } | Add-Content -Path $Log -Encoding UTF8
    $AgentCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = "Stop"
    Pop-Location
}
Write-Log "agent cycle: exit code $AgentCode"

# ---- 2. optional Claude Code brain cycle
if (-not $WithClaude) { exit $AgentCode }
if (Test-Path (Join-Path $Repo "data\STOP")) {
    Write-Log "claude: skipped (kill switch data\STOP is present)"
    exit $AgentCode
}
$Claude = Get-Command claude -ErrorAction SilentlyContinue
if (-not $Claude) {
    Write-Log "claude: skipped (Claude Code CLI not found on PATH)"
    exit $AgentCode
}

$ClaudeOut = Join-Path $LogDir "claude_cycle-$Stamp.out.log"
$ClaudeErr = Join-Path $LogDir "claude_cycle-$Stamp.err.log"
$claudeArgs = @("-p", "/jp-cycle", "--mcp-config", ".mcp.json", "--strict-mcp-config",
                "--allowedTools", $AllowedTools, "--max-turns", "$MaxTurns", "--output-format", "text")
$argLine = ($claudeArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join " "
$file = $Claude.Source
if ($file -match '\.(cmd|bat)$') {
    # npm installs claude.cmd: run it through cmd.exe; /s keeps the quoted path intact even with spaces.
    $argLine = '/d /s /c ""' + $file + '" ' + $argLine + '"'
    $file = $env:ComSpec
}
Write-Log "claude: start (timeout $ClaudeTimeoutMinutes min, max turns $MaxTurns)"
$proc = Start-Process -FilePath $file -ArgumentList $argLine -WorkingDirectory $Repo -NoNewWindow -PassThru `
    -RedirectStandardOutput $ClaudeOut -RedirectStandardError $ClaudeErr
if (-not $proc.WaitForExit($ClaudeTimeoutMinutes * 60 * 1000)) {
    Write-Log "claude: timed out after $ClaudeTimeoutMinutes min; stopping it"
    & taskkill.exe /PID $proc.Id /T /F 2>&1 | Out-Null
    exit 124
}
Write-Log "claude: exit code $($proc.ExitCode) (output in $(Split-Path -Leaf $ClaudeOut))"
exit $AgentCode
