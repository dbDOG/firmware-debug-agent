"""Static tests for firmware-debug-gdb Skill structure, rules, portability, and MCP schema alignment."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "firmware-debug-gdb"
SKILL_MD = SKILL_DIR / "SKILL.md"
GDB_SESSION_REF = SKILL_DIR / "references" / "gdb-session.md"
TOOL_CAP_REF = SKILL_DIR / "references" / "tool-capabilities.md"
TOOLS_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_fork_v0_8_0.json"

WINDOWS_DRIVE_RE = re.compile(r"\b[A-Za-z]:\\")
TRAILING_WS_RE = re.compile(r"[ \t]+$", re.MULTILINE)
HARDCODED_COM_PORT_RE = re.compile(r"\bCOM\d+\b")
HARDCODED_LONG_SERIAL_RE = re.compile(r"\b\d{8,}\b")


def _parse_frontmatter(markdown_text: str) -> tuple[dict[str, str], str]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", markdown_text, re.DOTALL)
    if not match:
        raise AssertionError("SKILL.md is missing valid YAML frontmatter delimited by ---")
    raw_yaml, body = match.groups()
    parsed: dict[str, str] = {}
    current_key: str | None = None
    for line in raw_yaml.splitlines():
        if re.match(r"^[A-Za-z0-9_-]+:\s*", line):
            key, val = line.split(":", 1)
            current_key = key.strip()
            clean = val.strip()
            parsed[current_key] = "" if clean in (">-", "|") else clean
        elif current_key and (line.startswith("  ") or line.startswith("\t")):
            parsed[current_key] = f"{parsed[current_key]} {line.strip()}".strip()
    return parsed, body


class TestGdbSkillStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.skill_text = SKILL_MD.read_text(encoding="utf-8")
        cls.session_text = GDB_SESSION_REF.read_text(encoding="utf-8")
        cls.cap_text = TOOL_CAP_REF.read_text(encoding="utf-8")
        cls.tools_data = json.loads(TOOLS_FIXTURE.read_text(encoding="utf-8"))
        cls.all_skill_docs = {
            "SKILL.md": cls.skill_text,
            "references/gdb-session.md": cls.session_text,
            "references/tool-capabilities.md": cls.cap_text,
        }

    def test_skill_frontmatter_and_references(self) -> None:
        fm, body = _parse_frontmatter(self.skill_text)
        self.assertEqual(fm.get("name"), "firmware-debug-gdb")
        desc = fm.get("description", "")
        for token in ("Probe Test", "Preserve Attach", "Launch", "firmware-debug-workflow", "J-Link MCP"):
            self.assertIn(token, desc)
        self.assertIn("references/gdb-session.md", body)
        self.assertIn("references/tool-capabilities.md", body)
        self.assertTrue(GDB_SESSION_REF.is_file())
        self.assertTrue(TOOL_CAP_REF.is_file())

    def test_no_hardcoded_legacy_mcus_paths_or_trailing_whitespace(self) -> None:
        banned_everywhere_in_deliverables = (
            "STM32F4",
            "STM32F103",
            "DBGMCU",
            "openocd_halt.ps1",
            "Qoder",
            "AppData",
            "mcp-gdb",
            "st-link",
            "keil-mcp-debug",
        )
        skill_docs = list(SKILL_DIR.rglob("*.md"))
        code_and_config_files = list((REPO_ROOT / "config").glob("*.json")) + list(
            (REPO_ROOT / "scripts").glob("*.py")
        )
        all_checked_files = skill_docs + code_and_config_files + [REPO_ROOT / "AGENTS.md"]
        for path in all_checked_files:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                WINDOWS_DRIVE_RE.search(text),
                f"Found Windows drive path in {path.as_posix()}",
            )
            self.assertIsNone(
                TRAILING_WS_RE.search(text),
                f"Found trailing whitespace in {path.as_posix()}",
            )
        for path in skill_docs + code_and_config_files:
            text = path.read_text(encoding="utf-8")
            for banned in banned_everywhere_in_deliverables:
                self.assertNotIn(
                    banned.lower(),
                    text.lower(),
                    f"Forbidden legacy token {banned!r} found in {path.as_posix()}",
                )
        for path in skill_docs:
            self.assertNotIn(
                "openocd",
                path.read_text(encoding="utf-8").lower(),
                f"Legacy OpenOCD instruction found in {path.as_posix()}",
            )

    def test_core_debugging_methodology_preserved(self) -> None:
        combined = f"{self.skill_text}\n{self.session_text}\n{self.cap_text}"
        required_concepts = (
            "FIRMWARE_DEBUG_HOME",
            "Probe Test",
            "Preserve Attach",
            "Launch",
            "PRECHECK",
            "CONNECT",
            "CAPTURE",
            "DEBUG",
            "VERIFY",
            "TEARDOWN",
            "MISSING_GDB",
            ".debug_info",
            ".debug_line",
            "*stopped",
            "targetRunning",
            "withPreflight",
            "recover()",
            "clearDebugState()",
            "VTOR",
            "Thumb",
            "addr & ~1",
            "FPB",
            "UNKNOWN",
            "exitPolicy",
            "leave-halted",
            "resume-with-approval",
            "restore",
            "[未真机验证]",
        )
        for item in required_concepts:
            self.assertIn(item, combined, f"Missing required methodology concept: {item}")

    def test_all_cited_jlink_mcp_tools_and_params_match_fixture(self) -> None:
        known_tools: dict[str, dict[str, list[str]]] = self.tools_data["tools"]
        call_re = re.compile(r"\b([a-z][a-z0-9_]+)\(([^()\n]*)\)")
        ignored_calls = {
            "useGdb",
            "recover",
            "withPreflight",
            "clearDebugState",
            "disarmDebugState",
            "interrupt",
            "kill",
            "probe.halt",
            "auto-if-single",
        }

        found_mcp_calls = 0
        for doc_name, text in self.all_skill_docs.items():
            for match in call_re.finditer(text):
                tool_name, raw_args = match.groups()
                if tool_name in ignored_calls:
                    continue
                if tool_name in known_tools:
                    found_mcp_calls += 1
                    allowed_params = set(known_tools[tool_name]["params"])
                    for kw in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|:)", raw_args):
                        param = kw.group(1)
                        self.assertIn(
                            param,
                            allowed_params,
                            f"{doc_name}: unknown parameter {param!r} for MCP tool {tool_name}",
                        )
        self.assertGreater(found_mcp_calls, 10)

        table_tool_re = re.compile(r"^\|\s*`([a-z][a-z0-9_]+)`\s*\|", re.MULTILINE)
        for match in table_tool_re.finditer(self.cap_text):
            tool_name = match.group(1)
            self.assertIn(tool_name, known_tools, f"Unknown tool documented in capabilities table: {tool_name}")

    def test_fork_49_tool_sync_and_generic_portability_guards(self) -> None:
        combined = f"{self.skill_text}\n{self.session_text}\n{self.cap_text}"
        for token in (
            "0.8.0-fwdbg.2",
            "49",
            "gdb_short_halt_experiment",
            "leave-running",
            "authorizeReset",
            "DisconnectHandoff",
            "disarmDebugState()",
            "VC_CORERESET",
            "TRCENA",
            "CYCCNTENA",
            "InitTarget()",
            "preAttachRaw",
            "inaccessible-by-default",
            "PARTIALLY_VERIFIED",
            "CONFIRMED",
            "HIGH_CONFIDENCE",
            "SUSPECTED",
        ):
            self.assertIn(token, combined, f"Missing 49-tool synced concept: {token}")
        self.assertNotIn("-NoGui 1", combined)

        # Generic portability checks (no hardcoded COM ports, probe serial numbers, or Windows drive literals)
        for doc_name, text in self.all_skill_docs.items():
            self.assertIsNone(
                HARDCODED_COM_PORT_RE.search(text),
                f"Hardcoded COM port found in generic Skill {doc_name}",
            )
            # Exclude 40-char git commit SHAs / hex constants by stripping 0x... and long hex strings first
            no_hex = re.sub(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{32,}\b", "", text)
            self.assertIsNone(
                HARDCODED_LONG_SERIAL_RE.search(no_hex),
                f"Hardcoded numeric serial found in generic Skill {doc_name}",
            )


if __name__ == "__main__":
    unittest.main()
