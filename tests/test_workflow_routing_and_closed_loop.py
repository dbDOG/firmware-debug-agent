"""Offline behavioral simulation tests for firmware-debug-workflow routing and closed loop."""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import validate_configs  # noqa: E402

SERIAL_TOOLS = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "serial_agent_mcp_tools.json").read_text(encoding="utf-8")
)["tools"]
JLINK_TOOLS = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_v0_8_0.json").read_text(encoding="utf-8")
)["tools"]

SERIAL_ONLY_INTENTS = {"uart", "serial_log", "build_keil", "flash_keil"}
JLINK_ONLY_INTENTS = {"registers", "gdb", "rtt", "svd"}


def route_entry_skill(user_request: str) -> str:
    """Model top-level peer Skill dispatch between workflow, gdb, and read-only serial."""
    lowered = user_request.lower()
    direct_gdb_markers = ("breakpoint", "断点", "单步", "调用栈", "backtrace", "局部变量", "preserve attach")
    if any(m in lowered for m in direct_gdb_markers) and "修复" not in lowered and "烧录" not in lowered:
        return "firmware-debug-gdb"
    serial_only_markers = ("只看串口", "read_serial_log", "at指令", "at command")
    if any(m in lowered for m in serial_only_markers) and "修复" not in lowered and "编译" not in lowered:
        return "serialagent-skill"
    return "firmware-debug-workflow"


