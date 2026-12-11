@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=xds510plus_dsp_flash"
set "BURNER_NAME=XDS510plus"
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

if "%TARGET_CONFIG_FILE%"=="" (
  echo [ERROR] TARGET_CONFIG_FILE with ccxml is required for XDS510plus.
  exit /b 2
)
if not exist "%TARGET_CONFIG_FILE%" (
  echo [ERROR] XDS510plus target config file not found: %TARGET_CONFIG_FILE%
  exit /b 2
)
findstr /I /C:"SEED-XDS510PLUS_Connection.xml" "%TARGET_CONFIG_FILE%" >nul
if not "!ERRORLEVEL!"=="0" (
  echo [ERROR] TARGET_CONFIG_FILE is not a SEED XDS510Plus config: %TARGET_CONFIG_FILE%
  exit /b 2
)
findstr /I /C:"seedxds510plusc28x.xml" "%TARGET_CONFIG_FILE%" >nul
if not "!ERRORLEVEL!"=="0" (
  echo [ERROR] TARGET_CONFIG_FILE does not use the SEED C28x driver: %TARGET_CONFIG_FILE%
  exit /b 2
)
if "%DSS_BAT%"=="" (
  echo [ERROR] DSS_BAT was not found.
  echo [ERROR] Install Code Composer Studio 5.5 with the SEED XDS510Plus plugin.
  exit /b 127
)
if not exist "%DSS_BAT%" (
  echo [ERROR] DSS launcher not found: %DSS_BAT%
  exit /b 127
)
set "XDS510_PREFLIGHT_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\burner_scripts\xds510plus_usb_preflight.ps1"
if not exist "!XDS510_PREFLIGHT_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !XDS510_PREFLIGHT_HELPER!
  exit /b 127
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%XDS510_PREFLIGHT_HELPER%"
set "XDS510_PREFLIGHT_EXIT=!ERRORLEVEL!"
if not "!XDS510_PREFLIGHT_EXIT!"=="0" exit /b !XDS510_PREFLIGHT_EXIT!

for %%I in ("%DSS_BAT%") do set "XDS510_UNIFLASH=%%~dpI..\examples\uniflash\cmdLine\uniflash.bat"
if not exist "%XDS510_UNIFLASH%" (
  echo [ERROR] CCS 5.5 Legacy UniFlash not found: %XDS510_UNIFLASH%
  exit /b 127
)
set "XDS510_VERIFY=No verification"
if "%WRITE_VERIFY%"=="1" set "XDS510_VERIFY=Full verification"
echo [INFO] XDS510plus runner: CCS 5.5 Legacy UniFlash (validated SEED/F28335 path)
echo [EXEC] "%XDS510_UNIFLASH%" -ccxml "%TARGET_CONFIG_FILE%" -setOptions VerifyAfterProgramLoad="!XDS510_VERIFY!" -operation Erase -program "%FIRMWARE_PATH%" -targetOp restart
call "%XDS510_UNIFLASH%" -ccxml "%TARGET_CONFIG_FILE%" -setOptions VerifyAfterProgramLoad="!XDS510_VERIFY!" -operation Erase -program "%FIRMWARE_PATH%" -targetOp restart
set "XDS510_EXIT=!ERRORLEVEL!"
if "!XDS510_EXIT!"=="0" if "%WRITE_VERIFY%"=="1" echo [WRITE_VERIFY] PASS
exit /b !XDS510_EXIT!
