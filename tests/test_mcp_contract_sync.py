"""Verification tests ensuring MCP contract fixtures stay synced with public docs and schemas."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE

REPO_ROOT = Path(__file__).resolve().parent.parent
JLINK_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_v0_8_0.json"
JLINK_FORK_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_fork_v0_8_0.json"
SERIAL_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "serial_agent_mcp_tools.json"
COMPAT_DOC = REPO_ROOT / "docs" / "mcp-compatibility.md"
CASE_STUDY_DOC = REPO_ROOT / "docs" / "case-study-dwt-demcr-conflict.md"


class TestMcpContractSync(unittest.TestCase):
    def test_jlink_and_serial_fixtures_cover_all_verified_tools(self) -> None:
        jlink = json.loads(JLINK_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(len(jlink["tools"]), 48)
        self.assertEqual(jlink["tools"]["rtt_read"]["params"], ["count", "oldest"])
        self.assertEqual(
            jlink["tools"]["rtt_search"]["params"],
            ["level", "module", "pattern", "count"],
        )
        self.assertEqual(jlink["tools"]["rtt_send"]["params"], ["data"])
        self.assertEqual(jlink["tools"]["rtt_status"]["params"], ["address"])
        self.assertEqual(jlink["tools"]["telnet_proxy_read"]["params"], ["lines"])

        serial = json.loads(SERIAL_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(len(serial["tools"]), 14)
        self.assertFalse(serial["tools"]["run_custom_command"]["availableInNpm110"])

    def test_jlink_fork_fixture_extends_upstream_v0_8_0_cleanly(self) -> None:
        upstream = json.loads(JLINK_FIXTURE.read_text(encoding="utf-8"))
        fork = json.loads(JLINK_FORK_FIXTURE.read_text(encoding="utf-8"))

        self.assertEqual(fork["version"], "0.8.0-fwdbg.2")
        self.assertEqual(fork["upstreamBaseVersion"], "v0.8.0")
        self.assertEqual(fork["toolCount"], 49)
        self.assertEqual(len(fork["tools"]), 49)

        upstream_names = set(upstream["tools"].keys())
        fork_names = set(fork["tools"].keys())
        self.assertEqual(fork_names - upstream_names, {"gdb_short_halt_experiment"})
        self.assertEqual(upstream_names - fork_names, set())

        changed_params = sorted(
            name
            for name in upstream_names
            if sorted(upstream["tools"][name]["params"]) != sorted(fork["tools"][name]["params"])
        )
        self.assertEqual(changed_params, ["gdb_disconnect", "gdb_server_start", "gdb_server_stop"])
        self.assertEqual(
            sorted(fork["tools"]["gdb_server_start"]["params"]),
            ["logDir", "maxAttempts", "seggerLog"],
        )
        for exit_tool in ("gdb_disconnect", "gdb_server_stop"):
            self.assertEqual(
                sorted(fork["tools"][exit_tool]["params"]),
                ["authorizeReset", "exitPolicy", "resetHalt"],
            )
        self.assertEqual(
            sorted(fork["tools"]["gdb_short_halt_experiment"]["params"]),
            [
                "expectedDevice",
                "expectedInterface",
                "expectedSerialNumber",
                "expectedSpeedKHz",
                "goTimeoutMs",
                "haltBudgetMs",
                "inspectProfile",
                "logDir",
                "minReserveForCleanupMs",
                "port",
                "requireSerialNumber",
            ],
        )

    def test_public_docs_and_fixtures_sanitized_no_trailing_whitespace(self) -> None:
        files_to_check = [
            COMPAT_DOC,
            CASE_STUDY_DOC,
            JLINK_FIXTURE,
            JLINK_FORK_FIXTURE,
            SERIAL_FIXTURE,
            REPO_ROOT / "docs" / "verification-matrix.md",
            REPO_ROOT / "docs" / "installation.md",
            REPO_ROOT / "docs" / "usage.md",
            REPO_ROOT / "docs" / "safety.md",
            REPO_ROOT / "docs" / "troubleshooting.md",
            REPO_ROOT / "README.md",
            REPO_ROOT / "CHANGELOG.md",
            REPO_ROOT / "CONTRIBUTING.md",
            REPO_ROOT / "SECURITY.md",
            Path(__file__),
        ]
        for path in files_to_check:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                WINDOWS_DRIVE_RE.search(text),
                f"Found Windows drive path in {path.as_posix()}",
            )
            self.assertIsNone(
                TRAILING_WS_RE.search(text),
                f"Found trailing whitespace in {path.as_posix()}",
            )
            self.assertIsNone(
                re.search(r"Bearer\s+[A-Za-z0-9._-]{16,}", text),
                f"Potential bearer token leaked in {path.as_posix()}",
            )

        compat_text = COMPAT_DOC.read_text(encoding="utf-8")
        for token in (
            "v0.8.0",
            "0.8.0-fwdbg.2",
            "0.8.0-local.2-rc.1",
            "gdb_short_halt_experiment",
            "exitPolicy",
            "DEMCR",
            "inaccessible-by-default",
            "409 KEIL_TASK_BUSY",
        ):
            self.assertIn(token, compat_text)


if __name__ == "__main__":
    unittest.main()
