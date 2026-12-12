<#
Promote an already tested candidate EXE to the live ports.

The candidate is first started against a sanitized copy of the real database
on isolated ports. The live service is stopped only after that preflight
passes. Any failure after the switch starts restores the supplied backup EXE
and starts the previous version.
#>

param(
  [Parameter(Mandatory = $true)]
  [string]$CandidateExe,
  [Parameter(Mandatory = $true)]
  [string]$BackupExe,
  [string]$LiveDb = (Join-Path $env:APPDATA "ha-gateway\ha-gateway.db"),
  [int]$LiveGatewayPort = 10110,
  [int]$LiveWebPort = 10111,
  [int]$PreflightGatewayPort = 10410,
  [int]$PreflightWebPort = 10411,
  [int]$ReadyTimeoutSec = 60,
  [int]$StableSec = 5
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LiveExe = Join-Path $Root "dist\HA-Gateway.exe"
$LogDir = Join-Path $Root "tmp\promote"
$LogPath = Join-Path $LogDir "promote.log"
$StatusPath = Join-Path $LogDir "promote-status.json"
$PreflightHelper = Join-Path $Root "promote_preflight.py"
$Python = (Get-Command python -ErrorAction Stop).Source
$RunId = "{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), ([guid]::NewGuid().ToString("N").Substring(0, 8))
$Work = Join-Path ([IO.Path]::GetTempPath()) ("ha-promote-" + $RunId)

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
New-Item -ItemType Directory -Path $Work -Force | Out-Null

$script:PreflightPid = 0
$script:LivePidsBefore = @()
$script:LiveStopped = $false
$script:CandidateInstalled = $false

$status = [ordered]@{
  run_id = $RunId
  status = "starting"
  stage = "starting"
  message = ""
  started_at = (Get-Date).ToString("o")
  finished_at = $null
  candidate = $null
  candidate_sha256 = $null
  backup = $null
  backup_sha256 = $null
  live_before_sha256 = $null
  live_after_sha256 = $null
  live_pids_before = @()
  live_pids_after = @()
  preflight = "pending"
  rollback = "not_needed"
  failure = $null
  rollback_failure = $null
}

function Say([string]$Message) {
  $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"), $Message
  Write-Host $line
  Add-Content -LiteralPath $LogPath -Value $line -Encoding utf8
}

function Save-Status {
  $status.started_at = $status.started_at
  $tmp = $StatusPath + ".tmp"
  $json = $status | ConvertTo-Json -Depth 8
  [IO.File]::WriteAllText($tmp, $json, [Text.UTF8Encoding]::new($false))
  [IO.File]::Move($tmp, $StatusPath, $true)
}

function Set-Stage([string]$Name, [string]$Message) {
  $status.status = $Name
  $status.stage = $Name
  $status.message = $Message
  Save-Status
  Say ("[{0}] {1}" -f $Name, $Message)
}

function Get-Sha256([string]$Path) {
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant()
}

function Test-Tcp([int]$Port) {
  $client = [Net.Sockets.TcpClient]::new()
  try {
    $task = $client.ConnectAsync("127.0.0.1", $Port)
    if (-not $task.Wait(300)) {
      return $false
    }
    return $client.Connected
  } catch {
    return $false
  } finally {
    $client.Dispose()
  }
}

function Get-PortOwner([int]$Port) {
  $pattern = (":{0}\s+\S+\s+LISTENING\s+(\d+)" -f $Port)
  $hit = netstat -ano -p tcp | Select-String -Pattern $pattern | Select-Object -First 1
  if ($hit -and $hit.Matches.Count -gt 0) {
    return [int]$hit.Matches[0].Groups[1].Value
  }
  return 0
}

function Wait-TcpState([int]$Port, [bool]$Open, [int]$TimeoutSec) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if ((Test-Tcp $Port) -eq $Open) {
      return
    }
    Start-Sleep -Milliseconds 250
  }
  $state = if ($Open) { "open" } else { "closed" }
  throw "Timed out waiting for port $Port to become $state"
}

