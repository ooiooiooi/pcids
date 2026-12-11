@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=gowin_usb_cable_fpga_flash"
set "BURNER_NAME=Gowin USB Cable"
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
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if not exist "%FIRMWARE_PATH%" (
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b 2
)
        if not "%GOWIN_CMD_TEMPLATE%"=="" (
          set "PCIDS_CMD=%GOWIN_CMD_TEMPLATE%"
          set "PCIDS_CMD=!PCIDS_CMD:{firmware}=%FIRMWARE_PATH%!"
          set "PCIDS_CMD=!PCIDS_CMD:{target}=%TARGET_CHIP%!"
          set "PCIDS_CMD=!PCIDS_CMD:{probe}=%BURNER_SN%!"
          set "PCIDS_CMD=!PCIDS_CMD:{interface}=%INTERFACE_TYPE%!"
          set "PCIDS_CMD=!PCIDS_CMD:{speed}=%WRITE_SPEED_KHZ%!"
          set "PCIDS_CMD=!PCIDS_CMD:{address}=%START_ADDRESS%!"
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
          set "PCIDS_EXIT=!PCIDS_STREAM_EXIT!"
          exit /b !PCIDS_EXIT!
        )
        if "%GOWIN_PROGRAMMER_CLI%"=="" (
          echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
          echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
          exit /b 127
        )

