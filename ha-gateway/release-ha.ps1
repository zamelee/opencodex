<#
HA Gateway release pipeline.

This script is deliberately self-contained. It builds a candidate EXE, runs it
on isolated ports against a fake upstream and disposable database, then swaps
the live EXE only after the real gateway has drained. Any failure after the
swap starts stops the candidate and restores the previous EXE.

Run the isolated checks from an independent hidden PowerShell process:

  pwsh -NoProfile -ExecutionPolicy Bypass -File release-ha.ps1

Live switching is opt-in:

  pwsh -NoProfile -ExecutionPolicy Bypass -File release-ha.ps1 -Mode Release
#>

param(
  [ValidateSet("Release", "SelfTestOnly")]
  [string]$Mode = "SelfTestOnly",
  [string]$CandidateExe = "",
  [switch]$SkipBuild,
  [switch]$SkipUnitTests,
  [int]$GatewayPort = 10310,
  [int]$WebPort = 10311,
  [int]$LiveGatewayPort = 10110,
  [int]$LiveWebPort = 10111,
  [int]$DrainTimeoutSec = 30,
  [int]$ReadyTimeoutSec = 45,
  [int]$StableSec = 4,
  [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $Root "dist"
$LiveExe = Join-Path $DistDir "HA-Gateway.exe"
$Spec = Join-Path $Root "HA-Gateway.spec"
$SmokeScript = Join-Path $Root "release_smoke.py"
$TestScript = Join-Path $Root "release_tests.py"
$LogDir = Join-Path $Root "tmp\release"
$LogPath = Join-Path $LogDir "release.log"
$StatusPath = Join-Path $LogDir "release-status.json"
$Python = (Get-Command python -ErrorAction Stop).Source

$RunId = "{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), ([guid]::NewGuid().ToString("N").Substring(0, 8))
$Work = Join-Path ([IO.Path]::GetTempPath()) ("ha-release-" + $RunId)
$BuildDir = Join-Path $Work "build"
$BuildDistDir = Join-Path $Work "dist"
$BackupDir = Join-Path $DistDir "backups"
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$BackupExe = Join-Path $BackupDir ("HA-Gateway.before-" + $Stamp + ".exe")

$TestGatewayPid = 0
$TestUpstreamPid = 0
$LiveStartPid = 0
$LiveStopped = $false
$LiveReplaced = $false
$OldHash = ""
$CandidateHash = ""
$SwitchStartedUtc = $null

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
New-Item -ItemType Directory -Path $Work -Force | Out-Null
New-Item -ItemType Directory -Path $BuildDistDir -Force | Out-Null

$script:Status = [ordered]@{
  run_id = $RunId
  mode = $Mode
  status = "starting"
  stage = "starting"
  message = ""
  started_at = (Get-Date).ToString("o")
  updated_at = (Get-Date).ToString("o")
  finished_at = $null
  pid = $PID
  work_dir = $Work
  log = $LogPath
  backup = $null
  old_sha256 = $null
  candidate_sha256 = $null
  live_sha256 = $null
  candidate_source = $null
  live_pids_before = @()
  live_pids_after = @()
  drain_wait_ms = $null
  downtime_ms = $null
  self_test = "pending"
  unit_tests = "skipped"
  rollback = "not_needed"
  failure = $null
}

function Say([string]$Message) {
  $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"), $Message
  Write-Host $line
  Add-Content -LiteralPath $LogPath -Value $line -Encoding utf8
}

function Save-Status {
  $script:Status.updated_at = (Get-Date).ToString("o")
  $tmp = $StatusPath + ".tmp"
  $json = $script:Status | ConvertTo-Json -Depth 8
  [IO.File]::WriteAllText($tmp, $json, [Text.UTF8Encoding]::new($false))
  [IO.File]::Move($tmp, $StatusPath, $true)
}

function Set-Stage([string]$Status, [string]$Stage, [string]$Message) {
  $script:Status.status = $Status
  $script:Status.stage = $Stage
  $script:Status.message = $Message
  Save-Status
  Say ("[{0}] {1}" -f $Stage, $Message)
}

function Get-FileSha256([string]$Path) {
  return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToUpperInvariant()
}

function Test-TcpOpen([int]$Port, [int]$TimeoutMs = 250) {
  $client = [Net.Sockets.TcpClient]::new()
  try {
    $task = $client.ConnectAsync("127.0.0.1", $Port)
    if (-not $task.Wait($TimeoutMs)) {
      return $false
    }
    return $client.Connected
  } catch {
    return $false
  } finally {
    $client.Dispose()
  }
}

function Wait-TcpState([int]$Port, [bool]$Open, [int]$TimeoutSec, [string]$Label) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if ((Test-TcpOpen $Port) -eq $Open) {
      return
    }
    Start-Sleep -Milliseconds 200
  }
  $state = if ($Open) { "open" } else { "closed" }
  throw ("Timed out waiting for {0} port {1} to become {2}" -f $Label, $Port, $state)
}

