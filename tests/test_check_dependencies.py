#!/usr/bin/env python3
"""Deterministic zero-hardware unit tests for config/dependencies.json & scripts/check_dependencies.py."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_dependencies  # noqa: E402
import package_skills  # noqa: E402

WINDOWS_DRIVE_RE = re.compile(r"\b[A-Za-z]:" + r"\\")
TRAILING_WS_RE = re.compile(r"[ \t]+$", re.MULTILINE)
JLINK_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jlink_mcp_tools_fork_v0_8_0.json"
SERIAL_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "serial_agent_mcp_tools.json"
MANIFEST_PATH = REPO_ROOT / "config" / "dependencies.json"


def _make_fake_cli_script(directory: Path, name: str, output_line: str) -> Path:
    """Create a cross-platform fake executable or wrapper script for version probes."""
    if os.name == "nt":
        path = directory / f"{name}.cmd"
        path.write_text(f"@echo off\r\necho {output_line}\r\n", encoding="utf-8")
        return path
    path = directory / name
    path.write_text(f"#!/bin/sh\necho '{output_line}'\n", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _write_fake_jlink_repo(base: Path, *, version: str = "0.8.0-fwdbg.2") -> Path:
    repo = base / "jlink-mcp"
    (repo / "out" / "mcp").mkdir(parents=True, exist_ok=True)
    (repo / "package.json").write_text(json.dumps({"name": "jlink-mcp", "version": version}), encoding="utf-8")
    entry = repo / "out" / "mcp" / "standalone.js"
    entry.write_text("// synthetic jlink-mcp entrypoint\n", encoding="utf-8")
    return repo


def _write_fake_serial_repo(
    base: Path,
    *,
    version: str = "1.1.0",
    include_custom_cmd: bool = True,
    stub_only: bool = False,
) -> tuple[Path, Path]:
    repo = base / "Serial-Agent"
    dist = repo / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    (repo / "package.json").write_text(json.dumps({"name": "@ranceowo/serial-agent-mcp", "version": version}), encoding="utf-8")
    if stub_only:
        stub = dist / "index.js"
        stub.write_text("// 61 byte stub simulating empty exit from broken index.js\n", encoding="utf-8")
        return repo, stub
    entry = dist / f"serial-agent-mcp-{version}.js"
    body = "// synthetic serial-agent-mcp bundle (>256 bytes so it is not flagged as a 61 B stub)\n"
    body += "// " + ("x" * 260) + "\n"
    if include_custom_cmd:
        body += "const tool = 'run_custom_command';\n"
    else:
        body += "const tool = 'get_serial_status';\n"
    entry.write_text(body, encoding="utf-8")
    return repo, entry


def _write_fake_vscode_ext_dir(base: Path, *, ext_version: str = "1.2.1") -> Path:
    ext_root = base / "vscode_extensions"
    ext_dir = ext_root / f"ranceowo.serialagent-vscode-{ext_version}"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "package.json").write_text(
        json.dumps({"name": "serialagent-vscode", "publisher": "ranceowo", "version": ext_version}),
        encoding="utf-8",
    )
    (ext_root / "extensions.json").write_text(
        json.dumps([
            {
                "identifier": {"id": "ranceowo.serialagent-vscode"},
                "version": ext_version,
                "location": {"fsPath": str(ext_dir)},
            }
        ]),
        encoding="utf-8",
    )
    return ext_root


def _write_mock_mcp_py(
    path: Path,
    *,
    server_name: str,
    version: str,
    tools: list[dict[str, Any]],
    mode: str = "normal",
) -> Path:
    payload = json.dumps({"name": server_name, "version": version, "tools": tools})
    code = textwrap.dedent(
        f"""\
        import json, sys, time
        MODE = {mode!r}
        PAYLOAD = json.loads({payload!r})
        if MODE == "crash":
            sys.stderr.write("fatal mock init failure\\n")
            sys.stderr.flush()
            sys.exit(1)
        if MODE == "hang":
            time.sleep(30)
            sys.exit(0)
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("id") == 1 and msg.get("method") == "initialize":
                resp = {{
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {{
                        "protocolVersion": "2024-11-05",
                        "capabilities": {{}},
                        "serverInfo": {{"name": PAYLOAD["name"], "version": PAYLOAD["version"]}},
                    }},
                }}
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
            elif msg.get("id") == 2 and msg.get("method") == "tools/list":
                resp = {{"jsonrpc": "2.0", "id": 2, "result": {{"tools": PAYLOAD["tools"]}}}}
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
        """
    )
    path.write_text(code, encoding="utf-8")
    return path


def _build_jlink_tools_list() -> list[dict[str, Any]]:
    fixture = json.loads(JLINK_FIXTURE.read_text(encoding="utf-8"))
    tools: list[dict[str, Any]] = []
    for name, info in fixture["tools"].items():
        props: dict[str, Any] = {}
        req: list[str] = []
        for pname in info.get("params", []):
            if pname in ("maxAttempts", "port", "haltBudgetMs", "goTimeoutMs", "minReserveForCleanupMs", "count", "limit", "length", "lines", "timeout", "rttLines"):
                props[pname] = {"type": "number"}
            elif pname in ("seggerLog", "authorizeReset", "resetHalt", "flash", "halt", "full", "oldest", "requireSerialNumber"):
                props[pname] = {"type": "boolean"}
                if name == "gdb_load" and pname == "flash":
                    props[pname]["default"] = False
                if pname == "authorizeReset":
                    props[pname]["default"] = False
            elif pname == "exitPolicy":
                props[pname] = {"type": "string", "enum": ["leave-halted", "leave-running", "reset"], "default": "leave-halted"}
            elif pname == "inspectProfile":
                props[pname] = {"type": "string", "enum": ["none", "minimal-core"], "default": "none"}
            else:
                props[pname] = {"type": "string"}
        if name == "gdb_load":
            req = ["elfFile"]
        tools.append({"name": name, "inputSchema": {"type": "object", "properties": props, "required": req}})
    return tools


def _build_serial_tools_list(*, include_custom_cmd: bool = True) -> list[dict[str, Any]]:
    fixture = json.loads(SERIAL_FIXTURE.read_text(encoding="utf-8"))
    tools: list[dict[str, Any]] = []
    for name, info in fixture["tools"].items():
        if name == "run_custom_command" and not include_custom_cmd:
            continue
        props: dict[str, Any] = {}
        for pname in info.get("params", []):
            if pname in ("baudRate", "dataBits", "stopBits", "lines", "timeout"):
                props[pname] = {"type": "number"}
            elif pname in ("hexMode", "scanBuffer"):
                props[pname] = {"type": "boolean"}
            else:
                props[pname] = {"type": "string"}
        tools.append({"name": name, "inputSchema": {"type": "object", "properties": props, "required": []}})
    return tools


def _write_synthetic_standard_tools(base: Path, *, with_keil: bool = True) -> dict[str, Path]:
    bin_dir = base / "bin"
    jlink_dir = base / "JLink_V894"
    bin_dir.mkdir(parents=True, exist_ok=True)
    jlink_dir.mkdir(parents=True, exist_ok=True)
    node_exe = _make_fake_cli_script(bin_dir, "node", "v22.11.0")
    npm_exe = _make_fake_cli_script(bin_dir, "npm", "10.9.0")
    gdb_exe = _make_fake_cli_script(bin_dir, "arm-none-eabi-gdb", "GNU gdb (Arm GNU Toolchain 14.3.Rel1) 15.2")
    jlink_srv = jlink_dir / ("JLinkGDBServerCL.exe" if os.name == "nt" else "JLinkGDBServerCL")
    jlink_srv.write_text("mock", encoding="utf-8")
    keil_exe = bin_dir / ("UV4.exe" if os.name == "nt" else "UV4")
    if with_keil:
        keil_exe.write_text("mock", encoding="utf-8")
    jlink_repo = _write_fake_jlink_repo(base)
    return {
        "node": node_exe,
        "npm": npm_exe,
        "gdb": gdb_exe,
        "jlink_dir": jlink_dir,
        "keil": keil_exe,
        "jlink_repo": jlink_repo,
    }


def _find_comp(report: dict[str, Any], comp_id: str) -> dict[str, Any]:
    for item in report["components"]:
        if item["componentId"] == comp_id:
            return item
    raise AssertionError(f"Component {comp_id!r} missing from report")


class TestCheckDependencies(unittest.TestCase):
    def test_manifest_and_script_static_hygiene(self) -> None:
        for path in (MANIFEST_PATH, SCRIPTS_DIR / "check_dependencies.py", Path(__file__)):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(text), f"Drive leak in {path.name}")
            self.assertIsNone(TRAILING_WS_RE.search(text), f"Trailing whitespace in {path.name}")
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data["schemaVersion"], 1)
        self.assertEqual(data["checkedAt"], "2026-12-31")
        for comp in data["components"]:
            self.assertNotIn("installedVersion", comp)

    def test_standard_complete_synthetic_environment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            skills_dir = base / "skills"
            for name in ("firmware-debug-workflow", "firmware-debug-gdb"):
                (skills_dir / name).mkdir(parents=True)
                (skills_dir / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                skills_dirs=[skills_dir],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["overallStatus"], "PASS")
            self.assertNotIn("vscode", [c["componentId"] for c in rep["components"]])
            self.assertNotIn("serial-agent-mcp", [c["componentId"] for c in rep["components"]])

    def test_full_complete_synthetic_environment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            code_exe = _make_fake_cli_script(base / "bin", "code", "1.96.0")
            _, serial_entry = _write_fake_serial_repo(base, include_custom_cmd=True)
            ext_dir = _write_fake_vscode_ext_dir(base, ext_version="1.2.1")
            bridge_file = base / "bridge.json"
            bridge_file.write_text(json.dumps({"port": 45678, "token": "syn-tok-value-99"}), encoding="utf-8")
            skills_dir = base / "skills"
            for name in ("firmware-debug-workflow", "firmware-debug-gdb"):
                (skills_dir / name).mkdir(parents=True)
                (skills_dir / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

            code, rep = check_dependencies.run_dependency_check(
                profile="full",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_dir,
                serial_agent_mcp_path=serial_entry,
                bridge_file=bridge_file,
                skills_dirs=[skills_dir],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["overallStatus"], "PASS")
            self.assertEqual(_find_comp(rep, "serial-agent-mcp")["status"], "PASS")
            self.assertEqual(_find_comp(rep, "serial-agent-vscode-ext")["status"], "PASS")
            self.assertEqual(_find_comp(rep, "serial-agent-bridge")["status"], "PASS")

    def test_missing_required_component(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=base / "does-not-exist-gdb",
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 2)
            self.assertEqual(rep["overallStatus"], "MISSING")
            gdb_item = _find_comp(rep, "arm-gnu-gdb")
            self.assertEqual(gdb_item["status"], "MISSING")
            self.assertEqual(gdb_item["reasonCode"], "MISSING_GDB")
            self.assertIn("developer.arm.com", gdb_item["downloadUrl"])
            self.assertTrue(gdb_item["remediation"])

    def test_missing_optional_component_does_not_fail_profile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=False)
            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=None,
                jlink_mcp_path=t["jlink_repo"],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["overallStatus"], "PASS")
            keil = _find_comp(rep, "keil-uv4")
            self.assertFalse(keil["required"])
            self.assertEqual(keil["requirementLevel"], "optional")
            self.assertEqual(keil["status"], "NOT_INSTALLED")
            self.assertIn("OPTIONAL / NOT_INSTALLED", check_dependencies._render_human_report(rep))

            # Explicit broken configured path still surfaces PARTIAL anomaly
            c_bad, r_bad = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=base / "missing-uv4",
                jlink_mcp_path=t["jlink_repo"],
                allow_system_discovery=False,
            )
            self.assertEqual(c_bad, 0)
            self.assertEqual(r_bad["overallStatus"], "PARTIAL")
            self.assertEqual(_find_comp(r_bad, "keil-uv4")["reasonCode"], "OPTIONAL_CONFIG_MISMATCH")

    def test_absent_upstream_duplicate_skills_is_normal_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            empty_skills = base / "only_self_skills"
            for name in ("firmware-debug-workflow", "firmware-debug-gdb"):
                (empty_skills / name).mkdir(parents=True)
                (empty_skills / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                skills_dirs=[empty_skills],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0)
            sc = _find_comp(rep, "upstream-skill-conflicts")
            self.assertEqual(sc["status"], "PASS")
            self.assertEqual(sc["reasonCode"], "NOT_INSTALLED_NORMAL")

    def test_serial_agent_13_tool_vs_14_tool_and_stub_and_ext_coupling(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            code_exe = _make_fake_cli_script(base / "bin", "code", "1.96.0")
            bridge = base / "bridge.json"
            bridge.write_text(json.dumps({"port": 12345, "token": "mock-token-abc"}), encoding="utf-8")
            ext_ok = _write_fake_vscode_ext_dir(base / "ext_ok", ext_version="1.2.1")
            ext_old = _write_fake_vscode_ext_dir(base / "ext_old", ext_version="1.1.12")

            mock_13 = _write_mock_mcp_py(
                base / "mock_serial_13.py",
                server_name="serial-agent",
                version="1.1.0",
                tools=_build_serial_tools_list(include_custom_cmd=False),
            )
            c13, r13 = check_dependencies.run_dependency_check(
                profile="full",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=mock_13,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            self.assertEqual(_find_comp(r13, "serial-agent-mcp")["status"], "UNVERIFIED_VERSION")
            self.assertEqual(_find_comp(r13, "serial-agent-mcp")["reasonCode"], "SERIAL_AGENT_13_TOOL_CANDIDATE")
            self.assertNotEqual(c13, 0)

            mock_14 = _write_mock_mcp_py(
                base / "mock_serial_14.py",
                server_name="serial-agent",
                version="1.1.0",
                tools=_build_serial_tools_list(include_custom_cmd=True),
            )
            mock_jl = _write_mock_mcp_py(
                base / "mock_jlink.py",
                server_name="jlink-mcp",
                version="0.8.0-fwdbg.2",
                tools=_build_jlink_tools_list(),
            )
            c14, r14 = check_dependencies.run_dependency_check(
                profile="full",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=mock_jl,
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=mock_14,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            self.assertEqual(c14, 0, msg=r14)
            self.assertEqual(_find_comp(r14, "serial-agent-mcp")["status"], "PASS")
            self.assertEqual(_find_comp(r14, "serial-agent-mcp")["verificationLayer"], "B_RUNTIME_CONTRACT")

            # 14-tool MCP coupled with extension 1.1.12 -> INCOMPATIBLE
            c_old, r_old = check_dependencies.run_dependency_check(
                profile="full",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=mock_jl,
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_old,
                serial_agent_mcp_path=mock_14,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            self.assertEqual(c_old, 2)
            self.assertEqual(_find_comp(r_old, "serial-agent-mcp")["reasonCode"], "SERIAL_AGENT_EXT_COUPLING_MISMATCH")

            # dist/index.js 61 B stub -> INCOMPATIBLE
            _, stub_entry = _write_fake_serial_repo(base / "stub_repo", stub_only=True)
            c_stub, r_stub = check_dependencies.run_dependency_check(
                profile="full",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=stub_entry,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            self.assertEqual(c_stub, 2)
            self.assertEqual(_find_comp(r_stub, "serial-agent-mcp")["reasonCode"], "BROKEN_STUB_ENTRYPOINT")

    def test_same_version_different_contract_and_unknown_version_matching_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            tools_48 = [x for x in _build_jlink_tools_list() if x["name"] != "gdb_short_halt_experiment"]
            bad_same_ver = _write_mock_mcp_py(
                base / "bad_same.py",
                server_name="jlink-mcp",
                version="0.8.0-fwdbg.2",
                tools=tools_48,
            )
            c1, r1 = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=bad_same_ver,
                allow_system_discovery=False,
            )
            self.assertEqual(c1, 2)
            self.assertEqual(_find_comp(r1, "jlink-mcp-fork")["status"], "INCOMPATIBLE")

            unknown_ver = _write_mock_mcp_py(
                base / "unknown_ver.py",
                server_name="jlink-mcp",
                version="0.9.0-custom",
                tools=_build_jlink_tools_list(),
            )
            c2, r2 = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=unknown_ver,
                allow_system_discovery=False,
            )
            self.assertEqual(c2, 1)
            jl = _find_comp(r2, "jlink-mcp-fork")
            self.assertEqual(jl["status"], "UNVERIFIED_VERSION")
            self.assertIn("Layer C", jl["reason"])

    def test_upstream_extra_compatible_tools_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            tools_plus = _build_jlink_tools_list() + [
                {"name": "future_read_only_stat", "inputSchema": {"type": "object", "properties": {}}},
                {"name": "future_diag_info", "inputSchema": {"type": "object", "properties": {}}},
            ]
            mock_plus = _write_mock_mcp_py(
                base / "plus.py",
                server_name="jlink-mcp",
                version="0.8.0-fwdbg.2",
                tools=tools_plus,
            )
            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=mock_plus,
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0, msg=rep)
            jl = _find_comp(rep, "jlink-mcp-fork")
            self.assertEqual(jl["status"], "PASS")
            self.assertEqual(sorted(jl["evidence"]["extraTools"]), ["future_diag_info", "future_read_only_stat"])

    def test_required_parameter_change_and_enum_type_drift_detected(self) -> None:
        manifest, _ = check_dependencies.load_manifest(MANIFEST_PATH)
        jl_comp = next(c for c in manifest["components"] if c["componentId"] == "jlink-mcp-fork")
        fixture = json.loads(JLINK_FIXTURE.read_text(encoding="utf-8"))

        # 1. Added unexpected required param on gdb_connect
        tools_req = _build_jlink_tools_list()
        for t in tools_req:
            if t["name"] == "gdb_connect":
                t["inputSchema"]["required"] = ["unexpectedFlag"]
        res_req = check_dependencies.evaluate_mcp_contract(
            jl_comp, runtime_version="0.8.0-fwdbg.2", observed_tools=tools_req, fixture_data=fixture
        )
        self.assertEqual(res_req["status"], "INCOMPATIBLE")
        self.assertEqual(res_req["reasonCode"], "BREAKING_REQUIRED_PARAMS")

        # 2. Removed 'leave-running' from exitPolicy enum
        tools_enum = _build_jlink_tools_list()
        for t in tools_enum:
            if t["name"] == "gdb_disconnect":
                t["inputSchema"]["properties"]["exitPolicy"]["enum"] = ["leave-halted", "reset"]
        res_enum = check_dependencies.evaluate_mcp_contract(
            jl_comp, runtime_version="0.8.0-fwdbg.2", observed_tools=tools_enum, fixture_data=fixture
        )
        self.assertEqual(res_enum["status"], "INCOMPATIBLE")
        self.assertEqual(res_enum["reasonCode"], "SCHEMA_TYPE_OR_ENUM_DRIFT")

        # 3. Changed maxAttempts type
        tools_type = _build_jlink_tools_list()
        for t in tools_type:
            if t["name"] == "gdb_server_start":
                t["inputSchema"]["properties"]["maxAttempts"]["type"] = "string"
        res_type = check_dependencies.evaluate_mcp_contract(
            jl_comp, runtime_version="0.8.0-fwdbg.2", observed_tools=tools_type, fixture_data=fixture
        )
        self.assertEqual(res_type["status"], "INCOMPATIBLE")
        self.assertEqual(res_type["reasonCode"], "SCHEMA_TYPE_OR_ENUM_DRIFT")

        # 4. Unsafe default gdb_load.flash=true
        tools_def = _build_jlink_tools_list()
        for t in tools_def:
            if t["name"] == "gdb_load":
                t["inputSchema"]["properties"]["flash"]["default"] = True
        res_def = check_dependencies.evaluate_mcp_contract(
            jl_comp, runtime_version="0.8.0-fwdbg.2", observed_tools=tools_def, fixture_data=fixture
        )
        self.assertEqual(res_def["status"], "INCOMPATIBLE")
        self.assertEqual(res_def["reasonCode"], "UNSAFE_DEFAULT_DRIFT")

    def test_untrusted_mcp_launch_command_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            marker = base / "should_not_exist.txt"
            mcp_cfg = base / "mcp.json"
            mcp_cfg.write_text(
                json.dumps({
                    "mcpServers": {
                        "jlink-mcp": {
                            "command": "npx",
                            "args": ["-y", "jlink-mcp"],
                        }
                    }
                }),
                encoding="utf-8",
            )
            code, rep = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                mcp_config=mcp_cfg,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                allow_system_discovery=False,
            )
            self.assertEqual(code, 2)
            jl = _find_comp(rep, "jlink-mcp-fork")
            self.assertEqual(jl["status"], "INCOMPATIBLE")
            self.assertEqual(jl["reasonCode"], "UNTRUSTED_MCP_COMMAND")
            self.assertFalse(marker.exists())

            # Unlisted trust entry with cmd.exe also rejected before execution
            untrusted_cfg = base / "mcp_untrusted.json"
            untrusted_cfg.write_text(
                json.dumps({
                    "mcpServers": {
                        "jlink-mcp": {
                            "command": "node",
                            "args": [str(t["jlink_repo"] / "out" / "mcp" / "standalone.js")],
                        }
                    }
                }),
                encoding="utf-8",
            )
            c2, r2 = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                mcp_config=untrusted_cfg,
                trusted_mcp_entries=[],
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                allow_system_discovery=False,
            )
            self.assertEqual(c2, 2)
            self.assertEqual(_find_comp(r2, "jlink-mcp-fork")["reasonCode"], "UNTRUSTED_MCP_COMMAND")

    def test_mcp_probe_timeout_and_abnormal_exit_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            hang_py = _write_mock_mcp_py(
                base / "hang.py",
                server_name="jlink-mcp",
                version="0.8.0-fwdbg.2",
                tools=[],
                mode="hang",
            )
            t0 = time.monotonic()
            c_to, r_to = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                allow_python_mock=True,
                probe_timeout=0.3,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=hang_py,
                allow_system_discovery=False,
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 5.0)
            self.assertEqual(c_to, 3)
            jl_to = _find_comp(r_to, "jlink-mcp-fork")
            self.assertEqual(jl_to["reasonCode"], "MCP_PROBE_TIMEOUT")
            self.assertTrue(jl_to["evidence"]["terminated"])

            crash_py = _write_mock_mcp_py(
                base / "crash.py",
                server_name="jlink-mcp",
                version="0.8.0-fwdbg.2",
                tools=[],
                mode="crash",
            )
            c_cr, r_cr = check_dependencies.run_dependency_check(
                profile="standard",
                runtime_probe=True,
                allow_python_mock=True,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=crash_py,
                allow_system_discovery=False,
            )
            self.assertEqual(c_cr, 2)
            self.assertEqual(_find_comp(r_cr, "jlink-mcp-fork")["reasonCode"], "MCP_PROBE_EXITED_WITHOUT_CONTRACT")

    def test_bridge_missing_stale_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            code_exe = _make_fake_cli_script(base / "bin", "code", "1.96.0")
            _, serial_entry = _write_fake_serial_repo(base, include_custom_cmd=True)
            ext_ok = _write_fake_vscode_ext_dir(base, ext_version="1.2.1")

            common = dict(
                profile="full",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=serial_entry,
                allow_system_discovery=False,
            )
            c_miss, r_miss = check_dependencies.run_dependency_check(bridge_file=base / "no-bridge.json", **common)
            self.assertEqual(c_miss, 2)
            self.assertEqual(_find_comp(r_miss, "serial-agent-bridge")["status"], "MISSING")

            stale = base / "stale_bridge.json"
            stale.write_text(json.dumps({"port": 41234, "token": "old-secret-token-77"}), encoding="utf-8")
            old_ts = time.time() - (48 * 3600)
            os.utime(stale, (old_ts, old_ts))
            c_st, r_st = check_dependencies.run_dependency_check(bridge_file=stale, bridge_max_age_hours=24.0, **common)
            self.assertEqual(c_st, 0)
            self.assertEqual(_find_comp(r_st, "serial-agent-bridge")["status"], "PARTIAL")
            self.assertEqual(_find_comp(r_st, "serial-agent-bridge")["reasonCode"], "BRIDGE_STALE")

            corrupt = base / "corrupt_bridge.json"
            corrupt.write_text("{not-valid-json", encoding="utf-8")
            c_bad, r_bad = check_dependencies.run_dependency_check(bridge_file=corrupt, **common)
            self.assertEqual(c_bad, 2)
            self.assertEqual(_find_comp(r_bad, "serial-agent-bridge")["status"], "INCOMPATIBLE")

    def test_secret_and_bridge_token_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            code_exe = _make_fake_cli_script(base / "bin", "code", "1.96.0")
            _, serial_entry = _write_fake_serial_repo(base, include_custom_cmd=True)
            ext_ok = _write_fake_vscode_ext_dir(base, ext_version="1.2.1")
            fake_tok = "TOP_SECRET_BRIDGE_TOKEN_XYZ_9876"
            fake_bearer = "Bea" + "rer " + "UNIT_TEST_SECRET_1234567890"
            bridge = base / "bridge.json"
            bridge.write_text(json.dumps({"port": 49999, "token": fake_tok}), encoding="utf-8")
            mcp_cfg = base / "mcp.json"
            mcp_cfg.write_text(
                json.dumps({
                    "mcpServers": {
                        "jlink-mcp": {
                            "command": "node",
                            "args": [str(t["jlink_repo"] / "out" / "mcp" / "standalone.js")],
                            "env": {"API_TOKEN": fake_bearer},
                        }
                    }
                }),
                encoding="utf-8",
            )
            _, rep = check_dependencies.run_dependency_check(
                profile="full",
                mcp_config=mcp_cfg,
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=serial_entry,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            json_text = json.dumps(rep, ensure_ascii=False)
            human_text = check_dependencies._render_human_report(rep)
            for rendered in (json_text, human_text):
                self.assertNotIn(fake_tok, rendered)
                self.assertNotIn("UNIT_TEST_SECRET_1234567890", rendered)

    def test_chinese_and_space_directory_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "测试 目录 中文" / "工位 配置 01"
            t = _write_synthetic_standard_tools(base, with_keil=True)
            bridge = base / "串口 桥接" / "bridge.json"
            bridge.parent.mkdir(parents=True, exist_ok=True)
            bridge.write_text(json.dumps({"port": 42000, "token": "cn-space-tok-12"}), encoding="utf-8")
            code_exe = _make_fake_cli_script(base / "bin", "code", "1.96.0")
            _, serial_entry = _write_fake_serial_repo(base, include_custom_cmd=True)
            ext_ok = _write_fake_vscode_ext_dir(base, ext_version="1.2.1")

            code, rep = check_dependencies.run_dependency_check(
                profile="full",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                vscode_cli_path=code_exe,
                vscode_ext_dir=ext_ok,
                serial_agent_mcp_path=serial_entry,
                bridge_file=bridge,
                allow_system_discovery=False,
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["overallStatus"], "PASS")

    def test_skill_conflict_grading_and_local_modification_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            t = _write_synthetic_standard_tools(base, with_keil=True)
            sdir = base / "skills"
            for name in ("firmware-debug-workflow", "firmware-debug-gdb", "embedded-debugging"):
                (sdir / name).mkdir(parents=True)
                (sdir / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

            # 1. Co-located without exclusion config -> confirmed_conflict (CONFLICT, rc=2)
            c1, r1 = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                skills_dirs=[sdir],
                allow_system_discovery=False,
            )
            self.assertEqual(c1, 2)
            f1 = _find_comp(r1, "upstream-skill-conflicts")["evidence"]["findings"][0]
            self.assertEqual(f1["classification"], "confirmed_conflict")

            # 2. Excluded via skills.json include_only -> present_only_excluded (PASS, rc=0)
            scfg = base / "skills.json"
            scfg.write_text(
                json.dumps({"entries": [{"path": str(sdir), "include_only": ["firmware-debug-workflow", "firmware-debug-gdb"]}]}),
                encoding="utf-8",
            )
            c2, r2 = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                skills_dirs=[sdir],
                skills_configs=[scfg],
                allow_system_discovery=False,
            )
            self.assertEqual(c2, 0, msg=r2)
            f2 = _find_comp(r2, "upstream-skill-conflicts")["evidence"]["findings"][0]
            self.assertEqual(f2["classification"], "present_only_excluded")

            # 3. Separate third-party dir without exclusion config -> possible_conflict (PARTIAL, rc=0)
            self_dir = base / "self_skills"
            for name in ("firmware-debug-workflow", "firmware-debug-gdb"):
                (self_dir / name).mkdir(parents=True)
                (self_dir / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
            other_dir = base / "other_skills"
            (other_dir / "embedded-debugging").mkdir(parents=True)
            (other_dir / "embedded-debugging" / "SKILL.md").write_text("# emb\n", encoding="utf-8")
            (other_dir / "serialagent").mkdir(parents=True)
            (other_dir / "serialagent" / "SKILL.md").write_text("---\nname: serialagent\n---\n# modified\n", encoding="utf-8")
            c3, r3 = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=t["node"],
                npm_path=t["npm"],
                jlink_dir=t["jlink_dir"],
                gdb_path=t["gdb"],
                keil_path=t["keil"],
                jlink_mcp_path=t["jlink_repo"],
                skills_dirs=[self_dir, other_dir],
                allow_system_discovery=False,
            )
            self.assertEqual(c3, 0)
            self.assertEqual(r3["overallStatus"], "PARTIAL")
            findings3 = {f["skillName"]: f for f in _find_comp(r3, "upstream-skill-conflicts")["evidence"]["findings"]}
            self.assertEqual(findings3["embedded-debugging"]["classification"], "possible_conflict")
            self.assertTrue(findings3["serialagent"]["localModificationDetected"])

    def test_zero_hardware_environment_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            before = list(base.iterdir())
            _, rep = check_dependencies.run_dependency_check(
                profile="standard",
                allow_system_discovery=False,
            )
            after = list(base.iterdir())
            self.assertEqual(before, after)
            self.assertFalse(rep["hardwareAccessed"])
            self.assertFalse(rep["environmentModified"])
            self.assertTrue(rep["offlineOnly"])
            self.assertFalse(rep["runtimeProbeExecuted"])

    def test_standalone_packaged_skill_runs_without_source_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dist = base / "dist"
            install_root = base / "installed"
            c_b, r_b = package_skills.build_packages(dist, skill="all", repo_root=REPO_ROOT, version="1.0.0")
            self.assertEqual(c_b, 0, msg=r_b)
            c_i, r_i = package_skills.install_packages(dist, install_root, skill="all", version="1.0.0")
            self.assertEqual(c_i, 0, msg=r_i)

            for sname in ("firmware-debug-workflow", "firmware-debug-gdb"):
                isolated = base / "detached_machine" / sname
                shutil.copytree(install_root / sname, isolated)
                self.assertFalse((isolated / "tests").exists())
                self.assertTrue((isolated / "config" / "dependencies.json").is_file())
                self.assertEqual(
                    sorted(p.name for p in (isolated / "contracts").glob("*.json")),
                    [
                        "jlink_mcp_tools_fork_v0_8_0.json",
                        "jlink_mcp_tools_v0_8_0.json",
                        "serial_agent_mcp_tools.json",
                    ],
                )
                proc = subprocess.run(
                    [sys.executable, "-B", str(isolated / "scripts" / "check_dependencies.py"), "--profile", "standard", "--no-system-discovery", "--json"],
                    cwd=str(isolated),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertIn(proc.returncode, (0, 1, 2, 3), msg=proc.stderr)
                parsed = json.loads(proc.stdout)
                self.assertEqual(parsed["tool"], "check_dependencies.py")
                self.assertTrue(_find_comp(parsed, "firmware-debug-agent")["evidence"]["packagedMode"])
                self.assertTrue(_find_comp(parsed, "firmware-debug-agent")["evidence"]["bundledContractsDir"])
                self.assertFalse(parsed["hardwareAccessed"])


if __name__ == "__main__":
    unittest.main()
