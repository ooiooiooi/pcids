@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=altera_blaster_ii_cpld_flash"
set "BURNER_NAME=Altera Blaster II"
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
  echo [ERROR] Altera Blaster II operation failed; inspect task parameters and preceding output.
  exit /b 2
)
if not exist "%FIRMWARE_PATH%" (
  echo [ERROR] Altera Blaster II operation failed; inspect task parameters and preceding output.
  exit /b 2
)

if "%QUARTUS_PGM%"=="" for /f "delims=" %%I in ('where quartus_pgm.exe 2^>nul') do if "%QUARTUS_PGM%"=="" set "QUARTUS_PGM=%%I"
if "%QUARTUS_PGM%"=="" (
  echo [ERROR] Altera Blaster II operation failed; inspect task parameters and preceding output.
  exit /b 127
)
set "CABLE_NAME=USB-BlasterII"
if not "%CABLE_INDEX%"=="" if not "%CABLE_INDEX%"=="0" set "CABLE_NAME=USB-BlasterII [USB-%CABLE_INDEX%]"
set "QUARTUS_CHAIN_LOG=%TEMP%\pcids_quartus_chain_%TASK_ID%.log"
if "%TASK_ID%"=="" set "QUARTUS_CHAIN_LOG=%TEMP%\pcids_quartus_chain.log"
echo [INFO] Altera Blaster II operation status.
echo [EXEC] "%QUARTUS_PGM%" -c "%CABLE_NAME%" -a
"%QUARTUS_PGM%" -c "%CABLE_NAME%" -a >"%QUARTUS_CHAIN_LOG%" 2>&1
set "QUARTUS_CHAIN_EXIT=!ERRORLEVEL!"
type "%QUARTUS_CHAIN_LOG%"
if not "!QUARTUS_CHAIN_EXIT!"=="0" (
  echo [ERROR] Altera Blaster II operation failed; inspect task parameters and preceding output.
  exit /b !QUARTUS_CHAIN_EXIT!
)
findstr /I /C:"Unable to read device chain" /C:"JTAG chain broken" /C:"No JTAG devices available" "%QUARTUS_CHAIN_LOG%" >nul
if "!ERRORLEVEL!"=="0" (
  echo [ERROR] Altera Blaster II operation failed; inspect task parameters and preceding output.
  exit /b 2
)
echo [EXEC] "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "p;%FIRMWARE_PATH%"
"%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "p;%FIRMWARE_PATH%"
set "QUARTUS_PROGRAM_EXIT=!ERRORLEVEL!"
if not "!QUARTUS_PROGRAM_EXIT!"=="0" exit /b !QUARTUS_PROGRAM_EXIT!
if "%WRITE_VERIFY%"=="1" (
  echo [EXEC] "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  set "QUARTUS_VERIFY_EXIT=!ERRORLEVEL!"
  if "!QUARTUS_VERIFY_EXIT!"=="0" (echo [WRITE_VERIFY] PASS) else (echo [WRITE_VERIFY] FAIL)
  exit /b !QUARTUS_VERIFY_EXIT!
)
if /I "%WRITE_VERIFY%"=="true" (
  echo [EXEC] "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  set "QUARTUS_VERIFY_EXIT=!ERRORLEVEL!"
  if "!QUARTUS_VERIFY_EXIT!"=="0" (echo [WRITE_VERIFY] PASS) else (echo [WRITE_VERIFY] FAIL)
  exit /b !QUARTUS_VERIFY_EXIT!
)
if /I "%WRITE_VERIFY%"=="yes" (
  echo [EXEC] "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  "%QUARTUS_PGM%" -m jtag -c "%CABLE_NAME%" -o "v;%FIRMWARE_PATH%"
  set "QUARTUS_VERIFY_EXIT=!ERRORLEVEL!"
  if "!QUARTUS_VERIFY_EXIT!"=="0" (echo [WRITE_VERIFY] PASS) else (echo [WRITE_VERIFY] FAIL)
  exit /b !QUARTUS_VERIFY_EXIT!
)
echo [INFO] WRITE_VERIFY is off; Quartus verify step skipped.
exit /b 0
