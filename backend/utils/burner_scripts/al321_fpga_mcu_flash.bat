@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=al321_fpga_mcu_flash"
set "BURNER_NAME=AL321"
echo [INFO] PCIDS burner script started: %SCRIPT_NAME%
echo [INFO] Associated burner type: %BURNER_NAME%
echo [CONFIG] ===== Effective script parameters =====
rem Print runtime variables through delayed expansion so USB instance
rem paths containing cmd metacharacters cannot break batch parsing.
echo [CONFIG] TASK_ID=!TASK_ID!
echo [CONFIG] TASK_TYPE=!TASK_TYPE!
echo [CONFIG] SCRIPT_NAME=!SCRIPT_NAME!
echo [CONFIG] BURNER_NAME=!BURNER_NAME!
echo [CONFIG] BURNER_SN=!BURNER_SN!
echo [CONFIG] BURNER_PORT="!BURNER_PORT!"
echo [CONFIG] BURNER_LOCATION="!BURNER_LOCATION!"
echo [CONFIG] TARGET_CHIP=!TARGET_CHIP!
echo [CONFIG] FIRMWARE_PATH=!FIRMWARE_PATH!
echo [CONFIG] IDE_NAME=!IDE_NAME!
echo [CONFIG] INTERFACE_TYPE=!INTERFACE_TYPE!
echo [CONFIG] TCK_FREQUENCY=!TCK_FREQUENCY!
echo [CONFIG] WRITE_SPEED_KHZ=!WRITE_SPEED_KHZ!
echo [CONFIG] START_ADDRESS=!START_ADDRESS!
echo [CONFIG] ERASE_MODE=!ERASE_MODE!
echo [CONFIG] WRITE_VERIFY=!WRITE_VERIFY!
echo [CONFIG] COMPLETION_ACTION=!COMPLETION_ACTION!
echo [CONFIG] CABLE_INDEX=!CABLE_INDEX!
echo [CONFIG] QSPI_FLASH_MODEL=!QSPI_FLASH_MODEL!
echo [CONFIG] TARGET_CONFIG_FILE=!TARGET_CONFIG_FILE!
echo [CONFIG] GEL_INIT_SCRIPT=!GEL_INIT_SCRIPT!
echo [CONFIG] JTAG_CHAIN_INDEX=!JTAG_CHAIN_INDEX!
echo [CONFIG] PROGRAM_VOLTAGE=!PROGRAM_VOLTAGE!
echo [CONFIG] EEPROM_WRITE=!EEPROM_WRITE!
echo [CONFIG] WRITE_CONFIG_BITS=!WRITE_CONFIG_BITS!
echo [CONFIG] PRE_ERASE=!PRE_ERASE!
echo [CONFIG] BLANK_CHECK=!BLANK_CHECK!
echo [CONFIG] EXECUTE_PROGRAM=!EXECUTE_PROGRAM!
echo [CONFIG] SD_TARGET_PATH=!SD_TARGET_PATH!
echo [CONFIG] TIMEOUT_SECONDS=!TIMEOUT_SECONDS!
echo [CONFIG] =======================================
if "%FIRMWARE_PATH%"=="" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if not exist "%FIRMWARE_PATH%" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
set "AL321_OPERATION=%EXECUTION_OPERATION%"
set "AL321_OPERATION_MODE=%EXECUTION_OPERATION_MODE%"
if /I not "%AL321_OPERATION_MODE%"=="flash" set "AL321_OPERATION_MODE=sram"
if "%AL321_CMD_TEMPLATE%"=="" goto :PCIDS_AL321_DEFAULT_RUNNER
set "PCIDS_CMD=%AL321_CMD_TEMPLATE%"
set "PCIDS_CMD=!PCIDS_CMD:{firmware}=%FIRMWARE_PATH%!"
set "PCIDS_CMD=!PCIDS_CMD:{target}=%TARGET_CHIP%!"
set "PCIDS_CMD=!PCIDS_CMD:{probe}=%BURNER_SN%!"
set "PCIDS_CMD=!PCIDS_CMD:{interface}=%INTERFACE_TYPE%!"
set "PCIDS_CMD=!PCIDS_CMD:{speed}=%WRITE_SPEED_KHZ%!"
set "PCIDS_CMD=!PCIDS_CMD:{address}=%START_ADDRESS%!"
set "PCIDS_CMD=!PCIDS_CMD:{fsbl}=%TARGET_CONFIG_FILE%!"
set "PCIDS_CMD=!PCIDS_CMD:{flash_type}=%QSPI_FLASH_MODEL%!"
set "PCIDS_CMD=!PCIDS_CMD:{erase}=%ERASE_MODE%!"
set "PCIDS_CMD=!PCIDS_CMD:{action}=%COMPLETION_ACTION%!"
set "PCIDS_STREAM_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\burner_scripts\stream_command.ps1"
if not exist "!PCIDS_STREAM_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !PCIDS_STREAM_HELPER!
  exit /b 127
)
echo [EXEC] !PCIDS_CMD!
set "PCIDS_STREAM_CMD=!PCIDS_CMD!"
set "PCIDS_STREAM_TIMEOUT_SECONDS=%TIMEOUT_SECONDS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "!PCIDS_STREAM_HELPER!"
set "PCIDS_STREAM_EXIT=!ERRORLEVEL!"

