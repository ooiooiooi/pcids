$ErrorActionPreference = 'Stop'

$testData = Join-Path $env:TEMP 'pcids-ui-comprehensive-test'
New-Item -ItemType Directory -Path $testData -Force | Out-Null

$oldData = $env:PCIDS_DATA_DIR
$oldPort = $env:PCIDS_BACKEND_PORT
$env:PCIDS_DATA_DIR = $testData
$env:PCIDS_BACKEND_PORT = '8011'
$backend = Start-Process `
  -FilePath '.\.venv\Scripts\python.exe' `
  -ArgumentList '-m', 'backend.run_backend' `
  -WorkingDirectory 'D:\workspace\pcids' `
  -WindowStyle Hidden `
  -PassThru
$env:PCIDS_DATA_DIR = $oldData
$env:PCIDS_BACKEND_PORT = $oldPort

$frontend = Start-Process `
  -FilePath 'cmd.exe' `
  -ArgumentList '/c', 'npm.cmd run dev -- --port 5174' `
  -WorkingDirectory 'D:\workspace\pcids' `
  -WindowStyle Hidden `
  -PassThru

Start-Sleep -Seconds 4
[pscustomobject]@{
  BackendPid = $backend.Id
  FrontendPid = $frontend.Id
  BackendHealth = (Invoke-RestMethod 'http://127.0.0.1:8011/api/health').status
  FrontendStatus = (Invoke-WebRequest 'http://127.0.0.1:5174' -UseBasicParsing).StatusCode
}