if "%TARGET_CHIP%"=="" (
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if /I not "%INTERFACE_TYPE%"=="JTAG" (
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b 2
)
rem Some Gowin Programmer releases load MAINCMD and related
rem runtime modules through the CLI directory.  Task batches run
rem from a temporary directory, so make this independent of the
rem PCIDS application's inherited working directory and PATH.
for %%I in ("%GOWIN_PROGRAMMER_CLI%") do set "GOWIN_CLI_DIR=%%~dpI"
if "%GOWIN_CLI_DIR%"=="" (
  echo [ERROR] Unable to resolve the Gowin Programmer CLI directory.
  exit /b 127
)
set "PATH=%GOWIN_CLI_DIR%;%PATH%"
pushd "%GOWIN_CLI_DIR%" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Unable to enter the Gowin Programmer CLI directory: %GOWIN_CLI_DIR%
  exit /b 127
)
echo [INFO] Gowin Programmer runtime directory: %GOWIN_CLI_DIR%
set "GOWIN_OPERATION=2"
if "%WRITE_VERIFY%"=="1" set "GOWIN_OPERATION=4"
if /I "%WRITE_VERIFY%"=="yes" set "GOWIN_OPERATION=4"
if /I "%WRITE_VERIFY%"=="true" set "GOWIN_OPERATION=4"
if /I "%GOWIN_OPERATION_MODE%"=="flash" set "GOWIN_OPERATION=8"
if /I "%GOWIN_OPERATION_MODE%"=="flash" if "%WRITE_VERIFY%"=="1" set "GOWIN_OPERATION=9"
if /I "%GOWIN_OPERATION_MODE%"=="flash" if /I "%WRITE_VERIFY%"=="yes" set "GOWIN_OPERATION=9"
if /I "%GOWIN_OPERATION_MODE%"=="flash" if /I "%WRITE_VERIFY%"=="true" set "GOWIN_OPERATION=9"
set "GOWIN_CABLE_INDEX=%CABLE_INDEX%"
set "GOWIN_FREQUENCY=%TCK_FREQUENCY%"
if "%GOWIN_FREQUENCY%"=="" set "GOWIN_FREQUENCY=1MHz"
rem Prefer the historically validated FTDI/FT2CH mode (index 1).  The
rem environment hook restores it when installed; otherwise use the
rem bundled Gowin WinUSB fallback (index 5) when its JTAG probe passes.
if not "%GOWIN_CABLE_INDEX%"=="" goto gowin_cable_ready
set "GOWIN_CABLE_INDEX=1"
"%GOWIN_PROGRAMMER_CLI%" --scan --cable-index 1 --frequency "!GOWIN_FREQUENCY!" >nul 2>nul
if "!ERRORLEVEL!"=="0" goto gowin_cable_ready
set "GOWIN_CABLE_INDEX=5"
:gowin_cable_ready
set "GOWIN_CABLE_NAME=Gowin USB Cable(FT2CH)"
if "!GOWIN_CABLE_INDEX!"=="5" set "GOWIN_CABLE_NAME=Gowin USB Cable(WINUSB)"
rem The physical package name in TARGET_CHIP is a board property, while
rem programmer_cli requires a family alias.  Resolve that alias from the
rem connected JTAG device instead of changing the board configuration.
set "GOWIN_SCAN_LOG=%TEMP%\pcids_gowin_scan_%TASK_ID%.log"
"%GOWIN_PROGRAMMER_CLI%" --scan --cable-index !GOWIN_CABLE_INDEX! --frequency "!GOWIN_FREQUENCY!" >"!GOWIN_SCAN_LOG!" 2>&1
set "GOWIN_SCAN_EXIT=!ERRORLEVEL!"
type "!GOWIN_SCAN_LOG!"
if not "!GOWIN_SCAN_EXIT!"=="0" (
  for /F "usebackq delims=" %%L in (`findstr /I /C:"Error:" "!GOWIN_SCAN_LOG!"`) do echo [ERROR] Gowin JTAG scan: %%L
  del /f /q "!GOWIN_SCAN_LOG!" >nul 2>nul
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b !GOWIN_SCAN_EXIT!
)
set "GOWIN_DEVICE="
for /F "tokens=2" %%A in ('findstr /C:"Name:" "!GOWIN_SCAN_LOG!"') do if "!GOWIN_DEVICE!"=="" set "GOWIN_DEVICE=%%A"
del /f /q "!GOWIN_SCAN_LOG!" >nul 2>nul
if "!GOWIN_DEVICE!"=="" (
  echo [ERROR] Gowin operation failed; inspect task parameters and preceding output.
  exit /b 2
)
rem GW1N-4D SRAM verification requires the IEEE 1149 variant.
rem operation 4 reports a false mismatch at address 0 on this device;
rem operation 17 has been validated against the same bitstream.
if /I "%GOWIN_OPERATION_MODE%"=="sram" if /I "!GOWIN_DEVICE:~-1!"=="D" if "%WRITE_VERIFY%"=="1" (
  set "GOWIN_OPERATION=17"
  echo [INFO] Gowin SRAM JTAG 1149 verification selected for !GOWIN_DEVICE!.
)
if /I "%GOWIN_OPERATION_MODE%"=="sram" if /I "!GOWIN_DEVICE:~-1!"=="D" if /I "%WRITE_VERIFY%"=="yes" (
  set "GOWIN_OPERATION=17"
  echo [INFO] Gowin SRAM JTAG 1149 verification selected for !GOWIN_DEVICE!.
)
if /I "%GOWIN_OPERATION_MODE%"=="sram" if /I "!GOWIN_DEVICE:~-1!"=="D" if /I "%WRITE_VERIFY%"=="true" (
  set "GOWIN_OPERATION=17"
  echo [INFO] Gowin SRAM JTAG 1149 verification selected for !GOWIN_DEVICE!.
)
rem GW1N-4D is an embedded-Flash part.  Its Flash persistence path is
rem embFlash (5/6), not an external SPI exFlash (8/9).
if /I "%GOWIN_OPERATION_MODE%"=="flash" if /I "!GOWIN_DEVICE:~-1!"=="D" (
  set "GOWIN_OPERATION=5"
  if "%WRITE_VERIFY%"=="1" set "GOWIN_OPERATION=6"
  if /I "%WRITE_VERIFY%"=="yes" set "GOWIN_OPERATION=6"
  if /I "%WRITE_VERIFY%"=="true" set "GOWIN_OPERATION=6"
  echo [INFO] Gowin embedded Flash selected for !GOWIN_DEVICE!.
)
echo [INFO] Gowin operation=!GOWIN_OPERATION! target=!GOWIN_DEVICE! cable=!GOWIN_CABLE_NAME!/!GOWIN_CABLE_INDEX! frequency=!GOWIN_FREQUENCY!
if /I "%GOWIN_OPERATION_MODE%"=="flash" (
  echo [WARN] Gowin operation warning; inspect task parameters and preceding output.
)
rem Gowin cable name contains parentheses.  Invoke the vendor CLI directly
rem so cmd.exe does not reinterpret it while forwarding a command string.
echo [EXEC] "%GOWIN_PROGRAMMER_CLI%" --device "!GOWIN_DEVICE!" --operation_index !GOWIN_OPERATION! --fsFile "%FIRMWARE_PATH%" --cable "!GOWIN_CABLE_NAME!" --cable-index !GOWIN_CABLE_INDEX! --frequency "!GOWIN_FREQUENCY!"
set "GOWIN_RUN_LOG=%TEMP%\pcids_gowin_run_%TASK_ID%.log"
"%GOWIN_PROGRAMMER_CLI%" --device "!GOWIN_DEVICE!" --operation_index !GOWIN_OPERATION! --fsFile "%FIRMWARE_PATH%" --cable "!GOWIN_CABLE_NAME!" --cable-index !GOWIN_CABLE_INDEX! --frequency "!GOWIN_FREQUENCY!" >"!GOWIN_RUN_LOG!" 2>&1
set "GOWIN_EXIT=!ERRORLEVEL!"
type "!GOWIN_RUN_LOG!"
rem Some Programmer versions print an error but return exit code 0.
findstr /I /C:"Error:" /C:"Verify failed" "!GOWIN_RUN_LOG!" >nul
if not errorlevel 1 (
  for /F "usebackq delims=" %%L in (`findstr /I /C:"Error:" /C:"Verify failed" "!GOWIN_RUN_LOG!"`) do echo [ERROR] Gowin Programmer: %%L
  set "GOWIN_EXIT=64"
)
del /f /q "!GOWIN_RUN_LOG!" >nul 2>nul
if not "!GOWIN_EXIT!"=="0" exit /b !GOWIN_EXIT!
if "%WRITE_VERIFY%"=="1" echo [WRITE_VERIFY] PASS
if /I not "%GOWIN_COMPLETION_ACTION_MODE%"=="reset" exit /b 0
echo [INFO] Gowin completion action: reset/reprogram.
echo [EXEC] "%GOWIN_PROGRAMMER_CLI%" --device "!GOWIN_DEVICE!" --operation_index 1 --cable "!GOWIN_CABLE_NAME!" --cable-index !GOWIN_CABLE_INDEX! --frequency "!GOWIN_FREQUENCY!"
set "GOWIN_RESET_LOG=%TEMP%\pcids_gowin_reset_%TASK_ID%.log"
"%GOWIN_PROGRAMMER_CLI%" --device "!GOWIN_DEVICE!" --operation_index 1 --cable "!GOWIN_CABLE_NAME!" --cable-index !GOWIN_CABLE_INDEX! --frequency "!GOWIN_FREQUENCY!" >"!GOWIN_RESET_LOG!" 2>&1
set "GOWIN_RESET_EXIT=!ERRORLEVEL!"
type "!GOWIN_RESET_LOG!"
findstr /I /C:"Error:" "!GOWIN_RESET_LOG!" >nul
if not errorlevel 1 (
  for /F "usebackq delims=" %%L in (`findstr /I /C:"Error:" "!GOWIN_RESET_LOG!"`) do echo [ERROR] Gowin reset/reprogram: %%L
  set "GOWIN_RESET_EXIT=65"
)
del /f /q "!GOWIN_RESET_LOG!" >nul 2>nul
exit /b !GOWIN_RESET_EXIT!
