@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=hdsc_ccid_arm_mcu_flash"
set "BURNER_NAME=HDSC CCID"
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

rem HDSC native-agent parameter contract: {firmware} {target} {probe} {interface} {speed} {address} {erase} {action}
set "HDSC_INTERFACE=%INTERFACE_TYPE%"
echo %TARGET_CHIP% | findstr /I /R "^HC32L13" >nul
if not errorlevel 1 if /I "%HDSC_INTERFACE%"=="SWD" (
  echo [WARN] Legacy HC32L130 task requested SWD; switched to UART/ISP for V6.04 L006.
  set "HDSC_INTERFACE=UART"
)
if /I not "!HDSC_INTERFACE!"=="UART" (
  echo [ERROR] HC32L130 with HDSC CCID V6.04 L006 must use UART/ISP.
  echo [ERROR] Set INTERFACE_TYPE to UART and retry.
  exit /b 2
)
if "%TARGET_CHIP%"=="" (
  echo [ERROR] TARGET_CHIP is required for HDSC CCID.
  exit /b 2
)
if "%HDSC_CCID_AGENT%"=="" if not "%PCIDS_BUNDLED_TOOLS_DIR%"=="" if exist "%PCIDS_BUNDLED_TOOLS_DIR%\HDSC\hdsc_ccid_agent.py" set "HDSC_CCID_AGENT=%PCIDS_BUNDLED_TOOLS_DIR%\HDSC\hdsc_ccid_agent.py"
if "%HDSC_CCID_AGENT%"=="" set "HDSC_CCID_AGENT=%CD%\tools\burners\HDSC\hdsc_ccid_agent.py"
if not exist "%HDSC_CCID_AGENT%" (
  echo [ERROR] HDSC CCID agent not found: %HDSC_CCID_AGENT%
  echo [ERROR] Check PCIDS_BUNDLED_TOOLS_DIR or set HDSC_CCID_AGENT.
  exit /b 127
)
if "%HDSC_CCID_PYTHON%"=="" set "HDSC_CCID_PYTHON=python"
set "HDSC_BAUD_ARGS="
if not "%WRITE_SPEED_KHZ%"=="" set "HDSC_BAUD_ARGS=--baud-rate %WRITE_SPEED_KHZ%"
set "HDSC_ERASE_MODE_KEY=%HDSC_ERASE_MODE_KEY%"
if "%HDSC_ERASE_MODE_KEY%"=="" set "HDSC_ERASE_MODE_KEY=%ERASE_MODE%"
set "HDSC_ERASE_MODE=chip"
if "%HDSC_ERASE_MODE_KEY%"=="????" set "HDSC_ERASE_MODE=none"
if /I "%HDSC_ERASE_MODE_KEY%"=="none" set "HDSC_ERASE_MODE=none"
if /I "%HDSC_ERASE_MODE_KEY%"=="no-erase" set "HDSC_ERASE_MODE=none"
set "HDSC_COMPLETION_ACTION_KEY=%HDSC_COMPLETION_ACTION_KEY%"
if "%HDSC_COMPLETION_ACTION_KEY%"=="" set "HDSC_COMPLETION_ACTION_KEY=%COMPLETION_ACTION%"
set "HDSC_COMPLETION_ACTION=reset-run"
if /I "%HDSC_COMPLETION_ACTION_KEY%"=="none" set "HDSC_COMPLETION_ACTION=none"
if /I "%HDSC_COMPLETION_ACTION_KEY%"=="off" set "HDSC_COMPLETION_ACTION=none"
echo [EXEC] "%HDSC_CCID_PYTHON%" "%HDSC_CCID_AGENT%" flash --target-chip "%TARGET_CHIP%" --firmware "%FIRMWARE_PATH%" --erase-mode !HDSC_ERASE_MODE! --completion-action !HDSC_COMPLETION_ACTION! !HDSC_BAUD_ARGS!
"%HDSC_CCID_PYTHON%" "%HDSC_CCID_AGENT%" flash --target-chip "%TARGET_CHIP%" --firmware "%FIRMWARE_PATH%" --erase-mode !HDSC_ERASE_MODE! --completion-action !HDSC_COMPLETION_ACTION! !HDSC_BAUD_ARGS!
set "HDSC_EXIT=!ERRORLEVEL!"
if "!HDSC_EXIT!"=="0" echo [WRITE_VERIFY] PASS
exit /b !HDSC_EXIT!
