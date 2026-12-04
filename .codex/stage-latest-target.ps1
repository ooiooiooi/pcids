$ErrorActionPreference = 'Stop'

$targetBase = 'http://192.168.137.2:8000'
$agentConfig = Get-Content 'D:\workspace\pcids\backend\config\agent.json' -Raw | ConvertFrom-Json
$headers = @{ 'X-PCIDS-Agent-Token' = $agentConfig.shared_token }

$script = @'
$ErrorActionPreference = 'Stop'
$deployRoot = 'D:\PCIDS-Deploy'
$pcidsRoot = Join-Path $deployRoot 'PCIDS'
New-Item -ItemType Directory -Path $pcidsRoot -Force | Out-Null
Invoke-WebRequest -UseBasicParsing -Uri 'http://192.168.137.1:8765/pcids-setup-upload.exe' -OutFile (Join-Path $pcidsRoot 'pcids-setup-upload.exe')
Invoke-WebRequest -UseBasicParsing -Uri 'http://192.168.137.1:8765/deploy-target-workstation.ps1' -OutFile (Join-Path $deployRoot 'deploy-target-workstation.ps1')
Invoke-WebRequest -UseBasicParsing -Uri 'http://192.168.137.1:8765/run-target-deployment.ps1' -OutFile (Join-Path $deployRoot 'run-target-deployment.ps1')
Get-FileHash -LiteralPath (Join-Path $pcidsRoot 'pcids-setup-upload.exe') -Algorithm SHA256 | Select-Object Hash, Path
'@

$payload = @{
  script_content = $script
  script_name = 'stage-latest-pcids'
  script_type = 'powershell'
  timeout_seconds = 600
} | ConvertTo-Json -Depth 8

$response = Invoke-RestMethod `
  -Uri ($targetBase + '/api/tasks/agent/run-script') `
  -Method Post `
  -Headers $headers `
  -ContentType 'application/json; charset=utf-8' `
  -Body $payload

if (-not $response.data.success) {
  throw ($response.data.failure_reason + [Environment]::NewLine + $response.data.log)
}

$response.data.log