function Stop-Tree([int]$ProcessId) {
  if ($ProcessId -le 0) {
    return
  }
  $processes = @(
    Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
      Where-Object {
        if ($_.Id -eq $ProcessId) {
          $true
        } else {
          try {
            [IO.Path]::GetFullPath($_.Path).Equals(
              [IO.Path]::GetFullPath($CandidateExe),
              [StringComparison]::OrdinalIgnoreCase
            )
          } catch {
            $false
          }
        }
      }
  )
  if ($processes.Count -eq 0) {
    return
  }
  foreach ($proc in $processes) {
    Say ("Stopping process tree PID={0} ({1})" -f $proc.Id, $proc.ProcessName)
    try {
      $proc.Kill($true)
      $proc.WaitForExit(5000) | Out-Null
    } catch {
      Say ("Process.Kill failed: " + $_.Exception.Message)
    }
  }
}

function Stop-AllGatewayProcesses {
  $procs = @(Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue)
  foreach ($proc in ($procs | Sort-Object StartTime -Descending)) {
    Stop-Tree $proc.Id
  }
}

function Wait-NoGatewayProcesses([int]$TimeoutSec = 20) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue)) {
      return
    }
    Start-Sleep -Milliseconds 250
  }
  throw "HA-Gateway processes did not exit"
}

function Get-Json([string]$Url, [int]$TimeoutSec = 10) {
  $client = [Net.Http.HttpClient]::new()
  $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
  try {
    $response = $client.GetAsync($Url).GetAwaiter().GetResult()
    $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    $code = [int]$response.StatusCode
    $response.Dispose()
    if ($code -lt 200 -or $code -ge 300) {
      throw "GET $Url returned HTTP $code`: $body"
    }
    return ($body | ConvertFrom-Json -Depth 64)
  } finally {
    $client.Dispose()
  }
}

function Wait-State([string]$BaseUrl, [int]$TimeoutSec) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  $last = ""
  while ((Get-Date) -lt $deadline) {
    try {
      $state = Get-Json ($BaseUrl + "/api/state") 4
      if ($state) {
        return $state
      }
    } catch {
      $last = $_.Exception.Message
    }
    Start-Sleep -Milliseconds 300
  }
  throw "Timed out waiting for $BaseUrl/api/state: $last"
}

function Start-LiveExe {
  $environment = @{
    HA_GATEWAY_NO_BROWSER = "1"
  }
  $proc = Start-Process -FilePath $LiveExe `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -Environment $environment `
    -PassThru
  $deadline = (Get-Date).AddSeconds(10)
  while ((Get-Date) -lt $deadline) {
    if ((Test-Tcp $LiveGatewayPort) -and (Test-Tcp $LiveWebPort)) {
      return $proc
    }
    if ($proc.HasExited) {
      throw "Live EXE exited during startup with code $($proc.ExitCode)"
    }
    Start-Sleep -Milliseconds 250
  }
  return $proc
}

function Verify-Live {
  Wait-TcpState $LiveGatewayPort $true $ReadyTimeoutSec
  Wait-TcpState $LiveWebPort $true $ReadyTimeoutSec
  $base = "http://127.0.0.1:$LiveWebPort"
  $state = Wait-State $base 30
  if (-not $state.running) {
    throw "Live state reports running=false"
  }
  if ([int]$state.settings.listen_port -ne $LiveGatewayPort) {
    throw "Live state reports listen_port=$($state.settings.listen_port)"
  }
  if ([int]$state.settings.web_port -ne $LiveWebPort) {
    throw "Live state reports web_port=$($state.settings.web_port)"
  }
  if (@($state.upstreams).Count -lt 1) {
    throw "Live state contains no upstreams"
  }
  $flow = Get-Json ($base + "/api/flow?since=0") 10
  if ($null -eq $flow.metrics.gateway.streaming) {
    throw "Live flow endpoint is missing streaming metrics"
  }
  $deadline = (Get-Date).AddSeconds($StableSec)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 350
    if (-not (Test-Tcp $LiveGatewayPort) -or -not (Test-Tcp $LiveWebPort)) {
      throw "Live service lost a listening port during stabilization"
    }
  }
  return $state
}