function Get-PortOwnerPid([int]$Port) {
  try {
    $conn = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop |
      Select-Object -First 1
    if ($conn) {
      return [int]$conn.OwningProcess
    }
  } catch {
    # Fall back to netstat below.
  }

  $pattern = (":{0}\s+.*LISTENING\s+(\d+)" -f $Port)
  $hit = netstat -ano -p tcp | Select-String -Pattern $pattern | Select-Object -First 1
  if ($hit -and $hit.Matches.Count -gt 0) {
    return [int]$hit.Matches[0].Groups[1].Value
  }
  return 0
}

function Stop-Tree([int]$ProcessId) {
  if ($ProcessId -le 0) {
    return
  }
  $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
  if (-not $proc) {
    return
  }
  Say ("Stopping process tree PID={0} ({1})" -f $ProcessId, $proc.ProcessName)
  try {
    $proc.Kill($true)
    $proc.WaitForExit(3000) | Out-Null
    return
  } catch {
    Say ("  Process.Kill failed: " + $_.Exception.Message)
  }
  & taskkill.exe /PID $ProcessId /T /F 2>&1 | ForEach-Object { Say ("  taskkill: " + $_) }
}

function Stop-PortOwners([int[]]$Ports) {
  foreach ($port in $Ports) {
    $owner = Get-PortOwnerPid $port
    if ($owner -gt 0) {
      Stop-Tree $owner
    }
  }
}

function Get-HaProcessIds {
  return @(
    Get-Process -Name "HA-Gateway" -ErrorAction SilentlyContinue |
      Where-Object {
        # A packaged instance exposes its executable path. If path lookup is
        # unavailable (older/restricted process), keep it as a candidate and
        # let the release drain/port checks guard the live service.
        try {
          -not $_.Path -or [IO.Path]::GetFullPath($_.Path).Equals(
            [IO.Path]::GetFullPath($LiveExe),
            [StringComparison]::OrdinalIgnoreCase
          )
        } catch {
          $true
        }
      } |
      Sort-Object StartTime -Descending |
      ForEach-Object { [int]$_.Id }
  )
}

function Wait-JsonEndpoint([string]$Url, [int]$TimeoutSec) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  $last = ""
  $client = [Net.Http.HttpClient]::new()
  $client.Timeout = [TimeSpan]::FromSeconds(4)
  try {
    while ((Get-Date) -lt $deadline) {
      try {
        $response = $client.GetAsync($Url).GetAwaiter().GetResult()
        $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        if ([int]$response.StatusCode -ge 200 -and [int]$response.StatusCode -lt 300) {
          return ($body | ConvertFrom-Json -Depth 64)
        }
        $last = ("HTTP {0}: {1}" -f [int]$response.StatusCode, $body)
      } catch {
        $last = $_.Exception.Message
      } finally {
        if ($response) {
          $response.Dispose()
          $response = $null
        }
      }
      Start-Sleep -Milliseconds 250
    }
  } finally {
    $client.Dispose()
  }
  throw ("Timed out waiting for JSON endpoint {0}: {1}" -f $Url, $last)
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
      throw ("GET {0} returned HTTP {1}: {2}" -f $Url, $code, $body)
    }
    return ($body | ConvertFrom-Json -Depth 64)
  } finally {
    $client.Dispose()
  }
}

