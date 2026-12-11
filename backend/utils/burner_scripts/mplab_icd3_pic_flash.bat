@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=mplab_icd3_pic_flash"
set "BURNER_NAME=MPLAB ICD 3 DV164035"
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
  echo [ERROR] Missing FIRMWARE_PATH. Check the task configuration.
  exit /b 2
)
if not exist "%FIRMWARE_PATH%" (
  echo [ERROR] Firmware file not found: %FIRMWARE_PATH%
  exit /b 2
)

if "%IPECMD_EXE%"=="" set "IPECMD_EXE=%ProgramFiles%\Microchip\MPLABX\v6.20\mplab_platform\mplab_ipe\ipecmd.exe"
if not exist "%IPECMD_EXE%" for /f "delims=" %%I in ('where ipecmd.exe 2^>nul') do if "%IPECMD_EXE%"=="" set "IPECMD_EXE=%%I"
if not exist "%IPECMD_EXE%" (
  echo [ERROR] MPLAB IPE ipecmd.exe was not found. Install MPLAB X IPE or set IPECMD_EXE.
  exit /b 127
)
for %%I in ("%IPECMD_EXE%") do set "MPLABX_ROOT=%%~dpI..\.."
set "MPLAB_JAVA_BIN="
for /d %%J in ("%MPLABX_ROOT%\sys\java\*\bin") do if exist "%%~fJ\java.exe" set "MPLAB_JAVA_BIN=%%~fJ"
if not "%MPLAB_JAVA_BIN%"=="" (
  set "PATH=%MPLAB_JAVA_BIN%;%PATH%"
  echo [INFO] Using MPLAB bundled Java: %MPLAB_JAVA_BIN%
)
if "%TARGET_CHIP%"=="" (
  echo [ERROR] TARGET_CHIP is required for MPLAB ICD3.
  exit /b 2
)
set "IPECMD_LOG=%TEMP%\pcids_ipecmd_%TASK_ID%.log"
if "%TASK_ID%"=="" set "IPECMD_LOG=%TEMP%\pcids_ipecmd.log"
del /f /q "%IPECMD_LOG%" >nul 2>nul