@dataclass
class SimulatedWorkflowSession:
    """Offline policy simulator for evidence routing, handoff, flash bounds, and UNKNOWN recovery."""

    project_cfg: dict[str, Any]
    serial_mcp_version: str = "head"
    probe_owner: str = "none"
    gdb_server_running: bool = False
    gdb_connected: bool = False
    has_gnu_gdb: bool = True
    uart_connected: bool = True
    rtt_integrated: bool = False
    keil_active_target: str | None = None
    keil_task_busy: bool = False
    halt_safety_approved: bool = True
    auto_approve_tools: bool = True  # S12: auto-approve MUST NOT override safety locks
    build_run_id: int = 0
    symbol_sha256: str | None = None
    flash_artifact_sha256: str | None = None
    build_status: str = "not-started"
    flash_status: str = "not-performed"
    mcu_state: str = "running"
    board_verified: bool = False
    original_condition_retested: bool = False
    code_patched: bool = False
    events: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)

    def choose_evidence_order(
        self,
        *,
        symptom: str,
        uart_log_is_fresh: bool = True,
        require_waveform: bool = False,
    ) -> dict[str, Any]:
        """Select evidence channel by lifetime, CPU state, and side effects (never blind UART-first)."""
        if require_waveform:
            self.gaps.append("oscilloscope/logic_analyzer:MCP Unsupported")
            return {"channel": "manual-instrument", "mcpCallsAllowed": [], "degraded": True}

        lowered = symptom.lower()
        if any(k in lowered for k in ("hardfault", "crash", "死机", "watchdog")):
            if not self.halt_safety_approved:
                raise PermissionError("haltSafetyPolicy: actuator/safety approval required before Preserve Attach")
            if not self.has_gnu_gdb:
                raise RuntimeError("MISSING_GDB: cannot run safe zero-reset Preserve Attach without GNU GDB")
            # Preserve volatile fault registers via firmware-debug-gdb rules before any reset/flash
            return {
                "channel": "swd-gdb-preserve-attach",
                "delegateGuide": "firmware-debug-gdb",
                "useUartBeforeAttach": False,
                "forbidReset": True,
            }

        if "rtt" in lowered and self.rtt_integrated:
            if self.probe_owner not in ("none", "jlink-mcp"):
                return {"channel": "blocked-probe-busy", "reason": f"probe held by {self.probe_owner}"}
            return {
                "channel": "rtt",
                "requiresStopModeWarning": True,
                "rttAddressConfigured": True,
            }

        if self.uart_connected:
            if not uart_log_is_fresh:
                # Must distinguish stale historical logs from fresh baseline evidence
                self.events.append("save_stale_evidence_then_clear_serial_log")
            return {"channel": "uart", "mcp": "serial-agent-mcp", "jlinkInvoked": False}

        return {"channel": "swd-gdb-fallback", "delegateGuide": "firmware-debug-gdb"}

    def call_mcp(
        self,
        server: str,
        tool: str,
        domain: str,
        args: dict[str, Any] | None = None,
        *,
        timed_out: bool = False,
    ) -> str:
        """Enforce cross-MCP firewalls, tool availability, timeout UNKNOWN handling, and handoff rules."""
        params = args or {}

        # S10: Prevent cross-MCP misuse
        if server == "serial-agent" and domain in JLINK_ONLY_INTENTS:
            raise PermissionError(f"Cross-MCP misuse: Serial Agent cannot execute {domain} ({tool})")
        if server == "jlink" and domain in SERIAL_ONLY_INTENTS - {"flash_keil"}:
            raise PermissionError(f"Cross-MCP misuse: J-Link MCP cannot execute UART operation {tool}")

        # Verify tool existence against fixtures
        if server == "serial-agent":
            if tool not in SERIAL_TOOLS:
                raise ValueError(f"Unknown Serial Agent tool: {tool}")
            if self.serial_mcp_version == "1.1.0" and not SERIAL_TOOLS[tool]["availableInNpm110"]:
                raise RuntimeError(f"Tool {tool} unavailable on npm 1.1.0 cache (13-tool package)")
        elif server == "jlink":
            if tool not in JLINK_TOOLS:
                raise ValueError(f"Unknown J-Link MCP tool: {tool}")
        else:
            raise ValueError(f"Unknown MCP server: {server}")

        if self.mcu_state == "unknown":
            if tool in ("flash_keil_firmware", "build_and_flash_keil", "flash", "erase", "reset"):
                raise PermissionError(f"MCU/Flash state is UNKNOWN; {tool} forbidden before recovery check")

        # Build / Flash checks
        if tool in ("build_keil_project", "build_and_flash_keil"):
            build_sys = self.project_cfg["build"]["system"]
            if build_sys != "keil":
                raise RuntimeError(f"Serial Agent Keil tools cannot build system={build_sys!r}")
            expected_target = self.project_cfg["build"]["targetName"]
            if self.keil_active_target != expected_target:
                raise RuntimeError(
                    f"Target mismatch: Serial Agent active={self.keil_active_target!r} != project {expected_target!r}"
                )

        if tool in ("flash_keil_firmware", "build_and_flash_keil", "flash", "erase"):
            if not self.halt_safety_approved:
                # Even under auto_approve_tools=True, safety confirmation blocks invasive writes
                raise PermissionError("Safety approval missing; auto-approve cannot authorize flash/erase")
            proj_check = validate_configs.validate_project_config(self.project_cfg)
            if proj_check["errors"]:
                raise PermissionError(f"Flash bounds invalid: {proj_check['errors']}")
            flash_owner = self.project_cfg["flash"]["owner"]
            if server == "serial-agent" and flash_owner != "serial-agent-keil":
                raise PermissionError(f"Single Flash Owner violation: expected {flash_owner}, got serial-agent")
            if server == "jlink" and flash_owner != "jlink-mcp":
                raise PermissionError(f"Single Flash Owner violation: expected {flash_owner}, got jlink-mcp")
            if tool == "erase":
                raise PermissionError("J-Link erase is full-chip erase and violates protectedRanges safety")
            if server == "serial-agent" and (self.gdb_server_running or self.probe_owner == "jlink-mcp"):
                raise PermissionError("Probe Handoff Barrier: release J-Link GDB Server before Serial Agent flash")
            if self.keil_task_busy:
                raise RuntimeError("HTTP 409 KEIL_TASK_BUSY: prior build/flash still running")
            # Record MCP lack of sector-level protection explicitly
            self.gaps.append("flashRangeEnforcement:mcp-lacks-hardware-sector-lock")

        if timed_out and tool in (
            "build_keil_project",
            "flash_keil_firmware",
            "build_and_flash_keil",
            "run_custom_command",
        ):
            self.keil_task_busy = True
            self.flash_status = "unknown"
            self.mcu_state = "unknown"
            self.events.append(f"{tool}:5s-timeout->UNKNOWN")
            return "UNKNOWN"

        if tool in ("gdb_server_start", "gdb_connect"):
            if not self.halt_safety_approved:
                raise PermissionError("haltSafetyPolicy blocks attaching/halting target")
            self.gdb_server_running = True
            self.probe_owner = "jlink-mcp"
            if tool == "gdb_connect":
                self.gdb_connected = True
            self.mcu_state = "halted"

        if tool in ("gdb_disconnect", "gdb_server_stop"):
            if tool == "gdb_disconnect":
                self.gdb_connected = False
            if tool == "gdb_server_stop":
                self.gdb_server_running = False
                self.probe_owner = "none"

        if tool == "build_keil_project":
            self.build_run_id += 1
            self.build_status = "succeeded"
            self.symbol_sha256 = f"{self.build_run_id:064x}"

        if tool == "flash_keil_firmware":
            self.flash_artifact_sha256 = params.get("hexSha256", "a" * 64)
            self.flash_status = "verified"

        self.events.append(f"{server}.{tool}")
        return "OK"

    def finalize_report(self) -> dict[str, Any]:
        """Generate strict validation verdict obeying §21 fix completion criteria."""
        verified = (
            self.build_status == "succeeded"
            and self.flash_status == "verified"
            and self.board_verified
            and self.original_condition_retested
            and self.symbol_sha256 is not None
            and self.flash_artifact_sha256 is not None
        )
        verdict = "问题已解决" if verified else "代码层修复已完成，但尚未完成板端验证。"
        session = {
            "schemaVersion": 2,
            "sessionId": "20260101T000000Z-wf-0001",
            "projectId": self.project_cfg["projectId"],
            "stationId": "bench-test",
            "boardBinding": {
                "probe": {"provider": "jlink", "serialNumber": None, "identityMethod": "single-device"},
                "uartIdentity": {"port": "COM9" if self.uart_connected else None, "verified": self.uart_connected},
                "confirmedForWrite": True,
            },
            "build": {
                "targetName": self.project_cfg["build"]["targetName"],
                "symbolFile": self.project_cfg["build"]["symbolFile"],
                "symbolSha256": self.symbol_sha256,
                "flashArtifact": "build/app/app.hex" if self.flash_artifact_sha256 else None,
                "flashArtifactSha256": self.flash_artifact_sha256,
            },
            "operations": {
                "flashOwner": self.project_cfg["flash"]["owner"],
                "flashVerification": self.flash_status,
                "gdbIntent": "preserve-attach",
                "probeOwner": self.probe_owner,
                "gdbConnected": self.gdb_connected,
                "breakpointsCreated": [],
                "status": "unknown" if self.mcu_state == "unknown" else "completed",
            },
            "final": {
                "mcuState": self.mcu_state,
                "exitPolicyApplied": "leave-halted",
                "probeReleased": not self.gdb_server_running,
                "breakpointsCleared": True,
                "regression": "passed" if verified else "not-run",
            },
        }
        return {"verdict": verdict, "session": session, "gaps": list(self.gaps)}


