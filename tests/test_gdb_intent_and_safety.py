"""Offline behavioral simulation tests for firmware-debug-gdb intents, traps, and teardown."""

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

TOOLS_FIXTURE = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_v0_8_0.json").read_text(encoding="utf-8")
)

# Subset of tools in J-Link MCP v0.8.0 that fall back to withPreflight()/recover() when useGdb() is false
WITH_PREFLIGHT_WHEN_NO_GDB = frozenset(
    {
        "snapshot",
        "device_info",
        "halt",
        "resume",
        "reset",
        "step",
        "read_memory",
        "write_memory",
        "read_registers",
        "read_register",
        "read_peripheral",
        "decode_register",
        "diagnose_crash",
        "probe_command",
    }
)


@dataclass
class SimulatedGdbSession:
    """Offline policy and state-machine model enforcing SKILL.md safety guarantees."""

    intent: str
    gdb_available: bool = True
    port_externally_occupied: bool = False
    halt_confirmed: bool = True
    exit_policy: str = "leave-halted"
    use_gdb: bool = False
    server_started_by_us: bool = False
    probe_owner: str = "none"
    target_running: bool = False
    state: str = "PRECHECK"
    cache_valid: bool = False
    cached_regs: dict[str, str] = field(default_factory=dict)
    breakpoints: list[dict[str, Any]] = field(default_factory=list)
    events: list[str] = field(default_factory=list)

    def _validate_tool_exists(self, tool: str) -> None:
        if tool not in TOOLS_FIXTURE["tools"]:
            raise ValueError(f"Unknown J-Link MCP tool: {tool}")

    def connect(self, elf_file: str) -> str:
        if self.intent == "probe-test":
            raise PermissionError("Probe Test intent must not connect GDB or halt target")
        if self.port_externally_occupied:
            self.state = "BLOCKED_PORT_OCCUPIED"
            raise ConnectionError("Port externally occupied; refuse auto-kill or hijack")
        if not self.gdb_available:
            self.state = "BLOCKED_MISSING_GDB"
            raise RuntimeError("MISSING_GDB: Preserve Attach / Launch cannot safely use GDB MI")
        if not self.halt_confirmed:
            self.state = "BLOCKED_NEEDS_CONFIRMATION"
            raise PermissionError("Halt safety confirmation required before GDB attach")
        self.events.extend(["gdb_server_start", f"gdb_connect({elf_file})"])
        self.server_started_by_us = True
        self.probe_owner = "jlink-mcp"
        self.use_gdb = True
        self.target_running = False
        self.state = "CONNECTED_HALTED"
        return self.state

    def execute_tool(self, tool: str, args: dict[str, Any] | None = None, *, timed_out: bool = False) -> str:
        self._validate_tool_exists(tool)
        params = args or {}

        if self.state == "UNKNOWN":
            if tool not in ("gdb_server_status", "gdb_wait"):
                raise PermissionError(f"State is UNKNOWN; {tool} blocked until state verified")

        if tool in ("flash", "erase") or (tool == "gdb_load" and params.get("flash") is True):
            raise PermissionError(f"{tool} with flash/erase is out of scope for firmware-debug-gdb")

        if tool == "probe_command" and (self.intent == "preserve-attach" or self.server_started_by_us):
            raise PermissionError("probe_command bypasses useGdb() and evicts active GDB server")

        if self.intent == "probe-test":
            allowed_probe_test = {
                "list_devices",
                "search_devices",
                "set_device",
                "set_serial_number",
                "get_config",
                "check_setup",
                "gdb_server_status",
            }
            if tool not in allowed_probe_test:
                raise PermissionError(f"{tool} forbidden in Probe Test intent")
            self.events.append(tool)
            return "OK"

        if self.intent == "preserve-attach":
            if tool in ("start_debug_session", "reset", "write_memory", "step", "resume"):
                raise PermissionError(f"{tool} forbidden in Preserve Attach intent")
            if tool in WITH_PREFLIGHT_WHEN_NO_GDB and not self.use_gdb:
                raise PermissionError(
                    f"{tool} blocked before gdb_connect: risk of implicit withPreflight()/recover() reset"
                )

        if self.target_running and tool in (
            "read_registers",
            "read_register",
            "read_memory",
            "gdb_backtrace",
            "diagnose_crash",
            "read_peripheral",
        ):
            raise RuntimeError("Target is still running; must confirm *stopped via gdb_wait first")

        if timed_out:
            self.state = "UNKNOWN"
            self.cache_valid = False
            self.events.append(f"{tool}:TIMEOUT->UNKNOWN")
            return "UNKNOWN"

        if tool == "reset":
            self.cache_valid = False
            self.cached_regs.clear()
            self.target_running = not params.get("halt", False)
            self.state = "LAUNCH_RUNNING" if self.target_running else "LAUNCH_HALTED"
            self.events.append("reset")
            return self.state

        if tool == "set_breakpoint":
            raw_addr = int(params["address"], 16)
            masked_addr = f"0x{(raw_addr & ~1):08x}"
            bp = {"id": len(self.breakpoints) + 1, "address": masked_addr}
            self.breakpoints.append(bp)
            self.events.append(f"set_breakpoint({masked_addr})")
            return masked_addr

        if tool == "read_registers":
            self.cached_regs = {"pc": "0x08004100", "sp": "0x20010000", "xpsr": "0x01000000"}
            self.cache_valid = True
            self.events.append("read_registers")
            return "OK"

        if tool == "gdb_command":
            cmd = str(params.get("command", "")).strip()
            if cmd in ("continue", "c", "step", "next", "finish", "run"):
                if params.get("async_running"):
                    self.target_running = True
                    self.events.append(f"gdb_command({cmd})->running")
                    return "running"
            self.events.append(f"gdb_command({cmd})")
            return "OK"

        if tool == "gdb_wait":
            self.target_running = False
            self.state = "STOPPED"
            self.events.append("gdb_wait->*stopped")
            return "stopped"

        self.events.append(tool)
        return "OK"

    def teardown(self) -> dict[str, Any]:
        # Step 1: Remove only session breakpoints via gdb_command delete
        for bp in list(self.breakpoints):
            if self.use_gdb:
                self.events.append(f"gdb_command(delete {bp['id']})")
            self.breakpoints.remove(bp)

        # Step 2: Apply exitPolicy
        if self.exit_policy == "resume-with-approval":
            self.events.append("exitPolicy:resume-with-approval")
        elif self.exit_policy == "restore":
            self.events.append("exitPolicy:restore")
        else:
            self.events.append("exitPolicy:leave-halted")

        # Step 3: Disconnect GDB
        if self.use_gdb:
            self.events.append("gdb_disconnect")
            self.use_gdb = False

        # Step 4: Stop GDB server ONLY if owned by us
        if self.server_started_by_us and self.probe_owner == "jlink-mcp":
            self.events.append("gdb_server_stop")
            self.server_started_by_us = False
            self.probe_owner = "none"

        # Step 5: Verify release
        self.events.append("gdb_server_status(verify_released)")
        return {
            "schemaVersion": 2,
            "sessionId": "20260101T000000Z-sim-0001",
            "projectId": "sample-firmware-app",
            "stationId": "bench-test",
            "boardBinding": {
                "probe": {"provider": "jlink", "serialNumber": None, "identityMethod": "single-device"},
                "uartIdentity": {"port": None, "verified": False},
                "confirmedForWrite": False,
            },
            "build": {
                "targetName": "App_Debug",
                "symbolFile": "build/app/app.axf",
                "symbolSha256": "0" * 64,
                "flashArtifact": None,
                "flashArtifactSha256": None,
            },
            "operations": {
                "flashOwner": None,
                "flashVerification": "not-performed",
                "gdbIntent": self.intent,
                "probeOwner": "none",
                "gdbConnected": False,
                "breakpointsCreated": [],
                "status": "completed",
            },
            "final": {
                "mcuState": "halted",
                "exitPolicyApplied": self.exit_policy,
                "probeReleased": not self.server_started_by_us,
                "breakpointsCleared": len(self.breakpoints) == 0,
                "regression": "not-run",
            },
        }


