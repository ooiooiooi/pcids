import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from backend.utils.burner_automation import (
    SYSTEM_SCRIPT_CATALOG,
    _al321_openfpgaloader_runner,
    _al321_xsdb_sram_script_source,
    build_system_script_content,
)


class Al321OpenFPGALoaderScriptTests(unittest.TestCase):
    def setUp(self):
        self.content = build_system_script_content("al321_fpga_mcu_flash", "AL321")

    def test_uses_bundled_openfpgaloader_before_any_vivado_dependency(self):
        self.assertIn("OPENFPGALOADER_EXE", self.content)
        self.assertIn("where openFPGALoader.exe", self.content)
        self.assertNotIn("VIVADO_BIN", self.content)

    def test_generated_runner_has_no_stray_leading_command(self):
        runner = _al321_openfpgaloader_runner()
        self.assertFalse(runner.startswith("\\"))
        self.assertTrue(runner.startswith('set "AL321_OPERATION=%EXECUTION_OPERATION%"'))
        self.assertIn('set "AL321_OPERATION_MODE=%EXECUTION_OPERATION_MODE%"', runner)
        self.assertNotIn("\n\\\n", self.content)

    def test_keeps_template_override_and_logs_real_command(self):
        self.assertIn("AL321_CMD_TEMPLATE", self.content)
        self.assertIn("echo [EXEC] !PCIDS_CMD!", self.content)
        self.assertIn('if "%AL321_CMD_TEMPLATE%"=="" goto :PCIDS_AL321_DEFAULT_RUNNER', self.content)
        self.assertIn(":PCIDS_AL321_DEFAULT_RUNNER", self.content)
        self.assertIn('if /I not "%AL321_OPERATION_MODE%"=="flash" goto :PCIDS_AL321_SRAM_RUNNER', self.content)
        self.assertIn(":PCIDS_AL321_SRAM_RUNNER", self.content)
        self.assertNotIn("exit /b !PCIDS_STREAM_EXIT!\n)\n:PCIDS_AL321_DEFAULT_RUNNER", self.content)
        self.assertIn("{probe}", self.content)
        self.assertIn("{action}", self.content)

    def test_ftdi_uses_openfpgaloader_usb_serial_selector(self):
        self.assertIn("--usb-serial-num", self.content)
        self.assertIn('set "AL321_USB_SELECTOR=--usb-serial-num "%BURNER_SN%""', self.content)
        self.assertIn("!AL321_USB_SELECTOR!", self.content)

    def test_enforces_safe_probe_selection_and_pid_coverage(self):
        self.assertIn("USB\\VID_0403&PID_6014", self.content)
        self.assertIn("USB\\VID_03FD&PID_0007", self.content)
        self.assertIn("USB\\VID_03FD&PID_0008", self.content)
        self.assertIn("USB\\VID_03FD&PID_000F", self.content)
        self.assertIn("USB\\VID_03FD&PID_0013", self.content)
        self.assertIn("USB\\VID_03FD&PID_000D", self.content)
        self.assertIn("禁止猜测", self.content)

    def test_checks_for_legal_probe_firmware_when_pid_is_uninitialized(self):
        self.assertIn("xusb_xp2.hex", self.content)
        self.assertIn("xusb_emb.hex", self.content)
        self.assertIn("AMD/Xilinx 官方驱动或 Vivado Lab 安装包", self.content)
        self.assertIn("系统不会使用伪造固件", self.content)
        self.assertIn("--probe-firmware", self.content)

    def test_maps_sram_and_zynqmp_flash_to_separate_tools(self):
        self.assertIn('set "AL321_MODE_FLAG=-m"', self.content)
        self.assertIn('if /I "%AL321_OPERATION_MODE%"=="flash"', self.content)
        self.assertNotIn('if "%AL321_OPERATION%"=="Flash固化"', self.content)
        self.assertIn("ZynqMP SRAM下载需要 FPGA bitstream", self.content)
        self.assertIn("不能使用 BOOT.bin/.bin", self.content)
        self.assertIn("PROGRAM_FLASH_EXE", self.content)
        self.assertIn("XSDB_EXE", self.content)
        self.assertIn("HW_SERVER_EXE", self.content)
        self.assertIn('-flash_type "!AL321_PROGRAM_FLASH_TYPE!"', self.content)
        self.assertIn('-fsbl "%TARGET_CONFIG_FILE%"', self.content)
        self.assertIn("ZynqMP QSPI Flash固化完成", self.content)
        self.assertIn("--detect -v", self.content)
        self.assertIn("预检测显示未发现目标 FPGA", self.content)

    def test_ftdi_sram_prefers_amd_xsdb_and_keeps_openfpgaloader_as_fallback(self):
        self.assertIn('if /I "%BURNER_LOCATION:~0,12%"=="USB\\VID_0403"', self.content)
        self.assertIn("FTDI AL321 SRAM 使用 AMD 官方 xsdb/hw_server", self.content)
        self.assertIn('echo [EXEC] "%XSDB_EXE%" "!AL321_SRAM_XSDB_SCRIPT!"', self.content)
        self.assertIn(":PCIDS_AL321_OPENFPGALOADER_SRAM", self.content)
        self.assertIn("回退 openFPGALoader SRAM 路径", self.content)
        self.assertNotIn("__PCIDS_AL321_SRAM_XSDB_SETUP__", self.content)

    def test_xsdb_sram_script_selects_exact_bound_fpga_target_without_model_allowlist(self):
        source = _al321_xsdb_sram_script_source()
        self.assertIn("set expectedSerial $::env(BURNER_SN)", source)
        self.assertIn("$serial eq $expectedSerial", source)
        self.assertIn('$targetIsFpga eq "1" || $targetName eq "pl"', source)
        self.assertIn("set detectedFpgaContext", source)
        self.assertIn("$targetDeviceContext eq $detectedFpgaContext", source)
        self.assertIn("never by a model-name allowlist", source)
        self.assertIn("if {[llength $detectedFpgaTargets] != 1}", source)
        self.assertIn("if {[llength $matchedTargets] != 1}", source)
        self.assertIn("targets $selectedId", source)
        self.assertIn("fpga -file $firmwarePath", source)
        self.assertIn("Bitstream target part: $bitstreamPart", source)
        self.assertIn("Configured target chip: $configuredTarget", source)
        self.assertIn("jtag targets -target-properties", source)
        self.assertIn("__PCIDS_AL321_ERROR__:", source)
        self.assertIn("JTAG detected $detectedFpgaName (IDCODE=$detectedFpgaIdcode)", source)
        self.assertIn("Programming stopped before writing.", source)
        self.assertIn("Compatibility checks will not be bypassed.", source)
        self.assertIn("catch {fpga -file $firmwarePath}", source)
        self.assertNotIn("-skip-compatibility-check", source)
        self.assertNotIn("xczu9", source.lower())
        self.assertNotIn("xczu15", source.lower())
        self.assertLess(source.index("targets $selectedId"), source.index("fpga -file $firmwarePath"))

    def test_flash_readiness_does_not_require_an_xczu_model_name(self):
        self.assertIn('findstr /I /C:" idcode "', self.content)
        self.assertIn("带 IDCODE 的 JTAG 器件", self.content)
        self.assertNotIn('findstr /I /C:"name xczu"', self.content)

    def test_flash_mode_parameters_are_declared(self):
        default_config = next(item for item in SYSTEM_SCRIPT_CATALOG if item["name"] == "al321_fpga_mcu_flash")["default_config"]
        self.assertEqual(default_config["timeout_seconds"], 1200)
        self.assertEqual(
            default_config["qspi_flash_model_options"],
            [
                "qspi-x1-single",
                "qspi-x2-single",
                "qspi-x4-single",
                "qspi-x8-dual_parallel",
                "qspi-x1-dual_stacked",
                "qspi-x2-dual_stacked",
                "qspi-x4-dual_stacked",
            ],
        )
        self.assertEqual(default_config["qspi_flash_model"], "qspi-x8-dual_parallel")
        self.assertIn("qspi-x4-single", self.content)
        self.assertIn("qspi-x8-dual_parallel", self.content)
        self.assertIn("qspi-x4-dual_stacked", self.content)
        self.assertIn("{fsbl}", self.content)
        self.assertIn("{flash_type}", self.content)
        self.assertIn('"%PROGRAM_FLASH_EXE%" -help', self.content)
        self.assertIn('"%PROGRAM_FLASH_EXE%" -jtagtargets -url !PCIDS_AL321_FLASH_URL!', self.content)
        self.assertIn("AL321_PROGRAM_FLASH_STREAM_SCRIPT", self.content)
        self.assertIn("run-program-flash-stream.ps1", self.content)
        self.assertNotIn('type "!AL321_PROGRAM_FLASH_LOG!"', self.content)
        self.assertIn("AL321 Flash固化预检通过", self.content)
        self.assertIn("PROGRAM_FLASH_EXE=%PROGRAM_FLASH_EXE%", self.content)
        self.assertIn("已从 D:\\vitis 发现 program_flash", self.content)
        self.assertIn('"%XSDB_EXE%" "!AL321_XSDB_SCRIPT!"', self.content)
        self.assertIn("AL321_PROGRAM_FLASH_TYPE", self.content)
        self.assertIn('if "!QSPI_FLASH_MODEL!"=="" set "QSPI_FLASH_MODEL=qspi-x8-dual_parallel"', self.content)
        self.assertIn('set "AL321_PROGRAM_FLASH_TYPE=!QSPI_FLASH_MODEL!"', self.content)
        self.assertIn('if /I "!AL321_PROGRAM_FLASH_TYPE!"=="qspi-x4-dual-parallel" set "AL321_PROGRAM_FLASH_TYPE=qspi-x8-dual_parallel"', self.content)
        self.assertIn('if /I "!AL321_PROGRAM_FLASH_TYPE!"=="qspi-x4-dual-stacked" set "AL321_PROGRAM_FLASH_TYPE=qspi-x4-dual_stacked"', self.content)
        self.assertNotIn("__PCIDS_AL321_XSDB_SETUP__", self.content)
        self.assertNotIn("_al321_xsdb_scan_script_setup().rstrip()", self.content)

    def test_program_flash_wrapper_uses_writable_temp_working_directory(self):
        wrapper_path = (
            Path(__file__).resolve().parents[2]
            / "tools"
            / "burners"
            / "AL321"
            / "run-program-flash-stream.ps1"
        )
        wrapper = wrapper_path.read_text(encoding="utf-8")

        self.assertIn("$originalWorkingDirectory = (Get-Location).Path", wrapper)
        self.assertIn("Set-Location -LiteralPath $workDirectory", wrapper)
        self.assertIn("[INFO] program_flash working directory:", wrapper)
        self.assertIn("Set-Location -LiteralPath $originalWorkingDirectory", wrapper)
        self.assertLess(
            wrapper.index("Set-Location -LiteralPath $workDirectory"),
            wrapper.index("& $ProgramFlashExe @programArgs"),
        )

    def test_program_flash_stream_wrapper_keeps_one_log_handle_open(self):
        wrapper_path = (
            Path(__file__).resolve().parents[2]
            / "tools"
            / "burners"
            / "AL321"
            / "run-program-flash-stream.ps1"
        )
        wrapper = wrapper_path.read_text(encoding="utf-8")

        self.assertIn("System.IO.StreamWriter", wrapper)
        self.assertIn("$logWriter.AutoFlush = $true", wrapper)
        self.assertNotIn("Add-Content", wrapper)

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "requires Windows PowerShell")
    def test_program_flash_wrapper_passes_frequency_alongside_verify(self):
        wrapper = Path(__file__).resolve().parents[2] / "tools/burners/AL321/run-program-flash-stream.ps1"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_tool = root / "program_flash.ps1"
            fake_tool.write_text('Write-Output ($args -join " ")\nexit 0\n', encoding="ascii")
            firmware, fsbl = root / "BOOT.bin", root / "fsbl.elf"
            firmware.touch()
            fsbl.touch()
            for frequency, target_flag, target in (("0", "-TargetId", "1"), ("15000000", "-TargetName", "arm_dap")):
                with self.subTest(frequency=frequency):
                    completed = subprocess.run(
                        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper),
                         "-ProgramFlashExe", str(fake_tool), "-FirmwarePath", str(firmware), "-FsblPath", str(fsbl),
                         "-FlashType", "qspi-x8-dual_parallel", "-WriteVerify", "1", target_flag, target,
                         "-JtagFrequencyHz", frequency, "-LogPath", str(root / "flash.log")],
                        capture_output=True, text=True, check=True, timeout=15,
                    )
                    self.assertIn("-verify", completed.stdout)
                    if frequency == "0":
                        self.assertNotIn("-frequency", completed.stdout)
                    else:
                        self.assertIn("-frequency 15000000", completed.stdout)

    def test_reports_zynqmp_psu_side_flash_limitation(self):
        self.assertIn("SPI Flash access is only available from PSU side", self.content)
        self.assertIn("can't flash non-volatile memory for ZynqMP devices", self.content)
        self.assertIn("已检测到 ZynqMP JTAG 器件", self.content)
        self.assertIn("请改用 PSU/启动侧烧写方案", self.content)

    def test_preserves_detect_exit_code_before_printing_log(self):
        self.assertIn('set "AL321_DETECT_EXIT=!ERRORLEVEL!"', self.content)
        self.assertIn('if not "!AL321_DETECT_EXIT!"=="0"', self.content)

    def test_pid_0008_does_not_pass_vid_pid_probe_firmware(self):
        self.assertIn('if /I "!AL321_ONLY_PID!"=="0008"', self.content)
        self.assertIn('set "AL321_CABLE=xilinxPlatformCableUsb"', self.content)
        self.assertNotIn('--vid', self.content)
        self.assertNotIn('--pid', self.content)

    def test_dynamic_ftdi_pid_autodetects_one_compatible_ftdi_cable(self):
        self.assertIn('set "AL321_IS_FTDI=0"', self.content)
        self.assertIn('if /I "!AL321_ONLY_INSTANCE:~0,12!"=="USB\\VID_0403"', self.content)
        self.assertIn('if "!AL321_IS_FTDI!"=="1" (', self.content)
        self.assertIn("AL321_OPENFPGALOADER_CABLE", self.content)
        self.assertIn("digilent_hs2 digilent_hs3 digilent_ad", self.content)
        self.assertIn("ft232 digilent_hs2 digilent_hs3 digilent_ad", self.content)
        self.assertIn("安装 WinUSB", self.content)
        self.assertIn("AL321_MATCHED_COUNT", self.content)
        self.assertIn('--usb-serial-num "%BURNER_SN%"', self.content)
        self.assertIn("--detect -v", self.content)
        self.assertIn("found 0 devices", self.content)

    def test_pid_0013_uses_xilinxplatformcableusb_and_xusb_xp2(self):
        self.assertIn('if /I "!AL321_ONLY_PID!"=="0013"', self.content)
        self.assertIn('share\\openFPGALoader\\compat\\firmware\\xusb_xp2.hex', self.content)

    def test_pid_000d_uses_xilinxplatformcableusb_alt_and_xusb_emb(self):
        self.assertIn('if /I "!AL321_ONLY_PID!"=="000D"', self.content)
        self.assertIn('set "AL321_CABLE=xilinxPlatformCableUsb_alt"', self.content)
        self.assertIn('share\\openFPGALoader\\compat\\firmware\\xusb_emb.hex', self.content)

    def test_pid_0007_000f_explicitly_aborts(self):
        self.assertIn('当前 PID !AL321_ONLY_PID! 尚未验证，请配置 AL321_CMD_TEMPLATE', self.content)

    def test_burner_sn_executes_device_count_check(self):
        self.assertIn('if "!AL321_DEVICE_COUNT!"=="0"', self.content)
        self.assertIn('if not "!AL321_MATCHED_COUNT!"=="1"', self.content)
        self.assertIn('if not "%BURNER_SN%"==""', self.content)
        self.assertIn('echo "%%B" | findstr /I /C:"%BURNER_SN%" >nul', self.content)

    def test_flash_mode_requires_unique_amd_cable_and_expected_zynqmp_target(self):
        self.assertIn("BURNER_SN=%BURNER_SN% 的 cable 精确匹配数量", self.content)
        self.assertIn("当前 hw_server 下检测到 !AL321_ALL_CABLE_COUNT! 条 cable", self.content)
        self.assertIn("program_flash 官方只读枚举结果中，期望 ZynqMP arm_dap", self.content)
        self.assertIn("AL321_PROGRAM_TARGET_NAME", self.content)
        self.assertIn("AL321_PROGRAM_TARGET_ID", self.content)
        self.assertIn("arm_dap", self.content)

    def test_flash_mode_manages_hw_server_lifecycle_without_driver_switching(self):
        flash = self.content.split("\n:PCIDS_AL321_SRAM_RUNNER", 1)[0]
        self.assertIn('al321_flash_session.ps1', flash)
        self.assertIn('!PCIDS_AL321_FLASH_URL!', flash)
        self.assertNotIn("TCP:127.0.0.1:3121", flash)
        self.assertNotIn("Get-Process hw_server", flash)
        self.assertNotIn("AL321_DRIVER_SWITCHED", self.content)
        self.assertNotIn("AL321_DRIVER_STATE_FILE", self.content)
        self.assertNotIn("-Mode recover-pending", self.content)
        self.assertNotIn("-Mode amd", self.content)
        self.assertNotIn("-Mode winusb", self.content)

    def test_flash_mode_has_no_batch_driver_switch_log_helper(self):
        self.assertNotIn("PCIDS_PRINT_AL321_DRIVER_SWITCH_LOG", self.content)
        self.assertNotIn("AL321_DRIVER_SWITCH_STDOUT_LOG", self.content)

    def test_flash_driver_switch_is_owned_by_task_environment_hook(self):
        flash_guard_index = self.content.index('if /I "%AL321_OPERATION_MODE%"=="flash"')
        openfpgaloader_index = self.content.index('if "%OPENFPGALOADER_EXE%"==""')
        self.assertLess(flash_guard_index, openfpgaloader_index)
        self.assertNotIn('AL321_AUTO_DRIVER_SWITCH', self.content)

    def test_flash_mode_keeps_cable_checks_with_task_level_driver_switching(self):
        cable_check_index = self.content.index('if not "!AL321_CABLE_MATCH_COUNT!"=="1"')
        flash_guard_index = self.content.index('if /I "%AL321_OPERATION_MODE%"=="flash"')
        self.assertLess(flash_guard_index, cable_check_index)
        self.assertIn('echo [ERROR] AMD 官方工具只读枚举结果中，BURNER_SN=%BURNER_SN% 的 cable 精确匹配数量为 !AL321_CABLE_MATCH_COUNT!，已拒绝执行。', self.content)

    def test_flash_mode_rejects_multi_cable_multi_target_and_program_flash_failures(self):
        self.assertIn('echo [ERROR] 当前 hw_server 下检测到 !AL321_ALL_CABLE_COUNT! 条 cable。由于当前 program_flash 命令未验证支持按序列号精确传参，已拒绝执行。', self.content)
        self.assertIn('echo [ERROR] program_flash 官方只读枚举结果中，期望 ZynqMP arm_dap 目标精确匹配数量为 !AL321_PROGRAM_TARGET_COUNT!，已拒绝执行。', self.content)
        self.assertIn('-target_id "!AL321_PROGRAM_TARGET_ID!" -url !PCIDS_AL321_FLASH_URL!', self.content)
        self.assertIn('-target_name "!AL321_PROGRAM_TARGET_NAME!" -url !PCIDS_AL321_FLASH_URL!', self.content)
        self.assertIn('run-program-flash-stream.ps1', self.content)
        self.assertIn('-TargetId "!AL321_PROGRAM_TARGET_ID!"', self.content)
        self.assertIn('-TargetName "!AL321_PROGRAM_TARGET_NAME!"', self.content)
        self.assertIn('program_flash 拒绝了 target_id，正在回退为 target_name=!AL321_PROGRAM_TARGET_NAME! 重试一次。', self.content)
        self.assertIn('findstr /I /C:"Given target do not exist" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('findstr /I /C:"Wrong flash_type specified" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('findstr /I /C:"Retrieving Flash info" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('findstr /I /C:"Flash Operation Failed" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('findstr /I /C:"Initialization done, programming the memory" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('findstr /I /C:"Problem in Connecting to Target" /C:"Flash programming initialization failed" /C:"Error getting stream information for target node" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('失败位置: mini u-boot target stream', self.content)
        self.assertIn('findstr /I /C:"ERROR:" /C:"Flash Operation Failed" /C:"Failed to" /C:"Wrong flash_type specified" "!AL321_PROGRAM_FLASH_LOG!" >nul', self.content)
        self.assertIn('if "!AL321_PROGRAM_FLASH_EXIT!"=="0" set "AL321_PROGRAM_FLASH_EXIT=1"', self.content)
        self.assertIn('当前 program_flash 不支持 flash_type=!AL321_PROGRAM_FLASH_TYPE!', self.content)
        self.assertIn('qspi-x4-dual_stacked，不要使用 qspi-x8-dual_stacked', self.content)
        self.assertIn('失败位置: Retrieving Flash info', self.content)
        self.assertIn('ZynqMP arm_dap/PS 访问目标', self.content)
        self.assertIn('常见 ZynqMP QSPI 拓扑候选', self.content)
        self.assertIn('如果 qspi-x4-single 和 qspi-x8-dual_parallel 都已在同一块板上失败', self.content)
        self.assertIn('set "AL321_PROGRAM_FLASH_EXIT=!ERRORLEVEL!"', self.content)
        self.assertIn('echo [ERROR] ZynqMP QSPI Flash固化失败。请按上方具体错误类型处理', self.content)

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "requires Windows PowerShell")
    def test_two_flash_verification_runs_release_their_server_and_isolate_scratch_files(self):
        repo = Path(__file__).resolve().parents[2]
        tools = repo / "tools" / "burners" / "AL321"
        with tempfile.TemporaryDirectory(prefix="pcids al321 repeat ") as tmp:
            root = Path(tmp)
            task_script = root / "verify_flash.bat"
            shutil.copyfile(repo / "backend" / "utils" / "burner_scripts" / "al321_fpga_mcu_flash.bat", task_script)
            (root / "firmware.bin").touch()
            (root / "fsbl.elf").touch()
            stub = root / "vendor.py"
            stub.write_text(
                '''import os
import socket
import sys
from pathlib import Path

mode, *args = sys.argv[1:]
if mode == "server":
    port = int(args[0].rsplit(":", 1)[1])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        listener.listen()
        listener.settimeout(12)
        while True:
            try:
                connection, _ = listener.accept()
                connection.close()
            except TimeoutError:
                break
elif mode == "flash" and "-help" in args:
    print("-cable -fsbl -flash_type -offset")
else:
    url = os.environ["PCIDS_AL321_FLASH_URL"]
    with socket.create_connection(("127.0.0.1", int(url.rsplit(":", 1)[1])), timeout=2):
        pass
    if mode == "xsdb":
        print("__PCIDS_TARGET__serial=PCIDSAL321|cable_name=Probe|target_name=PS|device_name=arm_dap")
    elif "-jtagtargets" in args:
        assert args[args.index("-url") + 1] == url
        print("1 Probe PCIDSAL321")
        print("2 PS  (name arm_dap  idcode 5ba00477)")
    else:
        assert args[args.index("-url") + 1] == url
        assert "-verify" in args
        Path("xicom-fixed.tmp").touch(exist_ok=False)
        if os.environ.get("PCIDS_TEST_AL321_FAILURE"):
            print("Flash Operation Failed")
            sys.exit(9)
        print("Verify Operation successful.")
        print("Flash Operation Successful")
''',
                encoding="utf-8",
            )
            for tool in ("server", "xsdb", "flash"):
                (root / f"{tool}.bat").write_text(
                    f'@echo off\n"{sys.executable}" "{stub}" {tool} %*\nexit /b %ERRORLEVEL%\n',
                    encoding="utf-8",
                )
            env = {
                **os.environ,
                "TEMP": str(root),
                "TASK_ID": "42",
                "EXECUTION_OPERATION_MODE": "flash",
                "FIRMWARE_PATH": str(root / "firmware.bin"),
                "TARGET_CONFIG_FILE": str(root / "fsbl.elf"),
                "BURNER_SN": "PCIDSAL321",
                "PROGRAM_FLASH_EXE": str(root / "flash.bat"),
                "XSDB_EXE": str(root / "xsdb.bat"),
                "HW_SERVER_EXE": str(root / "server.bat"),
                "PCIDS_BURNER_SCRIPTS_DIR": str(repo / "backend" / "utils"),
                "AL321_DRIVER_SWITCH_SCRIPT": str(tools / "drivers" / "switch-al321-driver.ps1"),
                "WRITE_VERIFY": "1",
                "AL321_CMD_TEMPLATE": "",
            }
            env.pop("PCIDS_AL321_FLASH_URL", None)
            directories = []
            for _ in range(2):
                result = subprocess.run(
                    ["cmd.exe", "/d", "/s", "/c", "call", str(task_script)], env=env, cwd=root,
                    capture_output=True, encoding="gbk", errors="replace", timeout=35,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("[WRITE_VERIFY] PASS", result.stdout)
                self.assertIn("AL321 Flash hw_server stopped.", result.stdout)
                port = int(re.search(r"own hw_server at TCP:127\.0\.0\.1:(\d+)", result.stdout).group(1))
                with self.assertRaises(OSError):
                    socket.create_connection(("127.0.0.1", port), timeout=0.5)
                log = (root / "pcids_al321_program_flash_42.log").read_text(encoding="utf-8")
                directories.append(re.search(r"working directory: (.*)", log).group(1))
                self.assertIn("Verify Operation successful.", log)
            self.assertNotEqual(*directories)
            env["PCIDS_TEST_AL321_FAILURE"] = "1"
            result = subprocess.run(
                ["cmd.exe", "/d", "/s", "/c", "call", str(task_script)], env=env, cwd=root,
                capture_output=True, encoding="gbk", errors="replace", timeout=35,
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("[WRITE_VERIFY] PASS", result.stdout)
            self.assertIn("AL321 Flash hw_server stopped.", result.stdout)


if __name__ == "__main__":
    unittest.main()
