param(
  [Parameter(Mandatory = $true)][string]$HardwareServer,
  [Parameter(Mandatory = $true)][string]$BatchPath
)

$ErrorActionPreference = "Stop"

function Test-FlashListener([int]$Port) {
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $client.Connect("127.0.0.1", $Port)
    return $true
  } catch [System.Net.Sockets.SocketException] {
    return $false
  } finally {
    $client.Dispose()
  }
}

$server = $null
$port = 0
$exitCode = 1
try {
  $HardwareServer = (Resolve-Path -LiteralPath $HardwareServer).Path
  $BatchPath = (Resolve-Path -LiteralPath $BatchPath).Path
  $listener = New-Object System.Net.Sockets.TcpListener -ArgumentList @([System.Net.IPAddress]::Loopback, 0)
  try {
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
  } finally {
    $listener.Stop()
  }

  $serverUrl = "TCP:127.0.0.1:${port}"
  # An idle timeout also releases a server left behind by an interrupted wrapper.
  # Disable the GDB ports so this session never takes another tool's listeners.
  $serverArguments = "-s$serverUrl -p0 -I60"
  if ($HardwareServer -match '\.(bat|cmd)$') {
    $serverArguments = '/d /c call "{0}" {1}' -f $HardwareServer, $serverArguments
    $HardwareServer = $env:ComSpec
  }
  $server = Start-Process -FilePath $HardwareServer -ArgumentList $serverArguments -WindowStyle Hidden -PassThru
  Write-Output "[INFO] AL321 Flash started its own hw_server at $serverUrl (PID $($server.Id))."
  $deadline = [DateTime]::UtcNow.AddSeconds(20)
  $ready = $false
  do {
    if ($server.HasExited) {
      throw "hw_server exited before it was ready (exit $($server.ExitCode))."
    }
    $ready = Test-FlashListener $port
    if (-not $ready) { Start-Sleep -Milliseconds 200 }
  } until ($ready -or [DateTime]::UtcNow -ge $deadline)
  if (-not $ready) {
    throw "hw_server did not accept a local connection within 20 seconds."
  }

  $env:PCIDS_AL321_FLASH_URL = $serverUrl
  & $env:ComSpec /d /c call $BatchPath
  $exitCode = [int]$LASTEXITCODE
  Write-Output "[INFO] AL321 Flash command exit code: $exitCode"
} catch {
  Write-Output "[ERROR] AL321 Flash session failed: $($_.Exception.Message)"
} finally {
  if ($null -ne $server) {
    if (-not $server.HasExited) {
      $null = & "$env:SystemRoot\System32\taskkill.exe" /PID "$($server.Id)" /T /F 2>$null
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(5)
    while ((Test-FlashListener $port) -and [DateTime]::UtcNow -lt $deadline) {
      Start-Sleep -Milliseconds 100
    }
    if ($server.HasExited -and -not (Test-FlashListener $port)) {
      Write-Output "[INFO] AL321 Flash hw_server stopped."
    } else {
      Write-Output "[ERROR] AL321 Flash could not stop its hw_server (PID $($server.Id))."
      $exitCode = 1
    }
    $server.Dispose()
  }
}
exit $exitCode
