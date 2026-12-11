from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import json
from pathlib import Path

from backend.utils.burner_automation import (
    PWLINK_SCRIPT_NAME, _pyocd_preflight_helper_source, _readback_setup,
    build_system_script_content, bundled_burner_root, bundled_burner_script_path, bundled_pwlink_script_path,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_PYOCD_ROOT = PROJECT_ROOT / "tools" / "burners" / "SWD_Downloader" / "pyocd-runtime"
STM32F1_PACK = PROJECT_ROOT / "backend" / "config" / "pyocd-packs" / "Keil.STM32F1xx_DFP.2.4.1.pack"
STM32F4_PACK = STM32F1_PACK.with_name("Keil.STM32F4xx_DFP.3.1.1.pack")


@unittest.skipUnless(os.name == "nt", "Windows batch runtime tests require cmd.exe")
@unittest.skipUnless(BUNDLED_PYOCD_ROOT.exists(), "Bundled pyOCD runtime is required for compatibility tests")
class StrictPyocdRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pyocd_exe = next(BUNDLED_PYOCD_ROOT.rglob("pyocd.exe"))
        cls.python_exe = next(BUNDLED_PYOCD_ROOT.rglob("python.exe"))
        target_result = subprocess.run(
            [str(cls.python_exe), "-c", "import json; from pyocd.target import TARGET; print(json.dumps(sorted(TARGET.keys())))"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if target_result.returncode != 0:
            raise RuntimeError(target_result.stdout + target_result.stderr)
        cls.bundled_targets = set(json.loads(target_result.stdout))

    def _run_process(self, args: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)
        return subprocess.run(
            args,
            cwd=str(cwd or PROJECT_ROOT),
            env=merged_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def _write_preflight_helper(self, temp_dir: Path) -> Path:
        helper_path = temp_dir / "pyocd_preflight_helper.py"
        helper_path.write_text(_pyocd_preflight_helper_source(), encoding="utf-8")
        return helper_path

    def _run_batch(self, script_path: Path, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
        return self._run_process(
            ["cmd.exe", "/d", "/s", "/c", "call", str(script_path)],
            cwd=cwd,
            env={"PCIDS_BURNER_SCRIPTS_DIR": str(bundled_burner_root()), **env},
        )

    def test_bundled_pyocd_reports_expected_version(self):
        result = self._run_process([str(self.pyocd_exe), "--version"])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "0.44.1")

    def test_bundled_pwlink_checks_before_flash_and_resets_only_after_readback(self):
        with tempfile.TemporaryDirectory(prefix="pcids pwlink test ") as folder:
            root = Path(folder)
            installed = root / "burner-scripts"
            installed.mkdir()
            batch = installed / bundled_pwlink_script_path().name
            shutil.copyfile(bundled_pwlink_script_path(), batch)
            (installed / "pyocd_preflight.py").write_text(
                'print(\'{"resolved_target":"fixture","target_supported":true,"exact_match_count":1,'
                '"pyocd_version":"fixture","target":{}}\')\n', encoding="ascii",
            )
            (installed / "flash_readback.py").write_text(
                'import os, sys\n'
                'with open(os.environ["STEP_LOG"], "a") as log:\n'
                '    log.write("check\\n" if "--check" in sys.argv else "verify\\n")\n'
                'sys.exit(3 if "--check" not in sys.argv and os.environ["FAIL_VERIFY"] == "1" else 0)\n',
                encoding="ascii",
            )
            fake_pyocd = root / "pyocd"
            fake_pyocd.mkdir()
            (fake_pyocd / "__init__.py").touch()
            (fake_pyocd / "__main__.py").write_text(
                'import os, sys\n'
                'with open(os.environ["STEP_LOG"], "a") as log:\n'
                '    log.write(sys.argv[1] + "\\n")\n'
                'if sys.argv[1] == "flash" and "--no-reset" not in sys.argv:\n'
                '    sys.exit(9)\n', encoding="ascii",
            )
            firmware = root / "firmware.hex"
            firmware.write_text(":00000001FF\n", encoding="ascii")
            for verify_failed in (False, True):
                with self.subTest(verify_failed=verify_failed):
                    steps = root / f"steps-{int(verify_failed)}.log"
                    result = self._run_batch(batch, {
                        "PYOCD_EXE": str(self.pyocd_exe), "PYOCD_PYTHON": sys.executable,
                        "PYTHONPATH": str(root), "STEP_LOG": str(steps), "TEMP": str(root),
                        "FAIL_VERIFY": str(int(verify_failed)), "TASK_ID": "pwlink-fixture",
                        "FIRMWARE_PATH": str(firmware), "TARGET_CHIP": "fixture", "BURNER_SN": "fixture",
                        "INTERFACE_TYPE": "SWD", "WRITE_VERIFY": "1", "COMPLETION_ACTION": "reset-run",
                    }, root)
                    self.assertEqual(result.returncode, 3 if verify_failed else 0, result.stdout + result.stderr)
                    expected = ["check", "flash", "verify"] + ([] if verify_failed else ["commander"])
                    self.assertEqual(steps.read_text().splitlines(), expected)
                    self.assertFalse(list(root.glob("pcids_*.py")))
                    self.assertTrue((installed / "flash_readback.py").is_file())

    def test_bundled_readback_helper_fits_cmd_and_executes_its_precheck(self):
        script = build_system_script_content("pwlink_v2_arm_mcu_flash", "PWLINK2")
        self.assertLess(max(map(len, script.splitlines())), 8191)
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            firmware = temp / "image.bin"
            firmware.write_bytes(b"firmware")
            batch = temp / "verify.bat"
            batch.write_text(
                '@echo off\nsetlocal EnableDelayedExpansion\n' + _readback_setup("pyocd", stm32f1_retry=True)
                + '\n"%PYOCD_PYTHON%" "%PCIDS_VERIFY_HELPER%" --check\nexit /b %ERRORLEVEL%\n',
                encoding="ascii",
            )
            result = self._run_batch(batch, {
                "PYOCD_PYTHON": str(self.python_exe), "TASK_ID": "verify-fixture",
                "FIRMWARE_PATH": str(firmware), "START_ADDRESS": "0x08000000", "TEMP": str(temp),
            }, temp)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(list(temp.glob("*.py")))

    def test_preflight_helper_strips_only_probe_nul_padding_before_exact_match(self):
        helper_source = _pyocd_preflight_helper_source()

        self.assertIn('rstrip("\\x00").strip()', helper_source)
        self.assertIn("if trim_probe_nul else normalized", helper_source)
        self.assertIn('parser.add_argument("--trim-probe-nul", action="store_true")', helper_source)
        self.assertIn('"unique_id": normalize_unique_id(getattr(probe, "unique_id", ""))', helper_source)
        self.assertIn('probe["unique_id"] == expected_unique_id', helper_source)

    def test_probe_nul_compatibility_is_limited_to_pyocd_debugger_scripts(self):
        for script_name, burner_name in (
            ("jlink_v4_arm_mcu_flash", "J-LINK"),
            ("gdlink_arm_mcu_flash", "GDLINK"),
        ):
            with self.subTest(script_name=script_name):
                self.assertIn("--trim-probe-nul", build_system_script_content(script_name, burner_name))

        for script_name, burner_name in (
            ("stlink_stm32_mcu_flash", "ST-LINK"),
            ("pwlink_v2_arm_mcu_flash", "PWLINK2"),
            ("swd_downloader_arm_mcu_flash", "SWD Downloader"),
        ):
            with self.subTest(script_name=script_name):
                self.assertNotIn("--trim-probe-nul", build_system_script_content(script_name, burner_name))

    def test_bundled_pyocd_list_help_shows_supported_flags_and_rejects_json_probe_flag(self):
        help_result = self._run_process([str(self.pyocd_exe), "list", "--help"])

        self.assertEqual(help_result.returncode, 0, help_result.stdout + help_result.stderr)
        self.assertIn("--probes", help_result.stdout)
        self.assertIn("--targets", help_result.stdout)
        self.assertNotIn("--json", help_result.stdout)

        unsupported_result = self._run_process([str(self.pyocd_exe), "list", "--probes", "--json"])
        output = unsupported_result.stdout + unsupported_result.stderr

        self.assertNotEqual(unsupported_result.returncode, 0, output)
        self.assertIn("--json", output)

    def test_strict_batches_stop_at_missing_probe_without_cli_parameter_error(self):
        supported_target_chip = "STM32H743ZIT6"
        scripts = [
            "jlink_v4_arm_mcu_flash", "gdlink_arm_mcu_flash", PWLINK_SCRIPT_NAME,
            "swd_downloader_arm_mcu_flash",
        ]

        for script_name in scripts:
            with self.subTest(script_name=script_name), tempfile.TemporaryDirectory() as temp_name:
                temp_dir = Path(temp_name)
                script_path = bundled_burner_script_path(script_name)
                firmware_path = temp_dir / "firmware.hex"
                firmware_path.write_text(":00000001FF\n", encoding="utf-8")

                result = self._run_batch(
                    script_path,
                    {
                        "PYOCD_EXE": str(self.pyocd_exe),
                        "PYOCD_PYTHON": str(self.python_exe),
                        "ProgramFiles": str(temp_dir),
                        "JLINK_EXE": str(temp_dir / "missing_jlink.exe"),
                        "TASK_ID": f"runtime-{script_name}",
                        "FIRMWARE_PATH": str(firmware_path),
                        "TARGET_CHIP": supported_target_chip,
                        "BURNER_SN": "NO_SUCH_PROBE_001",
                        "INTERFACE_TYPE": "SWD",
                        "ERASE_MODE": "扇区擦除",
                        "WRITE_SPEED_KHZ": "1000",
                        "COMPLETION_ACTION": "不处理",
                        "TEMP": str(temp_dir),
                    },
                    temp_dir,
                )

                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, output)
                self.assertIn("pyOCD runtime version: 0.44.1", output)
                self.assertIn("BURNER_SN=NO_SUCH_PROBE_001", output)
                self.assertFalse(list(temp_dir.glob("*.py")))
                self.assertFalse(list(temp_dir.glob("*.bat")))
                self.assertIn("preflight --target-chip", output)
                self.assertNotIn("unrecognized arguments: --json", output)

    @unittest.skipUnless(STM32F1_PACK.is_file(), "Offline STM32F1 device pack is prepared by the backend build")
    def test_pwlink_resolves_stm32_connectivity_line_with_the_offline_pack(self):
        self._assert_pwlink_offline_target("STM32F107VCT6", "stm32f107vc", "PCIDS_PYOCD_STM32F1_PACK", STM32F1_PACK)
        self._assert_pwlink_offline_target("STM32F105RBT6", "stm32f105rb", "PCIDS_PYOCD_STM32F1_PACK", STM32F1_PACK)

    @unittest.skipUnless(STM32F1_PACK.is_file(), "Offline STM32F1 device pack is prepared by the backend build")
    def test_pwlink_resolves_stm32f103c8t6_with_the_offline_pack(self):
        self._assert_pwlink_offline_target("STM32F103C8T6", "stm32f103c8", "PCIDS_PYOCD_STM32F1_PACK", STM32F1_PACK)

    @unittest.skipUnless(STM32F4_PACK.is_file(), "Offline STM32F4 device pack is prepared by the backend build")
    def test_pwlink_resolves_stm32f407vgt6_with_the_offline_pack(self):
        self._assert_pwlink_offline_target("STM32F407VGT6", "stm32f407vgtx", "PCIDS_PYOCD_STM32F4_PACK", STM32F4_PACK)

    def _assert_pwlink_offline_target(self, chip, resolved_target, pack_env, pack_path):
        with tempfile.TemporaryDirectory() as temp_name:
            temp_dir = Path(temp_name)
            helper_path = self._write_preflight_helper(temp_dir)
            env = {pack_env: str(pack_path)}
            argv = [str(self.python_exe), str(helper_path), "preflight", "--target-chip", chip,
                    "--probe-unique-id", "NO_SUCH_PROBE_001"]
            result = self._run_process(argv, cwd=temp_dir, env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["resolved_target"], resolved_target)
            self.assertEqual(payload["target"]["pack_env"], pack_env)

            missing_pack = self._run_process(argv, cwd=temp_dir, env={pack_env: ""})
            self.assertEqual(missing_pack.returncode, 0, missing_pack.stdout + missing_pack.stderr)
            self.assertFalse(json.loads(missing_pack.stdout)["target_supported"])

            script_path = bundled_pwlink_script_path()
            firmware_path = temp_dir / "firmware.hex"
            firmware_path.write_text(":00000001FF\n", encoding="utf-8")
            batch = self._run_batch(script_path, {
                **env,
                "PYOCD_EXE": str(self.pyocd_exe),
                "PYOCD_PYTHON": str(self.python_exe),
                "TASK_ID": f"runtime-pwlink-{resolved_target}",
                "FIRMWARE_PATH": str(firmware_path),
                "TARGET_CHIP": chip,
                "BURNER_SN": "NO_SUCH_PROBE_001",
                "INTERFACE_TYPE": "SWD",
            }, temp_dir)
            output = batch.stdout + batch.stderr
            self.assertEqual(batch.returncode, 2, output)
            self.assertIn("Probe not found", output)
            self.assertNotIn("Unsupported pyOCD target", output)

    def test_stlink_utility_zero_exit_without_connection_is_still_a_failure(self):
        with tempfile.TemporaryDirectory() as temp_name:
            temp_dir = Path(temp_name)
            script_path = bundled_burner_script_path("stlink_stm32_mcu_flash")
            firmware_path = temp_dir / "firmware.hex"
            firmware_path.write_text(":00000001FF\n", encoding="utf-8")
            fake_cli = temp_dir / "fake_stlink_utility.cmd"
            fake_cli.write_text(
                "@echo off\r\necho No ST-LINK [ID=NO_SUCH_PROBE_001] Found!\r\nexit /b 0\r\n",
                encoding="ascii",
            )

            result = self._run_batch(
                script_path,
                {
                    "STLINK_UTILITY_CLI": str(fake_cli),
                    "TASK_ID": "runtime-stlink-utility-missing-probe",
                    "FIRMWARE_PATH": str(firmware_path),
                    "TARGET_CHIP": "STM32F107VCT6",
                    "BURNER_SN": "NO_SUCH_PROBE_001",
                    "INTERFACE_TYPE": "SWD",
                    "ERASE_MODE": "sector",
                    "WRITE_SPEED_KHZ": "1000",
                    "COMPLETION_ACTION": "none",
                },
                temp_dir,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("No ST-LINK", output)
            self.assertIn("retrying the same ST-LINK under reset", output)
            self.assertIn("NO_SUCH_PROBE_001", output)
            self.assertNotIn("pyOCD", output)
            self.assertNotIn("STM32CubeProgrammer", output)

    def test_preflight_helper_maps_supported_stm32_series_to_bundled_targets(self):
        with tempfile.TemporaryDirectory() as temp_name:
            temp_dir = Path(temp_name)
            helper_path = self._write_preflight_helper(temp_dir)

            expected_targets = {
                "STM32F103RCT6": "stm32f103rc",
                "STM32F412VET6": "stm32f412xe",
                "STM32F412ZGT6": "stm32f412xg",
                "STM32F429VGT6": "stm32f429xg",
                "STM32F429ZIT6": "stm32f429xi",
                "STM32F439ZGT6": "stm32f439xg",
                "STM32F439BIT6": "stm32f439xi",
                "STM32F767ZIT6": "stm32f767zi",
                "STM32L031K6T6": "stm32l031x6",
                "STM32L432KCU6": "stm32l432kc",
                "STM32L475VCT6": "stm32l475xc",
                "STM32L475VET6": "stm32l475xe",
                "STM32L475VGT6": "stm32l475xg",
                "STM32H723ZGT6": "stm32h723xx",
                "STM32H743ZIT6": "stm32h743xx",
                "STM32H750XBT6": "stm32h750xx",
                "STM32H7B0VBT6": "stm32h7b0xx",
            }

            for target_chip, expected_target in expected_targets.items():
                with self.subTest(target_chip=target_chip):
                    result = self._run_process(
                        [
                            str(self.python_exe),
                            str(helper_path),
                            "preflight",
                            "--target-chip",
                            target_chip,
                            "--probe-unique-id",
                            "NO_SUCH_PROBE_001",
                        ],
                        cwd=temp_dir,
                    )

                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    payload = json.loads(result.stdout)
                    self.assertTrue(payload["target_supported"], payload)
                    self.assertEqual(payload["resolved_target"], expected_target, payload)
                    self.assertIn(payload["target"]["matched_by"], {"exact", "alias", "regex"}, payload)

    def test_preflight_helper_maps_supported_non_stm_targets(self):
        with tempfile.TemporaryDirectory() as temp_name:
            temp_dir = Path(temp_name)
            helper_path = self._write_preflight_helper(temp_dir)

            expected_targets = {
                "LPC55S69": "lpc55s69",
                "LPC5526": "lpc5526",
                "LPC55S16": "lpc55s16",
                "NRF52832": "nrf52832",
                "NRF52840": "nrf52840",
                "RP2040": "rp2040",
            }
            if "mimxrt1060" in self.bundled_targets:
                expected_targets["MIMXRT1062DVJ6A"] = "mimxrt1060"
            if "hc32f448" in self.bundled_targets:
                expected_targets["HC32F448RCTA"] = "hc32f448"

            for target_chip, expected_target in expected_targets.items():
                with self.subTest(target_chip=target_chip):
                    result = self._run_process(
                        [
                            str(self.python_exe),
                            str(helper_path),
                            "preflight",
                            "--target-chip",
                            target_chip,
                            "--probe-unique-id",
                            "NO_SUCH_PROBE_001",
                        ],
                        cwd=temp_dir,
                    )

                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    payload = json.loads(result.stdout)
                    self.assertTrue(payload["target_supported"], payload)
                    self.assertEqual(payload["resolved_target"], expected_target, payload)
                    self.assertIn(payload["target"]["matched_by"], {"exact", "alias", "regex"}, payload)


if __name__ == "__main__":
    unittest.main()
