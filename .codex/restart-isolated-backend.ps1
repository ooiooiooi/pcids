$ErrorActionPreference = 'Stop'

Get-NetTCPConnection -LocalPort 8011 -State Listen -ErrorAction SilentlyContinue |
  Select-Object -ExpandProperty OwningProcess -Unique |
  ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }

$env:PCIDS_DATA_DIR = Join-Path $env:TEMP 'pcids-ui-comprehensive-test'
$env:PCIDS_BACKEND_PORT = '8011'
$backend = Start-Process `
  -FilePath '.\.venv\Scripts\python.exe' `
  -ArgumentList '-m', 'backend.run_backend' `
  -WorkingDirectory 'D:\workspace\pcids' `
  -WindowStyle Hidden `
  -PassThru

Start-Sleep -Seconds 3
[pscustomobject]@{
  BackendPid = $backend.Id
  Health = (Invoke-RestMethod 'http://127.0.0.1:8011/health').status
}