set "MPLAB_ERASE_MODE_KEY=%MPLAB_ERASE_MODE_KEY%"
if "%MPLAB_ERASE_MODE_KEY%"=="" if "%ERASE_MODE%"=="????" set "MPLAB_ERASE_MODE_KEY=chip"
if "%MPLAB_ERASE_MODE_KEY%"=="" if "%ERASE_MODE%"=="???????" set "MPLAB_ERASE_MODE_KEY=no-erase"
if "%MPLAB_ERASE_MODE_KEY%"=="" if /I "%ERASE_MODE%"=="chip" set "MPLAB_ERASE_MODE_KEY=chip"
if "%MPLAB_ERASE_MODE_KEY%"=="" if /I "%ERASE_MODE%"=="all" set "MPLAB_ERASE_MODE_KEY=chip"
if "%MPLAB_ERASE_MODE_KEY%"=="" if /I "%ERASE_MODE%"=="no-erase" set "MPLAB_ERASE_MODE_KEY=no-erase"
set "MPLAB_EEPROM_WRITE_KEY=%MPLAB_EEPROM_WRITE_KEY%"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if "%EEPROM_WRITE%"=="?" set "MPLAB_EEPROM_WRITE_KEY=yes"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if "%EEPROM_WRITE%"=="?" set "MPLAB_EEPROM_WRITE_KEY=no"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if /I "%EEPROM_WRITE%"=="yes" set "MPLAB_EEPROM_WRITE_KEY=yes"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if /I "%EEPROM_WRITE%"=="true" set "MPLAB_EEPROM_WRITE_KEY=yes"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if "%EEPROM_WRITE%"=="1" set "MPLAB_EEPROM_WRITE_KEY=yes"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if /I "%EEPROM_WRITE%"=="no" set "MPLAB_EEPROM_WRITE_KEY=no"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if /I "%EEPROM_WRITE%"=="false" set "MPLAB_EEPROM_WRITE_KEY=no"
if "%MPLAB_EEPROM_WRITE_KEY%"=="" if "%EEPROM_WRITE%"=="0" set "MPLAB_EEPROM_WRITE_KEY=no"
set "MPLAB_COMPLETION_ACTION_KEY=%MPLAB_COMPLETION_ACTION_KEY%"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if "%COMPLETION_ACTION%"=="???????" set "MPLAB_COMPLETION_ACTION_KEY=reset-run"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if "%COMPLETION_ACTION%"=="???????" set "MPLAB_COMPLETION_ACTION_KEY=hold-reset"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if /I "%COMPLETION_ACTION%"=="reset-run" set "MPLAB_COMPLETION_ACTION_KEY=reset-run"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if /I "%COMPLETION_ACTION%"=="run" set "MPLAB_COMPLETION_ACTION_KEY=reset-run"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if /I "%COMPLETION_ACTION%"=="hold-reset" set "MPLAB_COMPLETION_ACTION_KEY=hold-reset"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if /I "%COMPLETION_ACTION%"=="none" set "MPLAB_COMPLETION_ACTION_KEY=hold-reset"
if "%MPLAB_COMPLETION_ACTION_KEY%"=="" if /I "%COMPLETION_ACTION%"=="off" set "MPLAB_COMPLETION_ACTION_KEY=hold-reset"
set "MPLAB_BLANK_CHECK_KEY=%MPLAB_BLANK_CHECK_KEY%"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if "%BLANK_CHECK%"=="?" set "MPLAB_BLANK_CHECK_KEY=yes"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if "%BLANK_CHECK%"=="?" set "MPLAB_BLANK_CHECK_KEY=no"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if /I "%BLANK_CHECK%"=="yes" set "MPLAB_BLANK_CHECK_KEY=yes"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if /I "%BLANK_CHECK%"=="true" set "MPLAB_BLANK_CHECK_KEY=yes"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if "%BLANK_CHECK%"=="1" set "MPLAB_BLANK_CHECK_KEY=yes"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if /I "%BLANK_CHECK%"=="no" set "MPLAB_BLANK_CHECK_KEY=no"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if /I "%BLANK_CHECK%"=="false" set "MPLAB_BLANK_CHECK_KEY=no"
if "%MPLAB_BLANK_CHECK_KEY%"=="" if "%BLANK_CHECK%"=="0" set "MPLAB_BLANK_CHECK_KEY=no"
set "MPLAB_EXECUTE_PROGRAM_KEY=%MPLAB_EXECUTE_PROGRAM_KEY%"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if "%EXECUTE_PROGRAM%"=="?" set "MPLAB_EXECUTE_PROGRAM_KEY=yes"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if "%EXECUTE_PROGRAM%"=="?" set "MPLAB_EXECUTE_PROGRAM_KEY=no"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if /I "%EXECUTE_PROGRAM%"=="yes" set "MPLAB_EXECUTE_PROGRAM_KEY=yes"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if /I "%EXECUTE_PROGRAM%"=="true" set "MPLAB_EXECUTE_PROGRAM_KEY=yes"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if "%EXECUTE_PROGRAM%"=="1" set "MPLAB_EXECUTE_PROGRAM_KEY=yes"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if /I "%EXECUTE_PROGRAM%"=="no" set "MPLAB_EXECUTE_PROGRAM_KEY=no"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if /I "%EXECUTE_PROGRAM%"=="false" set "MPLAB_EXECUTE_PROGRAM_KEY=no"
if "%MPLAB_EXECUTE_PROGRAM_KEY%"=="" if "%EXECUTE_PROGRAM%"=="0" set "MPLAB_EXECUTE_PROGRAM_KEY=no"

set "IPECMD_NO_ERASE_ARG="
if /I "%MPLAB_ERASE_MODE_KEY%"=="no-erase" set "IPECMD_NO_ERASE_ARG=-OH"


