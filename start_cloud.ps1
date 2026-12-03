[CmdletBinding()]
param(
    [switch]$Reload,
    [switch]$SkipNotificationWorker,
    [switch]$StartNotificationWorker,
    [int]$Port = 8000,
    [string]$BindAddress = "0.0.0.0"
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$redisContainer = "smart-campus-redis"
$harakaContainer = "smart-campus-haraka"
$harakaImage = "smart-campus-haraka:local"
$envFile = Join-Path $repoRoot "cloud\dashboard\backend\.env"

function Stop-WithMessage([string]$Message) {
    Write-Error $Message
    exit 1
}

if (-not (Test-Path -LiteralPath $python)) {
    Stop-WithMessage "The project virtual environment was not found. Create it first with: python -m venv .venv"
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Stop-WithMessage "Docker CLI was not found. Install/start Docker Desktop, then run .\start_cloud.ps1 again."
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "Docker Desktop is not running. Start Docker Desktop, wait until it is ready, then retry."
}

$containerNames = @(docker ps -a --filter "name=^$redisContainer`$" --format "{{.Names}}")
if ($containerNames -notcontains $redisContainer) {
    Write-Host "Creating local Redis container..." -ForegroundColor Cyan
    docker run -d --name $redisContainer -p "127.0.0.1:6379:6379" --restart unless-stopped redis:7-alpine | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "Redis container creation failed. Check Docker Desktop and whether port 6379 is already in use."
    }
} else {
    $runningNames = @(docker ps --filter "name=^$redisContainer`$" --format "{{.Names}}")
    if ($runningNames -notcontains $redisContainer) {
        Write-Host "Starting existing Redis container..." -ForegroundColor Cyan
        docker start $redisContainer | Out-Host
        if ($LASTEXITCODE -ne 0) {
            Stop-WithMessage "The existing Redis container could not be started."
        }
    }
}

$redisReady = $false
for ($attempt = 1; $attempt -le 15; $attempt++) {
    $ping = docker exec $redisContainer redis-cli ping 2>$null
    if ($LASTEXITCODE -eq 0 -and $ping -match "PONG") {
        $redisReady = $true
        break
    }
    Start-Sleep -Milliseconds 500
}
if (-not $redisReady) {
    Stop-WithMessage "Redis did not become ready. Check: docker logs $redisContainer"
}

# Notifications relay through the self-hosted Haraka SMTP service in cloud/haraka.
# Start a local Haraka container when no external HARAKA_HOST is configured.
$harakaHost = $env:HARAKA_HOST
if (-not $harakaHost -and (Test-Path -LiteralPath $envFile)) {
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match '^\s*HARAKA_HOST\s*=\s*(.*?)\s*$') {
            $harakaHost = $matches[1].Trim()
            break
        }
    }
}