exit /b !PCIDS_STREAM_EXIT!
:PCIDS_AL321_DEFAULT_RUNNER
rem SRAM downloads must skip the ZynqMP-only Flash block entirely.  That
rem block contains nested cmd/PowerShell constructs which cmd.exe parses
rem when it reaches the opening parenthesis, even when its condition is
rem false.
if /I not "%AL321_OPERATION_MODE%"=="flash" goto :PCIDS_AL321_SRAM_RUNNER
if /I "%AL321_OPERATION_MODE%"=="flash" (
  if "%PROGRAM_FLASH_EXE%"=="" for /f "delims=" %%I in ('where program_flash.bat 2^>nul') do if "%PROGRAM_FLASH_EXE%"=="" set "PROGRAM_FLASH_EXE=%%I"
  if "%PROGRAM_FLASH_EXE%"=="" for /f "delims=" %%I in ('where program_flash.exe 2^>nul') do if "%PROGRAM_FLASH_EXE%"=="" set "PROGRAM_FLASH_EXE=%%I"
  if "%XSDB_EXE%"=="" for /f "delims=" %%I in ('where xsdb.bat 2^>nul') do if "%XSDB_EXE%"=="" set "XSDB_EXE=%%I"
  if "%XSDB_EXE%"=="" for /f "delims=" %%I in ('where xsdb.exe 2^>nul') do if "%XSDB_EXE%"=="" set "XSDB_EXE=%%I"
  if "%HW_SERVER_EXE%"=="" for /f "delims=" %%I in ('where hw_server.bat 2^>nul') do if "%HW_SERVER_EXE%"=="" set "HW_SERVER_EXE=%%I"
  if "%HW_SERVER_EXE%"=="" for /f "delims=" %%I in ('where hw_server.exe 2^>nul') do if "%HW_SERVER_EXE%"=="" set "HW_SERVER_EXE=%%I"
  if "%PROGRAM_FLASH_EXE%"=="" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  if not exist "%PROGRAM_FLASH_EXE%" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  if "%XSDB_EXE%"=="" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  if not exist "%XSDB_EXE%" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  if "%HW_SERVER_EXE%"=="" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  if not exist "%HW_SERVER_EXE%" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  echo [INFO] AL321 operation status.
  echo [INFO]   PROGRAM_FLASH_EXE=%PROGRAM_FLASH_EXE%
  echo [INFO]   XSDB_EXE=%XSDB_EXE%
  echo [INFO]   HW_SERVER_EXE=%HW_SERVER_EXE%
  echo %PROGRAM_FLASH_EXE% | findstr /I /C:"D:\vitis\" >nul && echo [INFO] ?? D:\vitis ?? program_flash: %PROGRAM_FLASH_EXE%
  echo %XSDB_EXE% | findstr /I /C:"D:\vitis\" >nul && echo [INFO] ?? D:\vitis ?? xsdb: %XSDB_EXE%
  echo %HW_SERVER_EXE% | findstr /I /C:"D:\vitis\" >nul && echo [INFO] ?? D:\vitis ?? hw_server: %HW_SERVER_EXE%
  for %%I in ("%FIRMWARE_PATH%") do set "AL321_EXT=%%~xI"
  if /I not "!AL321_EXT!"==".bin" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  if "%BURNER_SN%"=="" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  if "%TARGET_CONFIG_FILE%"=="" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  if not exist "%TARGET_CONFIG_FILE%" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  for %%I in ("%TARGET_CONFIG_FILE%") do set "AL321_FSBL_EXT=%%~xI"
  if /I not "!AL321_FSBL_EXT!"==".elf" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  if "!QSPI_FLASH_MODEL!"=="" set "QSPI_FLASH_MODEL=qspi-x8-dual_parallel"
  set "AL321_PROGRAM_FLASH_TYPE=!QSPI_FLASH_MODEL!"
  if /I "!AL321_PROGRAM_FLASH_TYPE!"=="qspi-x4-dual-parallel" set "AL321_PROGRAM_FLASH_TYPE=qspi-x8-dual_parallel"
  if /I "!AL321_PROGRAM_FLASH_TYPE!"=="qspi-x4-dual-stacked" set "AL321_PROGRAM_FLASH_TYPE=qspi-x4-dual_stacked"
  echo [INFO] AL321 operation status.
  if /I not "!AL321_PROGRAM_FLASH_TYPE!"=="!QSPI_FLASH_MODEL!" (
    echo [INFO] AL321 operation status.
  )
  if "%START_ADDRESS%"=="" set "START_ADDRESS=0x0"
  for %%I in ("%AL321_DRIVER_SWITCH_SCRIPT%") do set "AL321_PROGRAM_FLASH_STREAM_SCRIPT=%%~dpI..\run-program-flash-stream.ps1"
  set "AL321_PROGRAM_FLASH_HELP_LOG=%TEMP%\pcids_al321_program_flash_help_%TASK_ID%.log"
  if "%TASK_ID%"=="" set "AL321_PROGRAM_FLASH_HELP_LOG=%TEMP%\pcids_al321_program_flash_help.log"
  if not exist "!AL321_PROGRAM_FLASH_STREAM_SCRIPT!" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 127
  )
  echo [EXEC] "%PROGRAM_FLASH_EXE%" -help
  call "%PROGRAM_FLASH_EXE%" -help >"!AL321_PROGRAM_FLASH_HELP_LOG!" 2>&1
  set "AL321_PROGRAM_FLASH_HELP_EXIT=!ERRORLEVEL!"
  if not "!AL321_PROGRAM_FLASH_HELP_EXIT!"=="0" (
    type "!AL321_PROGRAM_FLASH_HELP_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b !AL321_PROGRAM_FLASH_HELP_EXIT!
  )
  findstr /I /C:"-cable" /C:"-fsbl" /C:"-flash_type" /C:"-offset" "!AL321_PROGRAM_FLASH_HELP_LOG!" >nul
  if errorlevel 1 (
    type "!AL321_PROGRAM_FLASH_HELP_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  set "AL321_XSDB_SCRIPT=%PCIDS_BURNER_SCRIPTS_DIR%\burner_scripts\al321_xsdb_scan.tcl"
if not exist "!AL321_XSDB_SCRIPT!" (
  echo [ERROR] Bundled burner helper not found: !AL321_XSDB_SCRIPT!
  exit /b 127
)
  set "AL321_XSDB_LOG=%TEMP%\pcids_al321_xsdb_%TASK_ID%.log"
  if "%TASK_ID%"=="" set "AL321_XSDB_LOG=%TEMP%\pcids_al321_xsdb.log"
  set "AL321_STARTED_HW_SERVER=0"
  set "AL321_HW_SERVER_PID="
  for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$client=New-Object System.Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1',3121); '1' } catch { '0' } finally { $client.Dispose() }"`) do set "AL321_HW_SERVER_READY=%%I"
  if "!AL321_HW_SERVER_READY!"=="1" (
    echo [INFO] AL321 operation status.
  ) else (
    echo [INFO] AL321 operation status.
    for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$proc=Start-Process -FilePath $env:HW_SERVER_EXE -PassThru -WindowStyle Hidden; [Console]::Out.WriteLine([string]$proc.Id)"`) do set "AL321_HW_SERVER_PID=%%I"
    if "!AL321_HW_SERVER_PID!"=="" (
      echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      exit /b 2
    )
    set "AL321_STARTED_HW_SERVER=1"
    set "AL321_HW_SERVER_READY=0"
    for /L %%S in (1,1,20) do if "!AL321_HW_SERVER_READY!"=="0" (
      timeout /t 1 >nul
      for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$client=New-Object System.Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1',3121); '1' } catch { '0' } finally { $client.Dispose() }"`) do set "AL321_HW_SERVER_READY=%%I"
    )
    if not "!AL321_HW_SERVER_READY!"=="1" (
      echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
      exit /b 2
    )
    echo [INFO] AL321 operation status.
  )
  echo [EXEC] "%XSDB_EXE%" "!AL321_XSDB_SCRIPT!"
  call "%XSDB_EXE%" "!AL321_XSDB_SCRIPT!" >"!AL321_XSDB_LOG!" 2>&1
  set "AL321_XSDB_EXIT=!ERRORLEVEL!"
  if not "!AL321_XSDB_EXIT!"=="0" (
    type "!AL321_XSDB_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b !AL321_XSDB_EXIT!
  )
  set "AL321_ALL_CABLE_COUNT="
  set "AL321_CABLE_MATCH_COUNT="
  set "AL321_MATCHED_CABLE_NAME="
  for /f "usebackq tokens=1,* delims==" %%A in (`powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $targets=@(); foreach ($line in Get-Content -LiteralPath $env:AL321_XSDB_LOG) { if (-not $line.StartsWith('__PCIDS_TARGET__')) { continue }; $map=@{}; foreach ($pair in $line.Substring(16).Split('|')) { $parts=$pair.Split('=',2); if ($parts.Count -eq 2) { $map[$parts[0]]=$parts[1] } }; function V($key) { if ($map.ContainsKey($key)) { return [string]$map[$key] }; return '' }; $targets += [pscustomobject]@{ serial=(V 'serial'); cable_name=(V 'cable_name'); target_name=(V 'target_name'); device_name=(V 'device_name') } }; $allCableCount=@($targets | Where-Object { $_.serial } | Select-Object -ExpandProperty serial -Unique).Count; $matched=@($targets | Where-Object { $_.serial -eq $env:BURNER_SN }); $cableMatchCount=@($matched | Select-Object -ExpandProperty serial -Unique).Count; Write-Output ('AL321_ALL_CABLE_COUNT=' + [string]$allCableCount); Write-Output ('AL321_CABLE_MATCH_COUNT=' + [string]$cableMatchCount); if ($matched.Count -gt 0) { Write-Output ('AL321_MATCHED_CABLE_NAME=' + [string]$matched[0].cable_name) }"`) do set "%%A=%%B"
  set "AL321_XSDB_PARSE_EXIT=!ERRORLEVEL!"
  if not "!AL321_XSDB_PARSE_EXIT!"=="0" (
    type "!AL321_XSDB_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b !AL321_XSDB_PARSE_EXIT!
  )
  if not "!AL321_CABLE_MATCH_COUNT!"=="1" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b 2
  )
  if not "!AL321_ALL_CABLE_COUNT!"=="1" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b 2
  )
  set "AL321_JTAGTARGETS_LOG=%TEMP%\pcids_al321_jtagtargets_%TASK_ID%.log"
  if "%TASK_ID%"=="" set "AL321_JTAGTARGETS_LOG=%TEMP%\pcids_al321_jtagtargets.log"
  set "AL321_JTAGTARGETS_READY=0"
  for /L %%R in (1,1,3) do if "!AL321_JTAGTARGETS_READY!"=="0" (
    echo [EXEC] "%PROGRAM_FLASH_EXE%" -jtagtargets -url TCP:127.0.0.1:3121
    call "%PROGRAM_FLASH_EXE%" -jtagtargets -url TCP:127.0.0.1:3121 >"!AL321_JTAGTARGETS_LOG!" 2>&1
    findstr /R /I /C:"(name [^ ][^ ]* idcode [^ ][^ ]*)" "!AL321_JTAGTARGETS_LOG!" >nul
    if errorlevel 1 (
      echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
      powershell -NoProfile -Command "Start-Sleep -Seconds 2"
    ) else (
      set "AL321_JTAGTARGETS_READY=1"
    )
  )
  set "AL321_JTAGTARGETS_EXIT=!ERRORLEVEL!"
  if not "!AL321_JTAGTARGETS_EXIT!"=="0" (
    type "!AL321_JTAGTARGETS_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b !AL321_JTAGTARGETS_EXIT!
  )
  set "AL321_PROGRAM_TARGET_COUNT="
  set "AL321_PROGRAM_TARGET_NAME="
  set "AL321_PROGRAM_TARGET_ID="
  set "AL321_MATCHED_DEVICE_NAME="
  for /f "usebackq tokens=1,* delims==" %%A in (`powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $targets=@(); $currentSerial=''; foreach ($line in Get-Content -LiteralPath $env:AL321_JTAGTARGETS_LOG) { if ($line -match '^\s*(\d+)\s+(.+?)\s+([A-Za-z0-9_-]+)\s*$' -and $line -notmatch '\(') { $currentSerial=[string]$matches[3]; continue }; if ($line -match '^\s*(\d+)\s+(\S+)\s+\(name\s+([^\s\)]+)\s+idcode\s+([^\s\)]+)\)') { $targets += [pscustomobject]@{ serial=$currentSerial; target_id=[string]$matches[1]; target_name=[string]$matches[2]; device_name=[string]$matches[3] } } }; $matched=@($targets | Where-Object { $_.serial -eq $env:BURNER_SN -and $_.device_name -eq 'arm_dap' }); Write-Output ('AL321_PROGRAM_TARGET_COUNT=' + [string]$matched.Count); if ($matched.Count -gt 0) { Write-Output ('AL321_PROGRAM_TARGET_NAME=' + [string]$matched[0].target_name); Write-Output ('AL321_PROGRAM_TARGET_ID=' + [string]$matched[0].target_id); Write-Output ('AL321_MATCHED_DEVICE_NAME=' + [string]$matched[0].device_name) }"`) do set "%%A=%%B"
  set "AL321_JTAGTARGETS_PARSE_EXIT=!ERRORLEVEL!"
  if not "!AL321_JTAGTARGETS_PARSE_EXIT!"=="0" (
    type "!AL321_JTAGTARGETS_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b !AL321_JTAGTARGETS_PARSE_EXIT!
  )
  if not "!AL321_PROGRAM_TARGET_COUNT!"=="1" (
    type "!AL321_JTAGTARGETS_LOG!"
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    if "!AL321_STARTED_HW_SERVER!"=="1" powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
    exit /b 2
  )
  echo [INFO] AL321 operation status.
  echo [INFO] AL321 operation status.
  echo [INFO] AL321 operation status.
  echo [INFO] AL321 operation status.
  echo [INFO] AL321 operation status.
  set "AL321_PROGRAM_VERIFY="
  if "%WRITE_VERIFY%"=="1" set "AL321_PROGRAM_VERIFY=-verify"
  set "AL321_PROGRAM_FLASH_LOG=%TEMP%\pcids_al321_program_flash_%TASK_ID%.log"
  if "%TASK_ID%"=="" set "AL321_PROGRAM_FLASH_LOG=%TEMP%\pcids_al321_program_flash.log"
  echo [EXEC] "%PROGRAM_FLASH_EXE%" !AL321_PROGRAM_VERIFY! -f "%FIRMWARE_PATH%" -offset "%START_ADDRESS%" -flash_type "!AL321_PROGRAM_FLASH_TYPE!" -fsbl "%TARGET_CONFIG_FILE%" -target_id "!AL321_PROGRAM_TARGET_ID!" -url TCP:127.0.0.1:3121
  powershell -NoProfile -ExecutionPolicy Bypass -File "!AL321_PROGRAM_FLASH_STREAM_SCRIPT!" -ProgramFlashExe "%PROGRAM_FLASH_EXE%" -WriteVerify "%WRITE_VERIFY%" -FirmwarePath "%FIRMWARE_PATH%" -StartAddress "%START_ADDRESS%" -FlashType "!AL321_PROGRAM_FLASH_TYPE!" -FsblPath "%TARGET_CONFIG_FILE%" -TargetId "!AL321_PROGRAM_TARGET_ID!" -Url "TCP:127.0.0.1:3121" -LogPath "!AL321_PROGRAM_FLASH_LOG!"
  set "AL321_PROGRAM_FLASH_EXIT=!ERRORLEVEL!"
  if not "!AL321_PROGRAM_FLASH_EXIT!"=="0" (
    findstr /I /C:"Given target do not exist" "!AL321_PROGRAM_FLASH_LOG!" >nul
    if not errorlevel 1 if not "!AL321_PROGRAM_TARGET_NAME!"=="" (
      echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
      echo [EXEC] "%PROGRAM_FLASH_EXE%" !AL321_PROGRAM_VERIFY! -f "%FIRMWARE_PATH%" -offset "%START_ADDRESS%" -flash_type "!AL321_PROGRAM_FLASH_TYPE!" -fsbl "%TARGET_CONFIG_FILE%" -target_name "!AL321_PROGRAM_TARGET_NAME!" -url TCP:127.0.0.1:3121
      powershell -NoProfile -ExecutionPolicy Bypass -File "!AL321_PROGRAM_FLASH_STREAM_SCRIPT!" -ProgramFlashExe "%PROGRAM_FLASH_EXE%" -WriteVerify "%WRITE_VERIFY%" -FirmwarePath "%FIRMWARE_PATH%" -StartAddress "%START_ADDRESS%" -FlashType "!AL321_PROGRAM_FLASH_TYPE!" -FsblPath "%TARGET_CONFIG_FILE%" -TargetName "!AL321_PROGRAM_TARGET_NAME!" -Url "TCP:127.0.0.1:3121" -LogPath "!AL321_PROGRAM_FLASH_LOG!"
      set "AL321_PROGRAM_FLASH_EXIT=!ERRORLEVEL!"
    )
  )
  findstr /I /C:"ERROR:" /C:"Flash Operation Failed" /C:"Failed to" /C:"Wrong flash_type specified" "!AL321_PROGRAM_FLASH_LOG!" >nul
  if not errorlevel 1 (
    if "!AL321_PROGRAM_FLASH_EXIT!"=="0" set "AL321_PROGRAM_FLASH_EXIT=1"
  )
  if "!AL321_STARTED_HW_SERVER!"=="1" (
    echo [INFO] AL321 operation status.
    powershell -NoProfile -Command "Stop-Process -Id !AL321_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue; Get-Process hw_server -ErrorAction SilentlyContinue | Stop-Process -Force"
  )
  if not "!AL321_PROGRAM_FLASH_EXIT!"=="0" (
    findstr /I /C:"Wrong flash_type specified" "!AL321_PROGRAM_FLASH_LOG!" >nul
    if not errorlevel 1 (
      echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    )
    findstr /I /C:"Initialization done, programming the memory" "!AL321_PROGRAM_FLASH_LOG!" >nul
    if not errorlevel 1 (
      findstr /I /C:"Problem in Connecting to Target" /C:"Flash programming initialization failed" /C:"Error getting stream information for target node" "!AL321_PROGRAM_FLASH_LOG!" >nul
      if not errorlevel 1 (
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      )
    )
    findstr /I /C:"Retrieving Flash info" "!AL321_PROGRAM_FLASH_LOG!" >nul
    if not errorlevel 1 (
      findstr /I /C:"Flash Operation Failed" "!AL321_PROGRAM_FLASH_LOG!" >nul
      if not errorlevel 1 (
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
        echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
      )
    )
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  ) else (
    if "%WRITE_VERIFY%"=="1" echo [WRITE_VERIFY] PASS
    echo [INFO] AL321 operation status.
  )
  exit /b !AL321_PROGRAM_FLASH_EXIT!
)
:PCIDS_AL321_SRAM_RUNNER
set "AL321_IS_FTDI_BINDING=0"
if /I "%BURNER_LOCATION:~0,12%"=="USB\VID_0403" set "AL321_IS_FTDI_BINDING=1"
if not "!AL321_IS_FTDI_BINDING!"=="1" goto :PCIDS_AL321_OPENFPGALOADER_SRAM
if "%XSDB_EXE%"=="" for /f "delims=" %%I in ('where xsdb.bat 2^>nul') do if "%XSDB_EXE%"=="" set "XSDB_EXE=%%I"
if "%XSDB_EXE%"=="" for /f "delims=" %%I in ('where xsdb.exe 2^>nul') do if "%XSDB_EXE%"=="" set "XSDB_EXE=%%I"
if "%HW_SERVER_EXE%"=="" for /f "delims=" %%I in ('where hw_server.bat 2^>nul') do if "%HW_SERVER_EXE%"=="" set "HW_SERVER_EXE=%%I"
if "%HW_SERVER_EXE%"=="" for /f "delims=" %%I in ('where hw_server.exe 2^>nul') do if "%HW_SERVER_EXE%"=="" set "HW_SERVER_EXE=%%I"
if "%XSDB_EXE%"=="" (
  echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
  goto :PCIDS_AL321_OPENFPGALOADER_SRAM
)
if "%HW_SERVER_EXE%"=="" (
  echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
  goto :PCIDS_AL321_OPENFPGALOADER_SRAM
)
if not exist "%XSDB_EXE%" (
  echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
  goto :PCIDS_AL321_OPENFPGALOADER_SRAM
)
if not exist "%HW_SERVER_EXE%" (
  echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
  goto :PCIDS_AL321_OPENFPGALOADER_SRAM
)
if "%BURNER_SN%"=="" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
for %%I in ("%FIRMWARE_PATH%") do set "AL321_AMD_SRAM_EXT=%%~xI"
if /I not "!AL321_AMD_SRAM_EXT!"==".bit" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
set "AL321_SRAM_XSDB_SCRIPT=%PCIDS_BURNER_SCRIPTS_DIR%\burner_scripts\al321_xsdb_sram.tcl"
if not exist "!AL321_SRAM_XSDB_SCRIPT!" (
  echo [ERROR] Bundled burner helper not found: !AL321_SRAM_XSDB_SCRIPT!
  exit /b 127
)
set "AL321_SRAM_XSDB_LOG=%TEMP%\pcids_al321_sram_xsdb_%TASK_ID%.log"
if "%TASK_ID%"=="" set "AL321_SRAM_XSDB_LOG=%TEMP%\pcids_al321_sram_xsdb.log"
set "AL321_SRAM_STARTED_HW_SERVER=0"
set "AL321_SRAM_HW_SERVER_PID="
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$client=New-Object System.Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1',3121); '1' } catch { '0' } finally { $client.Dispose() }"`) do set "AL321_SRAM_HW_SERVER_READY=%%I"
if "!AL321_SRAM_HW_SERVER_READY!"=="1" goto :PCIDS_AL321_SRAM_HW_SERVER_READY
echo [INFO] AL321 operation status.
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$proc=Start-Process -FilePath $env:HW_SERVER_EXE -PassThru -WindowStyle Hidden; [Console]::Out.WriteLine([string]$proc.Id)"`) do set "AL321_SRAM_HW_SERVER_PID=%%I"
if "!AL321_SRAM_HW_SERVER_PID!"=="" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
set "AL321_SRAM_STARTED_HW_SERVER=1"
set "AL321_SRAM_HW_SERVER_READY=0"
for /L %%S in (1,1,20) do if "!AL321_SRAM_HW_SERVER_READY!"=="0" (
  timeout /t 1 >nul
  for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$client=New-Object System.Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1',3121); '1' } catch { '0' } finally { $client.Dispose() }"`) do set "AL321_SRAM_HW_SERVER_READY=%%I"
)
if not "!AL321_SRAM_HW_SERVER_READY!"=="1" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  powershell -NoProfile -Command "Stop-Process -Id !AL321_SRAM_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue"
  exit /b 2
)
:PCIDS_AL321_SRAM_HW_SERVER_READY
  echo [INFO] AL321 operation status.
