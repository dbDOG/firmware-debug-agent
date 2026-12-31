"""Offline end-to-end integration tests: 12 scenarios, S03/S14 gaps, and public release checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from test_configs_and_scripts import _build_synthetic_elf32
from test_gdb_intent_and_safety import SimulatedGdbSession
from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE
from test_workflow_routing_and_closed_loop import SimulatedWorkflowSession, route_entry_skill

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_station  # noqa: E402
import validate_configs  # noqa: E402


@dataclass
class IntegratedHarness:
    """Tracks shared probe, build, symbol, SVD, and authorization state across dual Skills."""

    workflow: SimulatedWorkflowSession
    gdb: SimulatedGdbSession | None = None
    svd_loaded: bool = True
    flash_authorized: bool = True
    reset_authorized: bool = True
    flash_build_run_id: int | None = None
    flash_target_name: str | None = None
    flash_in_progress: bool = False
    reset_count: int = 0

    def start_gdb(self, elf_file: str, symbol_build_run_id: int | None = None, symbol_target: str | None = None) -> None:
        if self.flash_in_progress or self.workflow.probe_owner == "serial-agent-flash":
            raise PermissionError("Probe contended by active flasher; cannot start GDB server")
        assert self.gdb is not None
        self.gdb.connect(elf_file)
        self.workflow.gdb_server_running = True
        self.workflow.gdb_connected = True
        self.workflow.probe_owner = "jlink-mcp"
        self.workflow.mcu_state = "halted"
        if symbol_build_run_id is not None:
            self.workflow.build_run_id = symbol_build_run_id
        if symbol_target is not None:
            self.flash_target_name = symbol_target

    def finish_gdb(self) -> dict[str, Any]:
        assert self.gdb is not None
        rec = self.gdb.teardown()
        self.workflow.gdb_connected = False
        self.workflow.gdb_server_running = False
        self.workflow.probe_owner = "none"
        return rec

    def verify_symbol_board_parity(self, loaded_run_id: int, loaded_target: str) -> None:
        if not self.flash_build_run_id or not self.flash_target_name:
            raise AssertionError("No flashed build provenance recorded in session")
        if loaded_run_id != self.flash_build_run_id or loaded_target != self.flash_target_name:
            self.workflow.gaps.append("SYMBOL_MISMATCH")
            raise RuntimeError(
                f"SYMBOL_MISMATCH: loaded run={loaded_run_id}/{loaded_target} "
                f"!= target build run={self.flash_build_run_id}/{self.flash_target_name}"
            )

    def read_peripheral_or_fallback(self, peripheral: str) -> dict[str, Any]:
        assert self.gdb is not None
        if not self.svd_loaded:
            self.gdb.execute_tool("read_memory", {"address": "0x40000000", "length": 4})
            self.workflow.gaps.append("SVD_MISSING:degraded-to-raw-read_memory")
            return {"mode": "raw-hex-fallback", "peripheral": peripheral, "decodedBitfields": None}
        self.gdb.execute_tool("read_peripheral", {"peripheral": peripheral})
        return {"mode": "svd-decoded", "peripheral": peripheral}

    def run_authorized_flash(self, hex_sha256: str) -> str:
        if not self.flash_authorized:
            raise PermissionError("User requested analysis-only mode; flash is forbidden")
        res = self.workflow.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil", {"hexSha256": hex_sha256})
        if res == "OK":
            self.flash_build_run_id = self.workflow.build_run_id
            self.flash_target_name = self.workflow.project_cfg["build"]["targetName"]
        return res

    def run_authorized_build_and_flash(self) -> str:
        if not self.flash_authorized:
            raise PermissionError("User requested analysis-only mode; build_and_flash is forbidden")
        return self.workflow.call_mcp("serial-agent", "build_and_flash_keil", "flash_keil")

    def run_authorized_reset(self, halt: bool = True) -> str:
        if not self.reset_authorized:
            raise PermissionError("Implicit/unapproved reset forbidden")
        assert self.gdb is not None
        res = self.gdb.execute_tool("reset", {"halt": halt})
        self.reset_count += 1
        return res


def _run_py_script(script_name: str, args: list[str], env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class TestDualSkillIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.project_cfg = json.loads(
            (REPO_ROOT / "config" / "project.example.json").read_text(encoding="utf-8")
        )

    def test_scenario_01_normal_uart_comms_anomaly(self) -> None:
        entry = route_entry_skill("串口通信接收异常偶发丢帧，请按日志排查原因并给出修复验证方案")
        self.assertEqual(entry, "firmware-debug-workflow")
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        choice = wf.choose_evidence_order(symptom="UART packet drop under normal load", uart_log_is_fresh=False)
        self.assertEqual(choice["channel"], "uart")
        self.assertFalse(choice["jlinkInvoked"])
        self.assertIn("save_stale_evidence_then_clear_serial_log", wf.events)
        self.assertEqual(wf.call_mcp("serial-agent", "read_serial_log", "uart"), "OK")
        self.assertEqual(wf.call_mcp("serial-agent", "send_and_wait", "uart"), "OK")

    def test_scenario_02_direct_source_breakpoint(self) -> None:
        entry = route_entry_skill("请直接在 sensor_poll 函数设置断点，看变量和调用栈")
        self.assertEqual(entry, "firmware-debug-gdb")
        gdb = SimulatedGdbSession(intent="launch", exit_policy="leave-halted")
        gdb.connect("build/app/app.axf")
        masked = gdb.execute_tool("set_breakpoint", {"address": "0x08004211"})
        self.assertEqual(masked, "0x08004210")
        self.assertEqual(gdb.execute_tool("gdb_command", {"command": "continue", "async_running": True}), "running")
        with self.assertRaises(RuntimeError):
            gdb.execute_tool("gdb_backtrace")
        self.assertEqual(gdb.execute_tool("gdb_wait", {"timeout": 5000}), "stopped")
        self.assertEqual(gdb.execute_tool("gdb_backtrace", {"full": True}), "OK")
        record = gdb.teardown()
        self.assertTrue(record["final"]["probeReleased"])
        self.assertTrue(record["final"]["breakpointsCleared"])

    def test_scenario_03_hardfault_preserve_context(self) -> None:
        entry = route_entry_skill("设备运行中发生 HardFault 死机，请定位问题")
        self.assertEqual(entry, "firmware-debug-workflow")
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, uart_connected=True)
        plan = wf.choose_evidence_order(symptom="HardFault intermittent reboot")
        self.assertEqual(plan["channel"], "swd-gdb-preserve-attach")
        self.assertFalse(plan["useUartBeforeAttach"])

        gdb = SimulatedGdbSession(intent="preserve-attach", halt_confirmed=True)
        h = IntegratedHarness(workflow=wf, gdb=gdb, reset_authorized=False)
        with self.assertRaises(PermissionError):
            gdb.execute_tool("diagnose_crash")
        h.start_gdb("build/app/app.axf")
        self.assertEqual(gdb.execute_tool("diagnose_crash"), "OK")
        self.assertEqual(gdb.execute_tool("gdb_backtrace", {"full": True}), "OK")
        with self.assertRaises(PermissionError):
            gdb.execute_tool("start_debug_session")
        with self.assertRaises(PermissionError):
            gdb.execute_tool("reset")
        h.finish_gdb()

    def test_scenario_04_running_target_forbids_implicit_reset(self) -> None:
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        gdb = SimulatedGdbSession(intent="preserve-attach")
        h = IntegratedHarness(workflow=wf, gdb=gdb, reset_authorized=False)
        for blocked in ("snapshot", "device_info", "halt", "read_registers"):
            with self.assertRaises(PermissionError):
                gdb.execute_tool(blocked)
        h.start_gdb("build/app/app.axf")
        with self.assertRaises(PermissionError):
            h.run_authorized_reset(halt=True)
        with self.assertRaises(PermissionError):
            wf.call_mcp("serial-agent", "build_and_flash_keil", "flash_keil")
        self.assertEqual(h.reset_count, 0)

    def test_scenario_05_missing_gnu_gdb_cli_and_workflow_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            elf = _build_synthetic_elf32(tmp_path / "fw.axf", include_dwarf=True)
            res = _run_py_script("check_symbols.py", ["--elf", str(elf), "--gdb", str(tmp_path / "absent-gdb.exe"), "--json"])
            self.assertEqual(res.returncode, 2)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["status"], "MISSING_GDB")

        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, has_gnu_gdb=False)
        with self.assertRaises(RuntimeError) as ctx:
            wf.choose_evidence_order(symptom="HardFault crash")
        self.assertIn("MISSING_GDB", str(ctx.exception))

    def test_scenario_06_serial_agent_build_and_flash_timeouts_enter_unknown(self) -> None:
        wf_build = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        self.assertEqual(wf_build.call_mcp("serial-agent", "build_keil_project", "build_keil", timed_out=True), "UNKNOWN")
        self.assertTrue(wf_build.keil_task_busy)

        wf_flash = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        wf_flash.call_mcp("serial-agent", "build_keil_project", "build_keil")
        self.assertEqual(wf_flash.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil", timed_out=True), "UNKNOWN")
        with self.assertRaises(PermissionError):
            wf_flash.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil")
        wf_flash.project_cfg["flash"]["owner"] = "jlink-mcp"
        with self.assertRaises(PermissionError):
            wf_flash.call_mcp("jlink", "flash", "flash_keil")
        self.assertEqual(wf_flash.call_mcp("serial-agent", "read_serial_log", "uart"), "OK")

    def test_scenario_07_bidirectional_probe_contention_and_external_port(self) -> None:
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        gdb = SimulatedGdbSession(intent="launch")
        h = IntegratedHarness(workflow=wf, gdb=gdb)
        wf.call_mcp("serial-agent", "build_keil_project", "build_keil")

        h.start_gdb("build/app/app.axf")
        with self.assertRaises(PermissionError):
            h.run_authorized_flash("a" * 64)
        h.finish_gdb()

        h.flash_in_progress = True
        with self.assertRaises(PermissionError):
            h.start_gdb("build/app/app.axf")
        h.flash_in_progress = False
        self.assertEqual(h.run_authorized_flash("b" * 64), "OK")

        blocked_gdb = SimulatedGdbSession(intent="launch", port_externally_occupied=True)
        with self.assertRaises(ConnectionError):
            blocked_gdb.connect("build/app/app.axf")
        blocked_gdb.teardown()
        self.assertNotIn("gdb_server_stop", blocked_gdb.events)

    def test_scenario_08_keil_multi_target_ambiguity_blocks_build(self) -> None:
        for ambiguous_target in (None, "Bootloader"):
            wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target=ambiguous_target)
            with self.assertRaises(RuntimeError) as ctx:
                wf.call_mcp("serial-agent", "build_keil_project", "build_keil")
            self.assertIn("Target mismatch", str(ctx.exception))

    def test_scenario_09_firmware_and_symbol_mismatch_detected(self) -> None:
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        h = IntegratedHarness(workflow=wf, gdb=SimulatedGdbSession(intent="preserve-attach"))
        wf.call_mcp("serial-agent", "build_keil_project", "build_keil")
        stale_run = wf.build_run_id
        wf.call_mcp("serial-agent", "build_keil_project", "build_keil")
        self.assertEqual(h.run_authorized_flash("c" * 64), "OK")
        with self.assertRaises(RuntimeError) as ctx:
            h.verify_symbol_board_parity(loaded_run_id=stale_run, loaded_target="App_Debug")
        self.assertIn("SYMBOL_MISMATCH", str(ctx.exception))
        self.assertEqual(wf.finalize_report()["verdict"], "代码层修复已完成，但尚未完成板端验证。")

    def test_scenario_10_flash_allowed_and_protected_range_conflict(self) -> None:
        bad_proj = json.loads(json.dumps(self.project_cfg))
        bad_proj["flash"]["allowedRanges"] = [{"name": "overlap", "start": "0x08001000", "size": "0x8000"}]
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad_project.json"
            bad_path.write_text(json.dumps(bad_proj), encoding="utf-8")
            res = _run_py_script("validate_configs.py", ["--project", str(bad_path), "--json"])
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            self.assertFalse(report["valid"])

        wf = SimulatedWorkflowSession(project_cfg=bad_proj)
        with self.assertRaises(PermissionError):
            wf.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil")

    def test_scenario_11_missing_mcp_tool_version_drift_and_svd_degradation(self) -> None:
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug", serial_mcp_version="1.1.0")
        gdb = SimulatedGdbSession(intent="launch")
        h = IntegratedHarness(workflow=wf, gdb=gdb, svd_loaded=False)

        with self.assertRaises(RuntimeError):
            wf.call_mcp("serial-agent", "run_custom_command", "build_keil")

        h.start_gdb("build/app/app.axf")
        readout = h.read_peripheral_or_fallback("UART1")
        self.assertEqual(readout["mode"], "raw-hex-fallback")
        self.assertIsNone(readout["decodedBitfields"])
        self.assertIn("SVD_MISSING:degraded-to-raw-read_memory", wf.gaps)
        h.finish_gdb()

    def test_scenario_12_analysis_only_blocks_flash_and_forces_unverified_verdict(self) -> None:
        wf = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        wf.code_patched = True
        h = IntegratedHarness(workflow=wf, gdb=SimulatedGdbSession(intent="probe-test"), flash_authorized=False, reset_authorized=False)

        with self.assertRaises(PermissionError):
            h.run_authorized_flash("d" * 64)
        with self.assertRaises(PermissionError):
            h.run_authorized_reset()
        with self.assertRaises(PermissionError):
            h.run_authorized_build_and_flash()

        report = wf.finalize_report()
        self.assertEqual(report["verdict"], "代码层修复已完成，但尚未完成板端验证。")
        self.assertEqual(report["session"]["final"]["regression"], "not-run")

    def test_s03_pure_gdb_ready_without_uart_port_or_serial_number(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_home = tmp_path / "data"
            (data_home / "stations").mkdir(parents=True)
            jlink_dir = tmp_path / "JLink_V900"
            jlink_dir.mkdir()
            (jlink_dir / "JLink.exe").write_text("", encoding="utf-8")
            gdb_exe = tmp_path / "arm-none-eabi-gdb.exe"
            gdb_exe.write_text("", encoding="utf-8")

            stat_cfg = {
                "schemaVersion": 2,
                "stationId": "gdb-only-bench",
                "probe": {
                    "provider": "jlink",
                    "interface": "SWD",
                    "speedKHz": 4000,
                    "selection": "auto-if-single",
                    "serialNumber": None,
                },
                "uart": {"port": "COM_UNSET", "baudRate": 115200},
                "tools": {
                    "keilPath": "<KEIL_INSTALL_DIR>/UV4/UV4.exe",
                    "jlinkInstallDir": str(jlink_dir),
                    "gdbPath": str(gdb_exe),
                },
                "preflight": {
                    "requireOfficialProbe": False,
                    "requireSerialNumber": False,
                    "allowUnknownHardwareVersion": True,
                },
            }
            (data_home / "stations" / "gdb-only-bench.json").write_text(json.dumps(stat_cfg), encoding="utf-8")

            rep = check_station.inspect_station(
                station_ref=None,
                explicit_data_home=str(data_home),
                intent="preserve-attach",
                port_checker=lambda _h, _p: False,
            )
            self.assertEqual(rep["status"], "READY")
            self.assertEqual(rep["station"]["source"], "unique-station")

    def test_s14_multi_station_discovery_and_windows_non_ascii_spaces_version_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "调试 测试目录 (Bench v1.0)"
            data_home = base / "调试 数据根目录"
            stations_dir = data_home / "stations"
            stations_dir.mkdir(parents=True)

            segger_parent = base / "Program Files" / "SEGGER 测试"
            jlink_ver = segger_parent / "JLink_V9.10b"
            jlink_ver.mkdir(parents=True)
            (jlink_ver / "JLink.exe").write_text("", encoding="utf-8")

            gdb_exe = base / "工具 链" / "arm-none-eabi-gdb.exe"
            gdb_exe.parent.mkdir(parents=True)
            gdb_exe.write_text("", encoding="utf-8")

            elf = _build_synthetic_elf32(base / "构建 输出 固件 v1.0.axf", include_dwarf=True)

            station_one = stations_dir / "工位 01.json"
            station_two = stations_dir / "station two.json"
            cfg_obj = {
                "schemaVersion": 2,
                "stationId": "工位 01",
                "probe": {
                    "provider": "jlink",
                    "interface": "SWD",
                    "speedKHz": 4000,
                    "selection": "auto-if-single",
                    "serialNumber": None,
                },
                "uart": {"port": "COM7", "baudRate": 115200},
                "tools": {
                    "keilPath": str(base / "Keil v5" / "UV4.exe"),
                    "jlinkInstallDir": str(segger_parent),
                    "gdbPath": str(gdb_exe),
                },
                "preflight": {
                    "requireOfficialProbe": False,
                    "requireSerialNumber": False,
                    "allowUnknownHardwareVersion": True,
                },
            }
            station_one.write_text(json.dumps(cfg_obj, ensure_ascii=False), encoding="utf-8")

            res_paths = _run_py_script("firmware_debug_paths.py", ["--json"], {"FIRMWARE_DEBUG_HOME": str(data_home)})
            self.assertEqual(res_paths.returncode, 0)
            self.assertEqual(json.loads(res_paths.stdout)["source"], "env")

            res_val = _run_py_script("validate_configs.py", ["--station", "工位 01", "--data-home", str(data_home), "--json"])
            self.assertEqual(res_val.returncode, 0)

            res_st = _run_py_script("check_station.py", ["--data-home", str(data_home), "--intent", "preserve-attach", "--json"])
            self.assertEqual(res_st.returncode, 0)
            st_json = json.loads(res_st.stdout)
            self.assertEqual(st_json["status"], "READY")
            self.assertIn("versionedCandidates", st_json["tools"]["jlink"])
            self.assertTrue(any("JLink_V9.10b" in c for c in st_json["tools"]["jlink"]["versionedCandidates"]))

            cfg_two = dict(cfg_obj, stationId="station two")
            station_two.write_text(json.dumps(cfg_two, ensure_ascii=False), encoding="utf-8")
            res_amb = _run_py_script("check_station.py", ["--data-home", str(data_home), "--json"])
            self.assertEqual(res_amb.returncode, 1)
            self.assertEqual(json.loads(res_amb.stdout)["status"], "AMBIGUOUS_STATION")

            res_dis = _run_py_script(
                "check_station.py",
                ["--data-home", str(data_home), "--json"],
                {"FIRMWARE_DEBUG_STATION": "工位 01"},
            )
            self.assertEqual(res_dis.returncode, 0)

            res_sym = _run_py_script("check_symbols.py", ["--elf", str(elf), "--data-home", str(data_home), "--json"])
            sym_json = json.loads(res_sym.stdout)
            self.assertTrue(sym_json["elf"]["hasDwarfSections"])

    def test_release_notices_and_readme_sync(self) -> None:
        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for marker in (
            "Copyright (c) 2026 notnameuse",
            "Copyright (c) 2026 Rance",
            "Copyright (c) 2026 The Sprk Factory",
            "Copyright (c) 2026 luhao200",
            "001a30c677ee473a871af35fe392e494eca4542f",
            "69d19338ef1eface1efba3b879b65010380492fd",
            "ad0c023946ee5400bf5a87f739bef0595cccef97",
        ):
            self.assertIn(marker, notices)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for required_ref in (
            "THIRD_PARTY_NOTICES.md",
            "docs/verification-matrix.md",
            "docs/mcp-compatibility.md",
            "docs/installation.md",
            "examples/generic-cm4-demo/",
            "skills/firmware-debug-workflow/",
            "skills/firmware-debug-gdb/",
        ):
            self.assertIn(required_ref, readme)

        for path in [
            REPO_ROOT / "THIRD_PARTY_NOTICES.md",
            REPO_ROOT / "README.md",
            REPO_ROOT / "CHANGELOG.md",
            REPO_ROOT / "docs" / "verification-matrix.md",
            REPO_ROOT / "docs" / "mcp-compatibility.md",
            Path(__file__),
        ]:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(text), f"Drive path found in {path.name}")
            self.assertIsNone(TRAILING_WS_RE.search(text), f"Trailing whitespace in {path.name}")


if __name__ == "__main__":
    unittest.main()
