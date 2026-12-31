"""Static checks for firmware-debug-workflow Skill metadata, rules, portability, and dual-MCP contracts."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from test_gdb_skill_static import (
    HARDCODED_COM_PORT_RE,
    HARDCODED_LONG_SERIAL_RE,
    TRAILING_WS_RE,
    WINDOWS_DRIVE_RE,
    _parse_frontmatter,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ROOT = REPO_ROOT / "skills"
WORKFLOW_DIR = SKILLS_ROOT / "firmware-debug-workflow"
WORKFLOW_MD = WORKFLOW_DIR / "SKILL.md"
EVIDENCE_REF = WORKFLOW_DIR / "references" / "evidence-routing.md"
DOMAIN_REF = WORKFLOW_DIR / "references" / "domain-diagnostics.md"
JLINK_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_fork_v0_8_0.json"
SERIAL_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "serial_agent_mcp_tools.json"


class TestWorkflowSkillStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.skill_text = WORKFLOW_MD.read_text(encoding="utf-8")
        cls.evidence_text = EVIDENCE_REF.read_text(encoding="utf-8")
        cls.domain_text = DOMAIN_REF.read_text(encoding="utf-8")
        cls.jlink_tools = json.loads(JLINK_FIXTURE.read_text(encoding="utf-8"))["tools"]
        cls.serial_tools = json.loads(SERIAL_FIXTURE.read_text(encoding="utf-8"))["tools"]
        cls.all_workflow_docs = {
            "SKILL.md": cls.skill_text,
            "references/evidence-routing.md": cls.evidence_text,
            "references/domain-diagnostics.md": cls.domain_text,
        }

    def test_skill_frontmatter_uniqueness_and_peer_routing(self) -> None:
        fm, body = _parse_frontmatter(self.skill_text)
        self.assertEqual(fm.get("name"), "firmware-debug-workflow")
        desc = fm.get("description", "")
        for token in (
            "firmware-debug-gdb",
            "serialagent-skill",
            "embedded-debugging",
            "Serial Agent MCP",
            "J-Link MCP",
        ):
            self.assertIn(token, desc)

        self.assertIn("references/evidence-routing.md", body)
        self.assertIn("references/domain-diagnostics.md", body)
        self.assertTrue(EVIDENCE_REF.is_file())
        self.assertTrue(DOMAIN_REF.is_file())

        seen_names: list[str] = []
        for skill_md in sorted(SKILLS_ROOT.glob("*/SKILL.md")):
            parsed_fm, _ = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            name = parsed_fm.get("name", "")
            self.assertTrue(name)
            self.assertNotIn(name, ("embedded-debugging", "keil-mcp-debug", "serialagent-skill"))
            seen_names.append(name)
        self.assertEqual(sorted(seen_names), ["firmware-debug-gdb", "firmware-debug-workflow"])

    def test_no_hardcoded_legacy_dependencies_paths_or_trailing_whitespace(self) -> None:
        banned_in_workflow = (
            "STM32F4",
            "STM32F103",
            "DBGMCU",
            "openocd_halt.ps1",
            "Qoder",
            "AppData",
            "mcp-gdb",
            "st-link",
            "openocd",
            "keil-mcp-debug",
        )
        workflow_docs = list(WORKFLOW_DIR.rglob("*.md"))
        docs_and_tests = (
            workflow_docs
            + [
                REPO_ROOT / "README.md",
                REPO_ROOT / "CHANGELOG.md",
                REPO_ROOT / "docs" / "verification-matrix.md",
            ]
            + list((REPO_ROOT / "tests").glob("*.py"))
            + list((REPO_ROOT / "tests" / "fixtures").glob("*.json"))
        )
        for path in docs_and_tests:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                WINDOWS_DRIVE_RE.search(text),
                f"Found Windows drive path in {path.as_posix()}",
            )
            self.assertIsNone(
                TRAILING_WS_RE.search(text),
                f"Found trailing whitespace in {path.as_posix()}",
            )
        for path in workflow_docs:
            lowered = path.read_text(encoding="utf-8").lower()
            for banned in banned_in_workflow:
                self.assertNotIn(
                    banned.lower(),
                    lowered,
                    f"Forbidden legacy dependency {banned!r} found in {path.as_posix()}",
                )

    def test_workflow_methodology_and_gaps_preserved(self) -> None:
        combined = f"{self.skill_text}\n{self.evidence_text}\n{self.domain_text}"
        required_tokens = (
            "FIRMWARE_DEBUG_HOME",
            "INIT -> REPRODUCE -> COLLECT -> HYPOTHESIS -> LOCALIZE -> PATCH -> BUILD -> FLASH -> VERIFY -> DONE / ITERATE",
            "Physical -> Driver -> RTOS/Scheduler -> Application -> Protocol",
            "FreeRTOS",
            "HardFault",
            "CFSR",
            "PRECISERR",
            "IMPRECISERR",
            "INVSTATE",
            "UNDEFINSTR",
            "UNALIGNED",
            "DIVBYZERO",
            "D-Cache",
            "CYCCNT",
            "NDTR",
            "I2C",
            "SPI",
            "CAN",
            "USB",
            "Preserve Attach",
            "KEIL_TASK_BUSY",
            "5000 ms",
            "UNKNOWN",
            "allowedRanges",
            "protectedRanges",
            "代码层修复已完成，但尚未完成板端验证。",
            "[未真机验证]",
            "MCP Unsupported",
        )
        for token in required_tokens:
            self.assertIn(token, combined, f"Missing required workflow methodology concept: {token}")

    def test_cited_dual_mcp_tools_and_params_match_fixtures(self) -> None:
        known_tools = {**self.jlink_tools, **self.serial_tools}
        paren_call_re = re.compile(r"\b([a-z][a-z0-9_]+)\(([^()\n]*)\)")
        brace_call_re = re.compile(r"\b([a-z][a-z0-9_]+)\s*\{\s*([^{}\n]*)\s*\}")
        ignored = {"useGdb", "recover", "withPreflight", "clearDebugState", "disarmDebugState"}

        matched = 0
        for doc_name, text in self.all_workflow_docs.items():
            for match in paren_call_re.finditer(text):
                tool_name, raw_args = match.groups()
                if tool_name in ignored or tool_name not in known_tools:
                    continue
                matched += 1
                allowed = set(known_tools[tool_name]["params"])
                for kw in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|:)", raw_args):
                    param = kw.group(1)
                    self.assertIn(
                        param,
                        allowed,
                        f"{doc_name}: unknown param {param!r} for MCP tool {tool_name}",
                    )
            for match in brace_call_re.finditer(text):
                tool_name, raw_args = match.groups()
                if tool_name not in known_tools:
                    continue
                matched += 1
                allowed = set(known_tools[tool_name]["params"])
                if raw_args.strip():
                    for field_tok in raw_args.split(","):
                        param = field_tok.strip().rstrip("?").split(":")[0].strip()
                        if param:
                            self.assertIn(
                                param,
                                allowed,
                                f"{doc_name}: unknown brace field {param!r} for MCP tool {tool_name}",
                            )
        self.assertGreaterEqual(matched, 6)

    def test_workflow_fork_49_tool_sync_and_generic_portability_guards(self) -> None:
        combined = f"{self.skill_text}\n{self.evidence_text}\n{self.domain_text}"
        for token in (
            "0.8.0-fwdbg.2",
            "49",
            "gdb_short_halt_experiment",
            "leave-running",
            "authorizeReset",
            "TRCENA",
            "CYCCNTENA",
            "InitTarget()",
            "monotonic",
            "user-owned",
            "agent-temporary",
            "CONFIRMED",
            "HIGH_CONFIDENCE",
            "SUSPECTED",
        ):
            self.assertIn(token, combined, f"Missing workflow synced concept: {token}")

        for doc_name, text in self.all_workflow_docs.items():
            self.assertIsNone(
                HARDCODED_COM_PORT_RE.search(text),
                f"Hardcoded COM port found in generic workflow Skill {doc_name}",
            )
            no_hex = re.sub(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{32,}\b", "", text)
            self.assertIsNone(
                HARDCODED_LONG_SERIAL_RE.search(no_hex),
                f"Hardcoded numeric serial found in generic workflow Skill {doc_name}",
            )


if __name__ == "__main__":
    unittest.main()