if (-not $harakaHost -or $harakaHost -eq "127.0.0.1" -or $harakaHost -eq "localhost") {
    $harakaPort = if ($env:HARAKA_PORT) { [int]$env:HARAKA_PORT } else { 2525 }
    $harakaReady = Test-NetConnection -ComputerName 127.0.0.1 -Port $harakaPort -WarningAction SilentlyContinue
    if (-not $harakaReady.TcpTestSucceeded) {
        $harakaNames = @(docker ps -a --filter "name=^$harakaContainer`$" --format "{{.Names}}")
        if ($harakaNames -notcontains $harakaContainer) {
            Write-Host "Building local Haraka SMTP relay image from cloud/haraka..." -ForegroundColor Cyan
            docker build -t $harakaImage (Join-Path $repoRoot "cloud\haraka") | Out-Host
            if ($LASTEXITCODE -ne 0) {
                Stop-WithMessage "Haraka image build failed. Check cloud\haraka\Dockerfile."
            }
            Write-Host "Creating local Haraka SMTP relay container..." -ForegroundColor Cyan
            docker run -d --name $harakaContainer -p "127.0.0.1:${harakaPort}:2525" -e "HARAKA_DELIVERY_MODE=sink" --restart unless-stopped $harakaImage | Out-Host
            if ($LASTEXITCODE -ne 0) {
                Stop-WithMessage "Haraka container creation failed. Check whether port $harakaPort is already in use."
            }
        } else {
            $runningHaraka = @(docker ps --filter "name=^$harakaContainer`$" --format "{{.Names}}")
            if ($runningHaraka -notcontains $harakaContainer) {
                Write-Host "Starting existing Haraka SMTP relay container..." -ForegroundColor Cyan
                docker start $harakaContainer | Out-Host
                if ($LASTEXITCODE -ne 0) {
                    Stop-WithMessage "The existing Haraka container could not be started."
                }
            }
        }
    }

    $harakaReady = $false
    for ($attempt = 1; $attempt -le 20; $attempt++) {
        $harakaReady = Test-NetConnection -ComputerName 127.0.0.1 -Port $harakaPort -WarningAction SilentlyContinue
        if ($harakaReady.TcpTestSucceeded) { break }
        Start-Sleep -Seconds 1
    }
    if (-not $harakaReady.TcpTestSucceeded) {
        Stop-WithMessage "Haraka did not become ready on port $harakaPort. Check: docker logs $harakaContainer"
    }
    if (-not $env:HARAKA_HOST) { $env:HARAKA_HOST = "127.0.0.1" }
    if (-not $env:HARAKA_PORT) { $env:HARAKA_PORT = $harakaPort.ToString() }
}

# This launcher is for local development. Point the config loader at a
# development-only path so an old production secret store cannot override the
# checked-out development .env file. Development credentials remain untracked.
$developmentSecretPath = Join-Path $env:USERPROFILE ".smart-campus-cloud\development-secrets.env"
$env:CLOUD_SECRET_STORE_PATH = $developmentSecretPath
$env:APP_ENV = "development"
$env:COOKIE_SECURE = "false"

# Read only connection coordinates from the backend .env for an early, clear
# failure. Passwords and other secrets are never printed by this script.
$dbHost = "localhost"
$dbPort = 3306
if (Test-Path -LiteralPath $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match '^\s*DB_HOST\s*=\s*(.*?)\s*$') { $dbHost = $matches[1].Trim() }
        if ($line -match '^\s*DB_PORT\s*=\s*(\d+)\s*$') { $dbPort = [int]$matches[1] }
    }
}
$dbTest = Test-NetConnection -ComputerName $dbHost -Port $dbPort -WarningAction SilentlyContinue
if (-not $dbTest.TcpTestSucceeded) {
    Stop-WithMessage "MySQL is not reachable at ${dbHost}:${dbPort}. Start MySQL and verify cloud\dashboard\backend\.env."
}

Write-Host "Preparing the cloud database (safe to repeat)..." -ForegroundColor Cyan
& $python (Join-Path $repoRoot "cloud\dashboard\backend\scripts\prepare_cloud.py")
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "Cloud database preparation failed. No backend process was started."
}

$uvicornArgs = @(
    "-m", "uvicorn",
    "cloud.dashboard.backend.app.main:app",
    "--host", $BindAddress,
    "--port", $Port.ToString()
)
$env:PYTHONPATH = "$repoRoot\cloud\dashboard\backend;$repoRoot\cloud;$repoRoot\mapping_and_notification\ai-services"

if ($Reload) {
    $uvicornArgs += @("--reload", "--reload-dir", (Join-Path $repoRoot "cloud"))
}

Write-Host "Unified Smart Campus Cloud backend is starting at http://$BindAddress`:$Port" -ForegroundColor Green
Write-Host "Dashboard: http://localhost`:$Port/dashboard/" -ForegroundColor Green
Write-Host "Press Ctrl+C to stop the cloud backend."
& $python @uvicornArgs
exit $LASTEXITCODE