function Rollback {
  Set-Stage "rolling_back" "Candidate failed; restoring and starting the previous EXE"
  try {
    Stop-AllGatewayProcesses
    Wait-NoGatewayProcesses 20
    Wait-TcpState $LiveGatewayPort $false 20
    Wait-TcpState $LiveWebPort $false 20

    Copy-Item -LiteralPath $BackupExe -Destination $LiveExe -Force
    if ((Get-Sha256 $LiveExe) -ne $status.backup_sha256) {
      throw "Restored EXE hash mismatch"
    }
    Start-LiveExe | Out-Null
    $state = Verify-Live
    $status.live_after_sha256 = Get-Sha256 $LiveExe
    $status.live_pids_after = @(
      Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
        ForEach-Object { [int]$_.Id }
    )
    $status.rollback = "ok"
    $status.status = "rolled_back"
    $status.stage = "rolled_back"
    $status.message = "Previous EXE restored and serving"
    $status.finished_at = (Get-Date).ToString("o")
    Save-Status
    Say "Rollback completed; previous EXE is serving"
    return $state
  } catch {
    $status.rollback = "failed"
    $status.rollback_failure = $_.Exception.Message
    $status.status = "rollback_failed"
    $status.stage = "rollback_failed"
    $status.finished_at = (Get-Date).ToString("o")
    Save-Status
    Say ("ROLLBACK FAILED: " + $_.Exception.Message)
    throw
  }
}

