[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$DbPath = "data\job_hunt.db"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$ApiScript = Join-Path $RepoRoot "scripts\run_api_server.py"
$EnvFile = Join-Path $RepoRoot ".env"

if (-not (Test-Path $PythonExe)) {
    throw "Virtual environment Python not found at $PythonExe"
}
if (-not (Test-Path $ApiScript)) {
    throw "API entrypoint not found at $ApiScript"
}

$n8nCmd = Get-Command "n8n" -ErrorAction SilentlyContinue
if ($null -eq $n8nCmd) {
    throw "'n8n' CLI not found on PATH. Install n8n globally before running."
}

$dotEnv = @{}
if (Test-Path $EnvFile) {
    foreach ($rawLine in (Get-Content -Path $EnvFile -Encoding UTF8)) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#")) { continue }
        $idx = $line.IndexOf("=")
        if ($idx -le 0) { continue }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
            if ($val.Length -ge 2) {
                $val = $val.Substring(1, $val.Length - 2)
            }
        }
        $dotEnv[$key] = $val
    }
}

$apiHost = if ($dotEnv.ContainsKey("LOCAL_API_HOST") -and $dotEnv["LOCAL_API_HOST"]) {
    $dotEnv["LOCAL_API_HOST"]
} elseif ($env:LOCAL_API_HOST) {
    $env:LOCAL_API_HOST
} else {
    "127.0.0.1"
}

$apiPort = if ($dotEnv.ContainsKey("LOCAL_API_PORT") -and $dotEnv["LOCAL_API_PORT"]) {
    $dotEnv["LOCAL_API_PORT"]
} elseif ($env:LOCAL_API_PORT) {
    $env:LOCAL_API_PORT
} else {
    "8787"
}

$apiToken = if ($dotEnv.ContainsKey("LOCAL_API_TOKEN") -and $dotEnv["LOCAL_API_TOKEN"]) {
    $dotEnv["LOCAL_API_TOKEN"]
} else {
    $env:LOCAL_API_TOKEN
}

$telegramChatId = if ($dotEnv.ContainsKey("TELEGRAM_CHAT_ID") -and $dotEnv["TELEGRAM_CHAT_ID"]) {
    $dotEnv["TELEGRAM_CHAT_ID"]
} else {
    $env:TELEGRAM_CHAT_ID
}

$telegramBotToken = if ($dotEnv.ContainsKey("TELEGRAM_BOT_TOKEN") -and $dotEnv["TELEGRAM_BOT_TOKEN"]) {
    $dotEnv["TELEGRAM_BOT_TOKEN"]
} else {
    $env:TELEGRAM_BOT_TOKEN
}

if ([string]::IsNullOrWhiteSpace($apiToken) -or $apiToken.Length -lt 16) {
    throw "LOCAL_API_TOKEN must be set (>= 16 characters) in .env or environment."
}
if ([string]::IsNullOrWhiteSpace($telegramChatId)) {
    Write-Warning "TELEGRAM_CHAT_ID is not set; Telegram nodes in n8n will fail until configured."
}
if ([string]::IsNullOrWhiteSpace($telegramBotToken)) {
    Write-Warning "TELEGRAM_BOT_TOKEN is not set; local Telegram button polling (/telegram/poll-callbacks) and PDF delivery will return HTTP 503 until configured in .env."
}

if ($CheckOnly) {
    Write-Output "Preflight OK | host=$apiHost port=$apiPort token_len=$($apiToken.Length) telegram_set=$(-not [string]::IsNullOrWhiteSpace($telegramChatId)) telegram_bot_token_set=$(-not [string]::IsNullOrWhiteSpace($telegramBotToken)) n8n=$($n8nCmd.Source)"
    exit 0
}

$env:N8N_BLOCK_ENV_ACCESS_IN_NODE = "false"
if (-not [string]::IsNullOrWhiteSpace($telegramChatId)) {
    $env:TELEGRAM_CHAT_ID = $telegramChatId
}

$apiProc = $null
try {
    Write-Output "Starting loopback Python API on http://${apiHost}:${apiPort} ..."
    $apiProc = Start-Process -FilePath $PythonExe `
        -ArgumentList @("scripts\run_api_server.py", "--db", $DbPath, "--host", $apiHost, "--port", $apiPort) `
        -WorkingDirectory $RepoRoot `
        -PassThru `
        -NoNewWindow

    $healthUrl = "http://${apiHost}:${apiPort}/health"
    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        if ($apiProc.HasExited) {
            throw "Python API process exited prematurely with code $($apiProc.ExitCode)."
        }
        try {
            $resp = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
            if ($resp.status -eq "ok") {
                $healthy = $true
                break
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $healthy) {
        throw "Timed out waiting for Python API health check at $healthUrl"
    }

    Write-Output "Python API healthy at $healthUrl. Launching n8n at http://localhost:5678 (Ctrl+C to stop both)..."
    Push-Location $RepoRoot
    try {
        & $n8nCmd.Source start
    } finally {
        Pop-Location
    }
} finally {
    if ($null -ne $apiProc -and -not $apiProc.HasExited) {
        Write-Output "Stopping Python API process (PID $($apiProc.Id))..."
        Stop-Process -Id $apiProc.Id -Force -ErrorAction SilentlyContinue
    }
}