set "IPECMD_PRESERVE_EE_ARG="
if /I "%MPLAB_EEPROM_WRITE_KEY%"=="no" set "IPECMD_PRESERVE_EE_ARG=-Z"
rem dsPIC30 CodeGuard requires the Boot, Secure and General segments to be
rem handled together.  Do not preserve EEPROM (-Z) for this family; the
rem known-good ICD3 command is direct -M and lets IPECMD erase/program it.
if /I "%TARGET_CHIP:~0,3%"=="30F" set "IPECMD_PRESERVE_EE_ARG="
if /I "%TARGET_CHIP:~0,7%"=="dsPIC30" set "IPECMD_PRESERVE_EE_ARG="

set "IPECMD_VERIFY_ARG="
if "%WRITE_VERIFY%"=="1" set "IPECMD_VERIFY_ARG=-YP -YC"
if /I "%WRITE_VERIFY%"=="true" set "IPECMD_VERIFY_ARG=-YP -YC"
if /I "%WRITE_VERIFY%"=="yes" set "IPECMD_VERIFY_ARG=-YP -YC"
if not "%IPECMD_VERIFY_ARG%"=="" (
  if /I "%MPLAB_EEPROM_WRITE_KEY%"=="yes" set "IPECMD_VERIFY_ARG=!IPECMD_VERIFY_ARG! -YE"
)

set "IPECMD_RUN_ARG="
if /I "%MPLAB_COMPLETION_ACTION_KEY%"=="reset-run" set "IPECMD_RUN_ARG=-OL"

set "IPECMD_DO_BLANK=0"
if /I "%MPLAB_BLANK_CHECK_KEY%"=="yes" set "IPECMD_DO_BLANK=1"

set "IPECMD_PROGRAM_ARG=-M"
if /I "%MPLAB_EEPROM_WRITE_KEY%"=="no" set "IPECMD_PROGRAM_ARG=-MP -MC"
set "IPECMD_DO_PROGRAM=1"
if /I "%MPLAB_EXECUTE_PROGRAM_KEY%"=="no" set "IPECMD_DO_PROGRAM=0"

set "IPECMD_EXIT=0"
rem ICD3/dsPIC30 performs the full erase as part of -M.  A standalone
rem -E is rejected by this target, while the proven direct program flow
rem emits "Device Erased" and then writes the image successfully.
if "!IPECMD_DO_BLANK!"=="1" (
  echo [EXEC] "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -C
  "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -C >>"%IPECMD_LOG%" 2>&1
  set "IPECMD_EXIT=!ERRORLEVEL!"
  if not "!IPECMD_EXIT!"=="0" goto PCIDS_IPECMD_DONE
)

if "!IPECMD_DO_PROGRAM!"=="1" (
  set "IPECMD_PROGRAM_RUN_ARG=!IPECMD_RUN_ARG!"
  if not "!IPECMD_VERIFY_ARG!"=="" set "IPECMD_PROGRAM_RUN_ARG="
  echo [EXEC] "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -F"%FIRMWARE_PATH%" !IPECMD_PROGRAM_ARG! !IPECMD_NO_ERASE_ARG! !IPECMD_PRESERVE_EE_ARG! !IPECMD_PROGRAM_RUN_ARG!
  "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -F"%FIRMWARE_PATH%" !IPECMD_PROGRAM_ARG! !IPECMD_NO_ERASE_ARG! !IPECMD_PRESERVE_EE_ARG! !IPECMD_PROGRAM_RUN_ARG! >>"%IPECMD_LOG%" 2>&1
  set "IPECMD_EXIT=!ERRORLEVEL!"
  if not "!IPECMD_EXIT!"=="0" goto PCIDS_IPECMD_DONE
  if not "!IPECMD_VERIFY_ARG!"=="" (
    echo [EXEC] "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -F"%FIRMWARE_PATH%" !IPECMD_VERIFY_ARG! !IPECMD_RUN_ARG!
    "%IPECMD_EXE%" -TPICD3 -P%TARGET_CHIP% -F"%FIRMWARE_PATH%" !IPECMD_VERIFY_ARG! !IPECMD_RUN_ARG! >>"%IPECMD_LOG%" 2>&1
    set "IPECMD_EXIT=!ERRORLEVEL!"
    if "!IPECMD_EXIT!"=="0" (echo [WRITE_VERIFY] PASS) else (echo [WRITE_VERIFY] FAIL)
  )
) else (
  echo [INFO] Programming step was skipped by configuration.
)