class TestWorkflowRoutingAndClosedLoop(unittest.TestCase):
    def setUp(self) -> None:
        self.project_cfg = json.loads(
            (REPO_ROOT / "config" / "project.example.json").read_text(encoding="utf-8")
        )

    def test_entry_routing_separates_workflow_direct_gdb_and_serial(self) -> None:
        self.assertEqual(
            route_entry_skill("固件跑半小时后偶发死机并需要定位修复后编译烧录验证"),
            "firmware-debug-workflow",
        )
        self.assertEqual(
            route_entry_skill("请帮我在 main_loop 打个断点并看变量和调用栈"),
            "firmware-debug-gdb",
        )
        self.assertEqual(
            route_entry_skill("只看串口日志和发一个 AT指令 检查返回"),
            "serialagent-skill",
        )

    def test_evidence_routing_respects_lifetime_and_degradation(self) -> None:
        sim = SimulatedWorkflowSession(project_cfg=self.project_cfg, rtt_integrated=True)

        # Normal comms bug -> fresh UART only, zero J-Link calls
        uart_choice = sim.choose_evidence_order(symptom="UART protocol timeout", uart_log_is_fresh=False)
        self.assertEqual(uart_choice["channel"], "uart")
        self.assertFalse(uart_choice["jlinkInvoked"])
        self.assertIn("save_stale_evidence_then_clear_serial_log", sim.events)

        # HardFault/Crash -> bypass "UART first", route to Preserve Attach with no reset
        crash_choice = sim.choose_evidence_order(symptom="HardFault intermittent crash")
        self.assertEqual(crash_choice["channel"], "swd-gdb-preserve-attach")
        self.assertFalse(crash_choice["useUartBeforeAttach"])
        self.assertTrue(crash_choice["forbidReset"])

        # RTT available & probe idle -> notes stop-mode CPU interference
        rtt_choice = sim.choose_evidence_order(symptom="check RTT log stream")
        self.assertEqual(rtt_choice["channel"], "rtt")
        self.assertTrue(rtt_choice["requiresStopModeWarning"])

        # Waveform required -> honest MCP Unsupported degradation
        wave_choice = sim.choose_evidence_order(symptom="I2C NACK check", require_waveform=True)
        self.assertEqual(wave_choice["channel"], "manual-instrument")
        self.assertTrue(wave_choice["degraded"])
        self.assertIn("oscilloscope/logic_analyzer:MCP Unsupported", sim.gaps)

    def test_cross_mcp_misuse_npm110_drift_and_safety_interlocks(self) -> None:
        sim = SimulatedWorkflowSession(
            project_cfg=self.project_cfg,
            serial_mcp_version="1.1.0",
            halt_safety_approved=False,
            auto_approve_tools=True,
        )
        # S10: Cross-MCP blocks
        with self.assertRaises(PermissionError):
            sim.call_mcp("serial-agent", "read_serial_log", "registers")
        with self.assertRaises(PermissionError):
            sim.call_mcp("jlink", "read_registers", "uart")

        # S19: 1.1.0 npm package does not include run_custom_command
        with self.assertRaises(RuntimeError):
            sim.call_mcp("serial-agent", "run_custom_command", "build_keil")

        # S12: Tool auto-approval does NOT override unapproved safety-critical Halt/Flash
        with self.assertRaises(PermissionError):
            sim.call_mcp("jlink", "gdb_server_start", "gdb")

    def test_keil_target_mismatch_probe_handoff_and_flash_range_protection(self) -> None:
        sim = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="Bootloader")
        # Multi-target mismatch stops Keil build
        with self.assertRaises(RuntimeError):
            sim.call_mcp("serial-agent", "build_keil_project", "build_keil")

        sim.keil_active_target = "App_Debug"
        self.assertEqual(sim.call_mcp("serial-agent", "build_keil_project", "build_keil"), "OK")

        # While J-Link GDB Server holds probe, Serial Agent flash MUST block (Probe Handoff Barrier)
        sim.call_mcp("jlink", "gdb_server_start", "gdb")
        sim.call_mcp("jlink", "gdb_connect", "gdb")
        with self.assertRaises(PermissionError):
            sim.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil")

        # Clean teardown frees probe ownership before Serial Agent flashes
        sim.call_mcp("jlink", "gdb_disconnect", "gdb")
        sim.call_mcp("jlink", "gdb_server_stop", "gdb")

        # Overlapping protectedRange blocks flash
        bad_proj = json.loads(json.dumps(self.project_cfg))
        bad_proj["flash"]["allowedRanges"] = [{"name": "overlap", "start": "0x08001000", "size": "0x10000"}]
        sim_bad = SimulatedWorkflowSession(project_cfg=bad_proj)
        with self.assertRaises(PermissionError):
            sim_bad.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil")

        # Single Flash Owner enforced + distinct AXF/HEX SHA256 linked cleanly
        self.assertEqual(
            sim.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil", {"hexSha256": "b" * 64}),
            "OK",
        )
        self.assertIn("flashRangeEnforcement:mcp-lacks-hardware-sector-lock", sim.gaps)

        # Without board regression -> MUST state unverified disclaimer (S16)
        unverified = sim.finalize_report()
        self.assertEqual(unverified["verdict"], "代码层修复已完成，但尚未完成板端验证。")
        self.assertEqual(validate_configs.validate_session_record(unverified["session"])["errors"], [])

        # With real board verification & original condition retest -> Verified complete
        sim.board_verified = True
        sim.original_condition_retested = True
        verified = sim.finalize_report()
        self.assertEqual(verified["verdict"], "问题已解决")
        self.assertNotEqual(
            verified["session"]["build"]["symbolSha256"],
            verified["session"]["build"]["flashArtifactSha256"],
        )

    def test_serial_agent_5s_timeout_triggers_unknown_and_blocks_backend_switch(self) -> None:
        sim = SimulatedWorkflowSession(project_cfg=self.project_cfg, keil_active_target="App_Debug")
        sim.call_mcp("serial-agent", "build_keil_project", "build_keil")

        # 5s timeout puts session into UNKNOWN & extension holds keilTaskRunning
        status = sim.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil", timed_out=True)
        self.assertEqual(status, "UNKNOWN")

        # Retrying same backend OR switching to J-Link MCP flash while UNKNOWN MUST be rejected
        with self.assertRaises(PermissionError):
            sim.call_mcp("serial-agent", "flash_keil_firmware", "flash_keil")
        sim.project_cfg["flash"]["owner"] = "jlink-mcp"
        with self.assertRaises(PermissionError):
            sim.call_mcp("jlink", "flash", "flash_keil")

        # Passive non-destructive observation remains legal
        self.assertEqual(sim.call_mcp("serial-agent", "read_serial_log", "uart"), "OK")
        self.assertEqual(sim.call_mcp("jlink", "gdb_server_status", "gdb"), "OK")
        report = sim.finalize_report()
        self.assertEqual(report["session"]["operations"]["status"], "unknown")
        self.assertEqual(report["verdict"], "代码层修复已完成，但尚未完成板端验证。")

    def test_non_keil_build_and_jlink_erase_blocked(self) -> None:
        non_keil_proj = json.loads(json.dumps(self.project_cfg))
        non_keil_proj["build"]["system"] = "cmake"
        non_keil_proj["flash"]["owner"] = "jlink-mcp"
        sim = SimulatedWorkflowSession(project_cfg=non_keil_proj)
        # Non-Keil project cannot be forced into Serial Agent Keil build tool
        with self.assertRaises(RuntimeError):
            sim.call_mcp("serial-agent", "build_keil_project", "build_keil")
        # J-Link full-chip erase must be rejected to protect protectedRanges (e.g., Bootloader)
        with self.assertRaises(PermissionError):
            sim.call_mcp("jlink", "erase", "flash_keil")


if __name__ == "__main__":
    unittest.main()