echo [EXEC] "%XSDB_EXE%" "!AL321_SRAM_XSDB_SCRIPT!"
call "%XSDB_EXE%" "!AL321_SRAM_XSDB_SCRIPT!" >"!AL321_SRAM_XSDB_LOG!" 2>&1
set "AL321_SRAM_XSDB_EXIT=!ERRORLEVEL!"
type "!AL321_SRAM_XSDB_LOG!"
if "!AL321_SRAM_STARTED_HW_SERVER!"=="1" (
  echo [INFO] AL321 operation status.
  powershell -NoProfile -Command "Stop-Process -Id !AL321_SRAM_HW_SERVER_PID! -Force -ErrorAction SilentlyContinue"
)

if not "!AL321_SRAM_XSDB_EXIT!"=="0" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
) else (
  echo [INFO] AL321 operation status.
)
exit /b !AL321_SRAM_XSDB_EXIT!
:PCIDS_AL321_OPENFPGALOADER_SRAM
if "%OPENFPGALOADER_EXE%"=="" for /f "delims=" %%I in ('where openFPGALoader.exe 2^>nul') do if "%OPENFPGALOADER_EXE%"=="" set "OPENFPGALOADER_EXE=%%I"
if "%OPENFPGALOADER_EXE%"=="" for /f "delims=" %%I in ('where openFPGALoader 2^>nul') do if "%OPENFPGALOADER_EXE%"=="" set "OPENFPGALOADER_EXE=%%I"
if "%OPENFPGALOADER_EXE%"=="" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 127
)
if not exist "%OPENFPGALOADER_EXE%" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 127
)
set "AL321_MODE_FLAG=-m"
set "AL321_DETECT_FLASH_FLAG="
set "AL321_VERIFY_FLAG="
set "AL321_RESET_FLAG="
if "%COMPLETION_ACTION%"=="????" set "AL321_RESET_FLAG=-r"
if /I "%COMPLETION_ACTION%"=="reset-run" set "AL321_RESET_FLAG=-r"
if /I "%COMPLETION_ACTION%"=="run" set "AL321_RESET_FLAG=-r"
if "%COMPLETION_ACTION%"=="???" set "AL321_RESET_FLAG=-r"
if /I "%COMPLETION_ACTION%"=="reset-halt" (
  echo [WARN] AL321 operation warning; inspect task parameters and preceding output.
  set "AL321_RESET_FLAG=-r"
)
set "AL321_FREQ_ARG="
if not "%WRITE_SPEED_KHZ%"=="" set "AL321_FREQ_ARG=--freq %WRITE_SPEED_KHZ%000"
set "AL321_OFFSET_ARG="
if not "%START_ADDRESS%"=="" set "AL321_OFFSET_ARG=-o %START_ADDRESS%"
set "AL321_ERASE_ARG="
if /I "%AL321_OPERATION_MODE%"=="flash" if "%ERASE_MODE%"=="????" set "AL321_ERASE_ARG=--bulk-erase"
if /I "%AL321_OPERATION_MODE%"=="flash" if /I "%ERASE_MODE%"=="chip" set "AL321_ERASE_ARG=--bulk-erase"
if /I "%AL321_OPERATION_MODE%"=="flash" if /I "%ERASE_MODE%"=="all" set "AL321_ERASE_ARG=--bulk-erase"
for %%I in ("%FIRMWARE_PATH%") do set "AL321_FIRMWARE_EXT=%%~xI"
if /I not "%AL321_OPERATION_MODE%"=="flash" if /I "!AL321_FIRMWARE_EXT!"==".bin" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
for %%I in ("%OPENFPGALOADER_EXE%") do set "AL321_OPENFPGALOADER_DIR=%%~dpI"
set "AL321_DEVICE_COUNT=0"
set "AL321_MATCHED_COUNT=0"
set "AL321_ONLY_PID="
set "AL321_ONLY_INSTANCE="
set "AL321_IS_FTDI=0"
for /f "usebackq delims=" %%L in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $location=[string]$env:BURNER_LOCATION; $locationPrefix=''; if ($location -match '^(USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4})\\') { $locationPrefix=$Matches[1].ToUpperInvariant() }; $prefixes=@('USB\VID_03FD&PID_0007','USB\VID_03FD&PID_0008','USB\VID_03FD&PID_000F','USB\VID_03FD&PID_0013','USB\VID_03FD&PID_000D'); if ($locationPrefix) { $prefixes += $locationPrefix } else { $prefixes += 'USB\VID_0403&PID_6014' }; if (Get-Command Get-PnpDevice -ErrorAction SilentlyContinue) { $devices=Get-PnpDevice -PresentOnly | Where-Object { $id=[string]$_.InstanceId; $id -and (($prefixes | Where-Object { $id.StartsWith($_) }).Count -gt 0) } | Select-Object -ExpandProperty InstanceId } else { $devices=Get-CimInstance Win32_PnPEntity | Where-Object { $id=[string]$_.PNPDeviceID; $id -and (($prefixes | Where-Object { $id.StartsWith($_) }).Count -gt 0) } | Select-Object -ExpandProperty PNPDeviceID }; foreach ($id in $devices | Select-Object -Unique) { if ($id -match 'PID_([0-9A-F]{4})') { Write-Output ($Matches[1] + ';' + $id) } }"`) do (
  set /a AL321_DEVICE_COUNT+=1
  for /f "tokens=1,* delims=;" %%A in ("%%L") do (
    if "%BURNER_SN%"=="" (
      set "AL321_ONLY_PID=%%A"
      set "AL321_ONLY_INSTANCE=%%B"
    ) else (
      echo "%%B" | findstr /I /C:"%BURNER_SN%" >nul
      if not errorlevel 1 (
        set /a AL321_MATCHED_COUNT+=1
        set "AL321_ONLY_PID=%%A"
        set "AL321_ONLY_INSTANCE=%%B"
      )
    )
  )
)
if "!AL321_DEVICE_COUNT!"=="0" (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if not "%BURNER_SN%"=="" (
  if not "!AL321_MATCHED_COUNT!"=="1" (
    echo [ERROR] BURNER_SN=%BURNER_SN% matched !AL321_MATCHED_COUNT! of !AL321_DEVICE_COUNT! AL321-compatible devices; refusing to proceed.
    exit /b 2
  )
  echo [INFO] Selected BURNER_SN=%BURNER_SN% from !AL321_DEVICE_COUNT! AL321-compatible devices.
) else (
  if not "!AL321_DEVICE_COUNT!"=="1" (
    echo [ERROR] Found !AL321_DEVICE_COUNT! AL321-compatible devices without BURNER_SN; refusing to guess.
    exit /b 2
  )
  echo [INFO] One AL321-compatible device found without BURNER_SN: !AL321_ONLY_INSTANCE!
)
if /I "!AL321_ONLY_INSTANCE:~0,12!"=="USB\VID_0403" set "AL321_IS_FTDI=1"
set "AL321_CABLE="
set "AL321_PROBE_FW_ARG="
set "AL321_USB_SELECTOR="
if "!AL321_IS_FTDI!"=="1" if not "%BURNER_SN%"=="" set "AL321_USB_SELECTOR=--usb-serial-num "%BURNER_SN%""
set "AL321_DETECT_LOG=%TEMP%\pcids_al321_detect_%TASK_ID%.log"
if "%TASK_ID%"=="" set "AL321_DETECT_LOG=%TEMP%\pcids_al321_detect.log"
if "!AL321_IS_FTDI!"=="1" (
  if not "%AL321_OPENFPGALOADER_CABLE%"=="" set "AL321_CABLE=%AL321_OPENFPGALOADER_CABLE%"
  if not defined AL321_CABLE (
    echo [INFO] AL321 operation status.
    for %%C in (ft232 digilent_hs2 digilent_hs3 digilent_ad jtag-smt2-nc gatemate_pgm) do if not defined AL321_CABLE (
      del /f /q "!AL321_DETECT_LOG!" >nul 2>nul
      "%OPENFPGALOADER_EXE%" -c %%C !AL321_USB_SELECTOR! !AL321_FREQ_ARG! --detect -v >"!AL321_DETECT_LOG!" 2>&1
      if "!ERRORLEVEL!"=="0" (
        findstr /I /C:"found 0 devices" /C:"Error:" "!AL321_DETECT_LOG!" >nul
        if errorlevel 1 set "AL321_CABLE=%%C"
      )
    )
  )
  if not defined AL321_CABLE (
    echo [ERROR] AL321 was found, but openFPGALoader found no target on the JTAG chain.
    echo [ERROR] Check target power, JTAG wiring, boot-mode switches, and the FPGA JTAG chain.
    echo [ERROR] Install the AL321 WinUSB driver, or set AL321_OPENFPGALOADER_CABLE when the cable type is known.
    exit /b 2
  )
  echo [INFO] AL321 operation status.
) else if /I "!AL321_ONLY_PID!"=="0008" (
  set "AL321_CABLE=xilinxPlatformCableUsb"
) else if /I "!AL321_ONLY_PID!"=="0013" (
  set "AL321_CABLE=xilinxPlatformCableUsb"
  set "AL321_PROBE_FIRMWARE=!AL321_OPENFPGALOADER_DIR!share\openFPGALoader\compat\firmware\xusb_xp2.hex"
  if not exist "!AL321_PROBE_FIRMWARE!" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  set "AL321_PROBE_FW_ARG=--probe-firmware ""!AL321_PROBE_FIRMWARE!"""
) else if /I "!AL321_ONLY_PID!"=="000D" (
  set "AL321_CABLE=xilinxPlatformCableUsb_alt"
  set "AL321_PROBE_FIRMWARE=!AL321_OPENFPGALOADER_DIR!share\openFPGALoader\compat\firmware\xusb_emb.hex"
  if not exist "!AL321_PROBE_FIRMWARE!" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  set "AL321_PROBE_FW_ARG=--probe-firmware ""!AL321_PROBE_FIRMWARE!"""
) else (
  echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if /I "%AL321_OPERATION_MODE%"=="flash" (
  echo [INFO] AL321 operation status.
  echo [EXEC] "%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! --detect !AL321_DETECT_FLASH_FLAG! -v
  del /f /q "!AL321_DETECT_LOG!" >nul 2>nul
  "%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! --detect !AL321_DETECT_FLASH_FLAG! -v >"!AL321_DETECT_LOG!" 2>&1
  set "AL321_DETECT_EXIT=!ERRORLEVEL!"
  type "!AL321_DETECT_LOG!"
  findstr /I /C:"SPI Flash access is only available from PSU side" /C:"can't flash non-volatile memory for ZynqMP devices" "!AL321_DETECT_LOG!" >nul
  if not errorlevel 1 (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  if not "!AL321_DETECT_EXIT!"=="0" (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  findstr /I /C:"found 0 devices" /C:"Error:" "!AL321_DETECT_LOG!" >nul
  if not errorlevel 1 (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  echo [INFO] AL321 operation status.
) else (
  echo [INFO] AL321 operation status.
  echo [EXEC] "%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! --detect -v
  del /f /q "!AL321_DETECT_LOG!" >nul 2>nul
  "%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! --detect -v >"!AL321_DETECT_LOG!" 2>&1
  set "AL321_DETECT_EXIT=!ERRORLEVEL!"
  type "!AL321_DETECT_LOG!"
  if not "!AL321_DETECT_EXIT!"=="0" (
    echo [ERROR] Cannot detect the target FPGA; check the USB driver, connection, and probe firmware.
    exit /b 2
  )
  findstr /I /C:"found 0 devices" /C:"Error:" "!AL321_DETECT_LOG!" >nul
  if not errorlevel 1 (
    echo [ERROR] AL321 operation failed; inspect task parameters and preceding output.
    exit /b 2
  )
  echo [INFO] AL321 operation status.
)
echo [EXEC] "%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! !AL321_ERASE_ARG! !AL321_OFFSET_ARG! !AL321_MODE_FLAG! !AL321_VERIFY_FLAG! !AL321_RESET_FLAG! "%FIRMWARE_PATH%"
"%OPENFPGALOADER_EXE%" -c !AL321_CABLE! !AL321_USB_SELECTOR! !AL321_PROBE_FW_ARG! !AL321_FREQ_ARG! !AL321_ERASE_ARG! !AL321_OFFSET_ARG! !AL321_MODE_FLAG! !AL321_VERIFY_FLAG! !AL321_RESET_FLAG! "%FIRMWARE_PATH%"
exit /b !ERRORLEVEL!