function Invoke-JsonPost(
  [string]$Url,
  [string]$Bearer,
  [string]$Json,
  [int]$TimeoutSec = 30
) {
  $client = [Net.Http.HttpClient]::new()
  $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
  try {
    $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::Post, $Url)
    $request.Headers.TryAddWithoutValidation("Authorization", "Bearer " + $Bearer) | Out-Null
    $request.Content = [Net.Http.StringContent]::new(
      $Json,
      [Text.Encoding]::UTF8,
      "application/json"
    )
    $response = $client.SendAsync($request).GetAwaiter().GetResult()
    $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    $code = [int]$response.StatusCode
    $request.Dispose()
    $response.Dispose()
    return [pscustomobject]@{ Status = $code; Body = $body }
  } finally {
    $client.Dispose()
  }
}

function Invoke-StreamPost(
  [string]$Url,
  [string]$Bearer,
  [string]$Json,
  [int]$TimeoutSec = 30
) {
  $client = [Net.Http.HttpClient]::new()
  $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
  try {
    $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::Post, $Url)
    $request.Headers.TryAddWithoutValidation("Authorization", "Bearer " + $Bearer) | Out-Null
    $request.Headers.TryAddWithoutValidation("Accept", "text/event-stream") | Out-Null
    $request.Content = [Net.Http.StringContent]::new(
      $Json,
      [Text.Encoding]::UTF8,
      "application/json"
    )
    $response = $client.SendAsync(
      $request,
      [Net.Http.HttpCompletionOption]::ResponseHeadersRead
    ).GetAwaiter().GetResult()
    $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    $code = [int]$response.StatusCode
    $request.Dispose()
    $response.Dispose()
    return [pscustomobject]@{ Status = $code; Body = $body }
  } finally {
    $client.Dispose()
  }
}

function Wait-SmokeReady([string]$ReadyFile, [int]$TimeoutSec = 20) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if (Test-Path -LiteralPath $ReadyFile) {
      $ready = Get-Content -LiteralPath $ReadyFile -Raw | ConvertFrom-Json
      return [int]$ready.port
    }
    Start-Sleep -Milliseconds 150
  }
  throw "Fake upstream did not become ready"
}

function Wait-FlowSettled([string]$BaseUrl, [int]$TimeoutSec = 8) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  $last = $null
  while ((Get-Date) -lt $deadline) {
    $last = Get-Json ($BaseUrl + "/api/flow?since=0")
    $gateway = $last.metrics.gateway
    $upBusy = $false
    foreach ($property in $last.metrics.upstreams.PSObject.Properties) {
      if ([int]$property.Value.inflight -ne 0 -or [int]$property.Value.streaming -ne 0) {
        $upBusy = $true
      }
    }
    if (
      [int]$gateway.inflight -eq 0 -and
      [int]$gateway.streaming -eq 0 -and
      -not $upBusy
    ) {
      return $last
    }
    Start-Sleep -Milliseconds 200
  }
  throw ("Flow metrics did not settle to zero: " + ($last | ConvertTo-Json -Depth 7 -Compress))
}