try {
  Save-Status
  Say "Promotion $RunId started"

  $CandidateExe = [IO.Path]::GetFullPath($CandidateExe)
  $BackupExe = [IO.Path]::GetFullPath($BackupExe)
  $LiveDb = [IO.Path]::GetFullPath($LiveDb)
  foreach ($path in @($CandidateExe, $BackupExe, $LiveDb, $PreflightHelper)) {
    if (-not (Test-Path -LiteralPath $path)) {
      throw "Required file is missing: $path"
    }
  }

  $status.candidate = $CandidateExe
  $status.candidate_sha256 = Get-Sha256 $CandidateExe
  $status.backup = $BackupExe
  $status.backup_sha256 = Get-Sha256 $BackupExe
  if ($status.candidate_sha256 -eq $status.backup_sha256) {
    throw "Candidate and backup have the same hash"
  }
  Save-Status

  Set-Stage "preflight" "Validating the candidate against the real database schema"
  if ((Test-Tcp $PreflightGatewayPort) -or (Test-Tcp $PreflightWebPort)) {
    throw "Preflight ports $PreflightGatewayPort/$PreflightWebPort are in use"
  }
  $preflightDb = Join-Path $Work "preflight.db"
  & $Python $PreflightHelper $LiveDb $preflightDb `
    --gateway-port $PreflightGatewayPort `
    --web-port $PreflightWebPort
  if ($LASTEXITCODE -ne 0) {
    throw "Could not create sanitized preflight database"
  }

  $preflightOut = Join-Path $Work "preflight.out.log"
  $preflightErr = Join-Path $Work "preflight.err.log"
  $preflightEnv = @{
    HA_GATEWAY_DB = $preflightDb
    HA_GATEWAY_RELEASE_TEST = "1"
    HA_GATEWAY_NO_BROWSER = "1"
  }
  $preflight = Start-Process -FilePath $CandidateExe `
    -WorkingDirectory $Work `
    -WindowStyle Hidden `
    -Environment $preflightEnv `
    -RedirectStandardOutput $preflightOut `
    -RedirectStandardError $preflightErr `
    -PassThru
  $script:PreflightPid = $preflight.Id
  Wait-TcpState $PreflightGatewayPort $true 40
  Wait-TcpState $PreflightWebPort $true 40
  $preflightState = Wait-State "http://127.0.0.1:$PreflightWebPort" 30
  if (-not $preflightState.running) {
    throw "Preflight state reports running=false"
  }
  if ([int]$preflightState.settings.listen_port -ne $PreflightGatewayPort) {
    throw "Preflight reported the wrong gateway port"
  }
  if (@($preflightState.upstreams).Count -lt 1) {
    throw "Preflight state contains no upstreams"
  }
  $preflightFlow = Get-Json "http://127.0.0.1:$PreflightWebPort/api/flow?since=0" 10
  if ($null -eq $preflightFlow.metrics.gateway.streaming) {
    throw "Preflight flow endpoint is missing streaming metrics"
  }
  Stop-Tree $script:PreflightPid
  $script:PreflightPid = 0
  Wait-TcpState $PreflightGatewayPort $false 20
  Wait-TcpState $PreflightWebPort $false 20
  $status.preflight = "ok"
  Save-Status
  Say "Preflight passed"

  # Candidate readiness can belong to the PyInstaller child process rather
  # than the bootloader PID. Remove only processes launched from this exact
  # candidate path, never an unrelated live instance.
  $leftoverCandidate = @(
    Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
      Where-Object {
        try {
          [IO.Path]::GetFullPath($_.Path).Equals(
            [IO.Path]::GetFullPath($CandidateExe),
            [StringComparison]::OrdinalIgnoreCase
          )
        } catch {
          $false
        }
      }
  )
  foreach ($proc in $leftoverCandidate) {
    Stop-Tree $proc.Id
  }
  Wait-TcpState $PreflightGatewayPort $false 20
  Wait-TcpState $PreflightWebPort $false 20

  Set-Stage "draining" "Waiting for the live service to become idle"
  $deadline = (Get-Date).AddSeconds(30)
  while ((Get-Date) -lt $deadline) {
    $liveState = Get-Json "http://127.0.0.1:$LiveWebPort/api/state" 4
    if ([int]$liveState.metrics.gateway.inflight -eq 0) {
      break
    }
    Start-Sleep -Milliseconds 300
  }
  if ([int]$liveState.metrics.gateway.inflight -ne 0) {
    throw "Live service still has in-flight requests"
  }

  $status.live_before_sha256 = Get-Sha256 $LiveExe
  $livePids = @(
    Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
      ForEach-Object { [int]$_.Id }
  )
  if ($livePids.Count -eq 0) {
    throw "No live HA-Gateway process was found"
  }
  $script:LivePidsBefore = $livePids
  $status.live_pids_before = $livePids
  Save-Status

  Set-Stage "switching" "Stopping the live service and installing the candidate"
  Stop-AllGatewayProcesses
  $script:LiveStopped = $true
  Wait-NoGatewayProcesses 20
  Wait-TcpState $LiveGatewayPort $false 20
  Wait-TcpState $LiveWebPort $false 20

  $staged = Join-Path $Root ("dist\.HA-Gateway." + $RunId + ".new")
  Copy-Item -LiteralPath $CandidateExe -Destination $staged -Force
  Move-Item -LiteralPath $staged -Destination $LiveExe -Force
  $installedHash = Get-Sha256 $LiveExe
  if ($installedHash -ne $status.candidate_sha256) {
    throw "Installed EXE hash mismatch"
  }
  $script:CandidateInstalled = $true

  Start-LiveExe | Out-Null
  $state = Verify-Live
  $status.live_after_sha256 = Get-Sha256 $LiveExe
  $status.live_pids_after = @(
    Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
      ForEach-Object { [int]$_.Id }
  )
  $status.status = "success"
  $status.stage = "complete"
  $status.message = "Candidate promoted and live service verified"
  $status.finished_at = (Get-Date).ToString("o")
  Save-Status
  Say ("Promotion completed; upstream count={0}" -f @($state.upstreams).Count)
  exit 0
} catch {
  $failure = $_.Exception.Message
  $status.failure = $failure
  $status.finished_at = (Get-Date).ToString("o")
  Say ("PROMOTION FAILURE: " + $failure)

  if ($script:PreflightPid -gt 0) {
    Stop-Tree $script:PreflightPid
    $script:PreflightPid = 0
  }

  if ($script:LiveStopped -or $script:CandidateInstalled) {
    try {
      Rollback | Out-Null
      exit 1
    } catch {
      exit 2
    }
  }

  $status.status = "failed"
  $status.stage = "failed"
  $status.message = $failure
  Save-Status
  exit 1
} finally {
  if ($script:PreflightPid -gt 0) {
    Stop-Tree $script:PreflightPid
  }
}