:PCIDS_IPECMD_DONE
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; $path=$env:IPECMD_LOG; if (-not (Test-Path -LiteralPath $path)) { Write-Output '[WARN] IPECMD ????????'; exit 0 }; $bytes=[IO.File]::ReadAllBytes($path); $encodings=@([Text.Encoding]::GetEncoding('GB18030'),[Text.Encoding]::UTF8,[Text.Encoding]::Default); $text=''; $bestScore=[int]::MaxValue; foreach ($enc in $encodings) { $candidate=$enc.GetString($bytes); $score=([regex]::Matches($candidate,'\uFFFD|???')).Count; if ($candidate -match 'Target device|DFP Version|???MPLAB|??|??|??') { $score -= 10 }; if ($score -lt $bestScore) { $bestScore=$score; $text=$candidate } }; $lines=$text -split \"`r?`n\"; Write-Output '--- IPECMD ?????? ---'; $patterns=@('Currently loaded firmware','Target device .* found','Device Erased','Erase Succeeded','????','Programming','Programmed','Program Succeeded','??/????','Verify','Verified','???','????','The operation completed','Operation Succeeded','passed','failed','Error','Could not','Unable','??'); $matched=@(); foreach ($line in $lines) { $clean=($line -replace '[^\u0009\u000A\u000D\u0020-\u007E\u4E00-\u9FFF]', '').Trim(); if (-not $clean) { continue }; foreach ($pattern in $patterns) { if ($clean -match $pattern) { $matched += $clean; break } } }; $matched | Select-Object -Unique | ForEach-Object { Write-Output ('[IPECMD] ' + $_) }; if ($matched.Count -eq 0) { Write-Output '[IPECMD] ????????????????? 40 ??'; $lines | Select-Object -Last 40 | ForEach-Object { $clean=($_ -replace '[^\u0009\u000A\u000D\u0020-\u007E\u4E00-\u9FFF]', '').Trim(); if ($clean) { Write-Output ('[IPECMD] ' + $clean) } } }"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; if ($env:IPECMD_EXIT -eq '0') { exit 0 }; $path=$env:IPECMD_LOG; if (-not (Test-Path -LiteralPath $path)) { exit 0 }; $bytes=[IO.File]::ReadAllBytes($path); $encodings=@([Text.Encoding]::GetEncoding('GB18030'),[Text.Encoding]::UTF8,[Text.Encoding]::Default); $text=''; $bestScore=[int]::MaxValue; foreach ($enc in $encodings) { $candidate=$enc.GetString($bytes); $score=([regex]::Matches($candidate,'\uFFFD|???')).Count; if ($candidate -match 'Target device|DFP Version|???MPLAB|??|??|??') { $score -= 10 }; if ($score -lt $bestScore) { $bestScore=$score; $text=$candidate } }; $cleanLines=@(); foreach ($line in ($text -split \"`r?`n\")) { $clean=($line -replace '[^\u0009\u000A\u000D\u0020-\u007E\u4E00-\u9FFF]', '').Trim(); if ($clean) { $cleanLines += $clean } }; if ($cleanLines.Count -gt 0) { Write-Output '--- IPECMD ????? ---'; $cleanLines | Select-Object -Last 80 | ForEach-Object { Write-Output ('[IPECMD-RAW] ' + $_) } }"
exit /b !IPECMD_EXIT!