class TestGdbIntentAndSafety(unittest.TestCase):
    def test_probe_test_allows_discovery_only(self) -> None:
        sim = SimulatedGdbSession(intent="probe-test")
        self.assertEqual(sim.execute_tool("list_devices"), "OK")
        self.assertEqual(sim.execute_tool("set_device", {"device": "YOUR_MCU_DEVICE"}), "OK")
        self.assertEqual(sim.execute_tool("check_setup"), "OK")
        with self.assertRaises(PermissionError):
            sim.execute_tool("reset")
        with self.assertRaises(PermissionError):
            sim.connect("app.axf")

    def test_preserve_attach_blocks_non_gdb_before_connect_and_blocks_destructive_tools(self) -> None:
        sim = SimulatedGdbSession(intent="preserve-attach")
        # Before gdb_connect, tools backed by withPreflight()/recover() MUST be refused
        for dangerous in ("snapshot", "diagnose_crash", "read_registers", "device_info"):
            with self.assertRaises(PermissionError):
                sim.execute_tool(dangerous)

        sim.connect("app.axf")
        # After gdb_connect (use_gdb=True), read inspection is safe
        self.assertEqual(sim.execute_tool("read_registers"), "OK")
        self.assertEqual(sim.execute_tool("diagnose_crash"), "OK")
        self.assertEqual(sim.execute_tool("gdb_backtrace", {"full": True}), "OK")

        # Forbidden mutation / reset / session eviction tools stay blocked even after attach
        for forbidden in ("start_debug_session", "reset", "write_memory", "probe_command", "flash", "erase"):
            with self.assertRaises(PermissionError):
                sim.execute_tool(forbidden)
        with self.assertRaises(PermissionError):
            sim.execute_tool("gdb_load", {"elfFile": "app.axf", "flash": True})

    def test_missing_gdb_blocks_preserve_attach_cleanly(self) -> None:
        sim = SimulatedGdbSession(intent="preserve-attach", gdb_available=False)
        with self.assertRaises(RuntimeError) as ctx:
            sim.connect("app.axf")
        self.assertIn("MISSING_GDB", str(ctx.exception))
        self.assertEqual(sim.state, "BLOCKED_MISSING_GDB")
        self.assertFalse(sim.use_gdb)

    def test_async_running_and_timeout_unknown_state_protocol(self) -> None:
        sim = SimulatedGdbSession(intent="launch")
        sim.connect("app.axf")
        # Thumb vector address gets LSB masked (& ~1) when arming breakpoint
        bp_addr = sim.execute_tool("set_breakpoint", {"address": "0x08004101"})
        self.assertEqual(bp_addr, "0x08004100")

        self.assertEqual(
            sim.execute_tool("gdb_command", {"command": "continue", "async_running": True}),
            "running",
        )
        # Reading locals/registers while targetRunning must be rejected
        with self.assertRaises(RuntimeError):
            sim.execute_tool("read_registers")

        # Confirm stop via gdb_wait first
        self.assertEqual(sim.execute_tool("gdb_wait", {"timeout": 5000}), "stopped")
        self.assertEqual(sim.execute_tool("read_registers"), "OK")
        self.assertTrue(sim.cache_valid)

        # Reset invalidates cached state
        sim.execute_tool("reset", {"halt": True})
        self.assertFalse(sim.cache_valid)
        self.assertEqual(sim.cached_regs, {})

        # Timeout moves state to UNKNOWN and freezes mutating operations
        self.assertEqual(sim.execute_tool("gdb_wait", {"timeout": 1000}, timed_out=True), "UNKNOWN")
        with self.assertRaises(PermissionError):
            sim.execute_tool("reset", {"halt": True})
        # Conservative read status check remains allowed
        self.assertEqual(sim.execute_tool("gdb_server_status"), "OK")

    def test_port_occupied_refuses_hijack_and_teardown_cleans_owned_session(self) -> None:
        blocked = SimulatedGdbSession(intent="launch", port_externally_occupied=True)
        with self.assertRaises(ConnectionError):
            blocked.connect("app.axf")
        blocked_record = blocked.teardown()
        # External server NOT stopped because server_started_by_us is False
        self.assertNotIn("gdb_server_stop", blocked.events)
        self.assertEqual(validate_configs.validate_session_record(blocked_record)["errors"], [])

        owned = SimulatedGdbSession(intent="launch", exit_policy="leave-halted")
        owned.connect("app.axf")
        owned.execute_tool("set_breakpoint", {"address": "0x08004123"})
        record = owned.teardown()
        self.assertEqual(owned.breakpoints, [])
        self.assertIn("gdb_command(delete 1)", owned.events)
        self.assertIn("gdb_disconnect", owned.events)
        self.assertIn("gdb_server_stop", owned.events)
        self.assertEqual(validate_configs.validate_session_record(record)["errors"], [])
        self.assertTrue(record["final"]["probeReleased"])
        self.assertTrue(record["final"]["breakpointsCleared"])


if __name__ == "__main__":
    unittest.main()