function Invoke-SmokeTest([string]$ExePath) {
  $caseDir = Join-Path $Work "smoke"
  New-Item -ItemType Directory -Path $caseDir -Force | Out-Null
  $db = Join-Path $caseDir "smoke.db"
  $readyFile = Join-Path $caseDir "upstream-ready.json"
  $upstreamOut = Join-Path $caseDir "upstream.out.log"
  $upstreamErr = Join-Path $caseDir "upstream.err.log"
  $gatewayOut = Join-Path $caseDir "gateway.out.log"
  $gatewayErr = Join-Path $caseDir "gateway.err.log"
  $preflightOut = Join-Path $caseDir "preflight.out.log"
  $preflightErr = Join-Path $caseDir "preflight.err.log"
  $key = "sk_release_smoke_" + $RunId
  $base = "http://127.0.0.1:{0}" -f $WebPort
  $smokeFailure = $null

  Set-Stage "self_testing" "self_test" "Running isolated candidate smoke test"

  if ((Test-TcpOpen $GatewayPort) -or (Test-TcpOpen $WebPort)) {
    throw ("Isolated ports {0}/{1} are already in use" -f $GatewayPort, $WebPort)
  }

  $preflight = Start-Process -FilePath $Python `
    -ArgumentList @($SmokeScript, "seed", "--help") `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput $preflightOut `
    -RedirectStandardError $preflightErr `
    -Wait `
    -PassThru
  if ($preflight.ExitCode -ne 0) {
    throw ("Python release preflight failed; see " + $preflightErr)
  }

  try {
    $upArgs = @($SmokeScript, "serve", "--port", "0", "--ready-file", $readyFile)
    $upstream = Start-Process -FilePath $Python `
      -ArgumentList $upArgs `
      -WorkingDirectory $Root `
      -WindowStyle Hidden `
      -RedirectStandardOutput $upstreamOut `
      -RedirectStandardError $upstreamErr `
      -PassThru
    $script:TestUpstreamPid = $upstream.Id
    $upstreamPort = Wait-SmokeReady $readyFile
    Say ("Fake upstream ready on port {0}" -f $upstreamPort)

    $seedArgs = @(
      $SmokeScript, "seed",
      "--db", $db,
      "--upstream-port", [string]$upstreamPort,
      "--key", $key,
      "--gateway-port", [string]$GatewayPort,
      "--web-port", [string]$WebPort
    )
    $seed = Start-Process -FilePath $Python `
      -ArgumentList $seedArgs `
      -WorkingDirectory $Root `
      -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $caseDir "seed.out.log") `
      -RedirectStandardError (Join-Path $caseDir "seed.err.log") `
      -Wait `
      -PassThru
    if ($seed.ExitCode -ne 0) {
      throw ("Smoke database seed failed with exit code {0}" -f $seed.ExitCode)
    }

    $testEnv = @{
      HA_GATEWAY_DB = $db
      HA_GATEWAY_RELEASE_TEST = "1"
      HA_GATEWAY_NO_BROWSER = "1"
    }
    $gateway = Start-Process -FilePath $ExePath `
      -WorkingDirectory $caseDir `
      -WindowStyle Hidden `
      -Environment $testEnv `
      -RedirectStandardOutput $gatewayOut `
      -RedirectStandardError $gatewayErr `
      -PassThru
    $script:TestGatewayPid = $gateway.Id

    Wait-TcpState $GatewayPort $true 30 "isolated gateway"
    Wait-TcpState $WebPort $true 30 "isolated web UI"
    Say "Isolated ports are listening; checking management state"
    $state = Wait-JsonEndpoint ($base + "/api/state") 30
    $listenPort = [int]$state.settings.listen_port
    if ($listenPort -ne $GatewayPort) {
      throw ("Candidate reported listen_port {0}, expected {1}" -f $listenPort, $GatewayPort)
    }
    if (@($state.upstreams).Count -lt 1) {
      throw "Candidate state has no seeded upstream"
    }
    if (-not $gateway.HasExited) {
      $gateway.Refresh()
    }
    if ($gateway.HasExited) {
      throw ("Candidate exited during startup with code {0}" -f $gateway.ExitCode)
    }

    Say "Sending non-streaming request to candidate gateway"
    $plain = Invoke-JsonPost `
      ("http://127.0.0.1:{0}/v1/responses" -f $GatewayPort) `
      $key `
      '{"model":"release-smoke","input":"self-check"}'
    if ($plain.Status -ne 200 -or $plain.Body -notmatch '"ok"\s*:\s*true') {
      throw ("Plain request failed: HTTP {0} {1}" -f $plain.Status, $plain.Body)
    }

    Say "Sending streaming request to candidate gateway"
    $stream = Invoke-StreamPost `
      ("http://127.0.0.1:{0}/v1/responses" -f $GatewayPort) `
      $key `
      '{"model":"release-smoke","input":"self-check","stream":true}'
    if (
      $stream.Status -ne 200 -or
      $stream.Body -notmatch "chunk0" -or
      $stream.Body -notmatch "chunk2" -or
      $stream.Body -notmatch "response\.completed"
    ) {
      throw ("Streaming request failed: HTTP {0} {1}" -f $stream.Status, $stream.Body)
    }

    Say "Checking flow metrics and terminal events"
    $flow = Wait-FlowSettled $base 8
    $kinds = @($flow.events | ForEach-Object { $_.kind })
    if ($kinds -notcontains "stream") {
      throw ("Flow events missing stream event: " + ($kinds -join ","))
    }
    if ($kinds -notcontains "done") {
      throw ("Flow events missing done event: " + ($kinds -join ","))
    }
    $script:Status.self_test = "ok"
    Save-Status
    Say "Isolated smoke test passed"
  } catch {
    $smokeFailure = $_
    Say ("ISOLATED TEST FAILURE: " + $_.Exception.Message)
    throw
  } finally {
    Stop-Tree $script:TestGatewayPid
    $script:TestGatewayPid = 0
    Stop-PortOwners @($GatewayPort, $WebPort)
    Stop-Tree $script:TestUpstreamPid
    $script:TestUpstreamPid = 0
    Start-Sleep -Milliseconds 300
    Stop-PortOwners @($GatewayPort, $WebPort)
    foreach ($port in @($GatewayPort, $WebPort)) {
      if (Test-TcpOpen $port) {
        if ($null -eq $smokeFailure) {
          throw ("Isolated port {0} is still open after cleanup" -f $port)
        }
        Say ("WARNING: isolated port {0} is still open after cleanup" -f $port)
      }
    }
  }
}

function Wait-LiveDrained {
  Set-Stage "draining" "draining" "Waiting for the live gateway to have no in-flight requests"
  $started = Get-Date
  $deadline = $started.AddSeconds($DrainTimeoutSec)
  $last = $null
  while ((Get-Date) -lt $deadline) {
    $last = Get-Json ("http://127.0.0.1:{0}/api/state" -f $LiveWebPort) 4
    $gateway = $last.metrics.gateway
    $upBusy = $false
    foreach ($property in $last.metrics.upstreams.PSObject.Properties) {
      if ([int]$property.Value.inflight -ne 0) {
        $upBusy = $true
      }
    }
    if ([int]$gateway.inflight -eq 0 -and -not $upBusy) {
      $script:Status.drain_wait_ms = [int]((Get-Date) - $started).TotalMilliseconds
      Save-Status
      Say ("Live gateway drained in {0} ms" -f $script:Status.drain_wait_ms)
      return
    }
    Start-Sleep -Milliseconds 250
  }
  throw ("Live gateway did not drain within {0}s; live service was not stopped" -f $DrainTimeoutSec)
}

function Start-LiveExe {
  $proc = Start-Process -FilePath $LiveExe `
    -WorkingDirectory $Root `
    -PassThru
  $script:LiveStartPid = $proc.Id
  return $proc
}

function Wait-LiveReady {
  Wait-TcpState $LiveGatewayPort $true $ReadyTimeoutSec "live gateway"
  Wait-TcpState $LiveWebPort $true $ReadyTimeoutSec "live web UI"
  $state = Wait-JsonEndpoint ("http://127.0.0.1:{0}/api/state" -f $LiveWebPort) 20
  $deadline = (Get-Date).AddSeconds($StableSec)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 300
    if (-not (Test-TcpOpen $LiveGatewayPort) -or -not (Test-TcpOpen $LiveWebPort)) {
      throw "New live process lost a listening port during the stability window"
    }
  }
  return $state
}

function Replace-LiveExe([string]$NewExe) {
  New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
  Copy-Item -LiteralPath $LiveExe -Destination $BackupExe -Force
  $backupHash = Get-FileSha256 $BackupExe
  if ($backupHash -ne $OldHash) {
    throw ("Backup hash mismatch: expected {0}, got {1}" -f $OldHash, $backupHash)
  }
  $script:Status.backup = $BackupExe
  Save-Status

  $staged = Join-Path $DistDir (".HA-Gateway." + $RunId + ".new")
  Copy-Item -LiteralPath $NewExe -Destination $staged -Force
  $lastError = $null
  for ($i = 0; $i -lt 40; $i++) {
    try {
      Move-Item -LiteralPath $staged -Destination $LiveExe -Force
      $lastError = $null
      break
    } catch {
      $lastError = $_
      Start-Sleep -Milliseconds 250
    }
  }
  if ($lastError) {
    throw ("Could not install the candidate EXE: " + $lastError.Exception.Message)
  }
  $actual = Get-FileSha256 $LiveExe
  if ($actual -ne $CandidateHash) {
    throw ("Live EXE hash mismatch after replace: expected {0}, got {1}" -f $CandidateHash, $actual)
  }
  $script:LiveReplaced = $true
  $script:Status.live_sha256 = $actual
  Save-Status
}

function Rollback-LiveExe {
  Set-Stage "rolling_back" "rollback" "Restoring the previous live EXE"
  try {
    foreach ($processId in @(Get-HaProcessIds)) {
      Stop-Tree $processId
    }
    Stop-PortOwners @($LiveGatewayPort, $LiveWebPort)
    Wait-TcpState $LiveGatewayPort $false 15 "live gateway"
    Wait-TcpState $LiveWebPort $false 15 "live web UI"

    if (-not (Test-Path -LiteralPath $BackupExe)) {
      throw ("Rollback backup is missing: " + $BackupExe)
    }
    Copy-Item -LiteralPath $BackupExe -Destination $LiveExe -Force
    $restoredHash = Get-FileSha256 $LiveExe
    if ($restoredHash -ne $OldHash) {
      throw ("Restored EXE hash mismatch: expected {0}, got {1}" -f $OldHash, $restoredHash)
    }
    Start-LiveExe | Out-Null
    $state = Wait-LiveReady
    $script:Status.live_sha256 = $restoredHash
    $script:Status.live_pids_after = @(Get-HaProcessIds)
    $script:Status.rollback = "ok"
    $script:Status.status = "rolled_back"
    $script:Status.stage = "rolled_back"
    $script:Status.message = "Candidate failed; previous EXE restored and serving"
    Save-Status
    Say "Rollback completed; previous EXE is serving"
    return $state
  } catch {
    $script:Status.rollback = "failed"
    $script:Status.rollback_failure = $_.Exception.Message
    Save-Status
    Say ("ROLLBACK FAILED: " + $_.Exception.Message)
    throw
  }
}

try {
  Save-Status
  Say ("Release run {0} started in mode {1}" -f $RunId, $Mode)

  if (-not $SkipBuild) {
    Set-Stage "building" "build" "Building candidate EXE in an isolated work directory"
    $buildArgs = @(
      "-m", "PyInstaller",
      "--noconfirm",
      "--clean",
      "--distpath", $BuildDistDir,
      "--workpath", $BuildDir,
      $Spec
    )
    $build = Start-Process -FilePath $Python `
      -ArgumentList $buildArgs `
      -WorkingDirectory $Root `
      -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $Work "build.out.log") `
      -RedirectStandardError (Join-Path $Work "build.err.log") `
      -Wait `
      -PassThru
    if ($build.ExitCode -ne 0) {
      throw ("PyInstaller failed with exit code {0}; see {1}" -f $build.ExitCode, (Join-Path $Work "build.err.log"))
    }
    $CandidateExe = Join-Path $BuildDistDir "HA-Gateway.exe"
  } elseif ([string]::IsNullOrWhiteSpace($CandidateExe)) {
    throw "-SkipBuild requires -CandidateExe"
  }

  $CandidateExe = [IO.Path]::GetFullPath($CandidateExe)
  if (-not (Test-Path -LiteralPath $CandidateExe)) {
    throw ("Candidate EXE not found: " + $CandidateExe)
  }
  $CandidateHash = Get-FileSha256 $CandidateExe
  $script:Status.candidate_source = $CandidateExe
  $script:Status.candidate_sha256 = $CandidateHash
  Save-Status
  Say ("Candidate ready: {0} ({1})" -f $CandidateExe, $CandidateHash)

  if (-not $SkipUnitTests) {
    Set-Stage "testing" "unit_tests" "Running dependency-free Python regression suite"
    $tests = Start-Process -FilePath $Python `
      -ArgumentList @($TestScript) `
      -WorkingDirectory $Root `
      -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $Work "tests.out.log") `
      -RedirectStandardError (Join-Path $Work "tests.err.log") `
      -Wait `
      -PassThru
    if ($tests.ExitCode -ne 0) {
      $testTail = Get-Content -LiteralPath (Join-Path $Work "tests.err.log") -Tail 40 -ErrorAction SilentlyContinue
      throw (
        "Python tests failed with exit code {0}: {1}" -f
        $tests.ExitCode,
        ($testTail -join " | ")
      )
    }
    $script:Status.unit_tests = "ok"
    Save-Status
  }

  Invoke-SmokeTest $CandidateExe

  if ($Mode -eq "SelfTestOnly") {
    $script:Status.status = "success"
    $script:Status.stage = "self_test_only"
    $script:Status.message = "Candidate passed isolated checks; live service was not touched"
    $script:Status.finished_at = (Get-Date).ToString("o")
    Save-Status
    Say "Self-test-only run completed; live service was not touched"
    exit 0
  }

  if (-not (Test-Path -LiteralPath $LiveExe)) {
    throw ("Live EXE not found: " + $LiveExe)
  }
  $OldHash = Get-FileSha256 $LiveExe
  $script:Status.old_sha256 = $OldHash
  $script:Status.live_sha256 = $OldHash
  Save-Status
  Say ("Current live EXE: {0} ({1})" -f $LiveExe, $OldHash)

  Wait-LiveDrained

  Set-Stage "switching" "switching" "Stopping the drained live process and replacing the EXE"
  $beforePids = @(Get-HaProcessIds)
  $script:Status.live_pids_before = $beforePids
  Save-Status
  $SwitchStartedUtc = [DateTime]::UtcNow

  foreach ($processId in $beforePids) {
    Stop-Tree $processId
  }
  Stop-PortOwners @($LiveGatewayPort, $LiveWebPort)
  $LiveStopped = $true
  Wait-TcpState $LiveGatewayPort $false 15 "live gateway"
  Wait-TcpState $LiveWebPort $false 15 "live web UI"

  Replace-LiveExe $CandidateExe
  Start-LiveExe | Out-Null
  $state = Wait-LiveReady
  $downMs = [int](([DateTime]::UtcNow) - $SwitchStartedUtc).TotalMilliseconds
  $script:Status.downtime_ms = $downMs
  $script:Status.live_pids_after = @(Get-HaProcessIds)
  Save-Status
  Say ("Live service is ready after a measured port gap of {0} ms" -f $downMs)

  $script:Status.status = "success"
  $script:Status.stage = "complete"
  $script:Status.message = "Candidate promoted and live service verified"
  $script:Status.finished_at = (Get-Date).ToString("o")
  Save-Status
  Say ("Release completed; live upstream count={0}" -f @($state.upstreams).Count)
  exit 0
} catch {
  $failure = $_.Exception.Message
  $script:Status.failure = $failure
  Say ("RELEASE FAILURE: " + $failure)
  try {
    if ($Mode -eq "Release" -and ($LiveStopped -or $LiveReplaced)) {
      Rollback-LiveExe | Out-Null
      $script:Status.failure = $failure
      $script:Status.finished_at = (Get-Date).ToString("o")
      Save-Status
      exit 1
    }
  } catch {
    $script:Status.failure = $failure
    $script:Status.rollback_failure = $_.Exception.Message
    $script:Status.finished_at = (Get-Date).ToString("o")
    Save-Status
    exit 2
  }

  $script:Status.status = "failed"
  $script:Status.stage = "failed"
  $script:Status.message = $failure
  $script:Status.finished_at = (Get-Date).ToString("o")
  Save-Status
  exit 1
} finally {
  if ($script:TestGatewayPid -gt 0) {
    Stop-Tree $script:TestGatewayPid
    Stop-PortOwners @($GatewayPort, $WebPort)
  }
  if ($script:TestUpstreamPid -gt 0) {
    Stop-Tree $script:TestUpstreamPid
  }
}
