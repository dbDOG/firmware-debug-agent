#!/usr/bin/env python3
"""Targeted tests for Keil decoupling, non-Keil image validation, and external prebuilt artifacts."""

from __future__ import annotations

import json
import os
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_dependencies  # noqa: E402
import check_flash_image  # noqa: E402
import keil_build  # noqa: E402
import session_record  # noqa: E402

WINDOWS_DRIVE_RE = re.compile(r"\b[A-Za-z]:" + r"\\")
TRAILING_WS_RE = re.compile(r"[ \t]+$", re.MULTILINE)


def _make_fake_cli(directory: Path, name: str, output_line: str) -> Path:
    if os.name == "nt":
        p = directory / f"{name}.cmd"
        p.write_text(f"@echo off\r\necho {output_line}\r\n", encoding="utf-8")
        return p
    p = directory / name
    p.write_text(f"#!/bin/sh\necho '{output_line}'\n", encoding="utf-8")
    os.chmod(p, 0o755)
    return p


def _build_elf32(path: Path, segments: list[tuple[int, int, bytes]]) -> None:
    """Write minimal little-endian ARM ELF32 ET_EXEC with given (vaddr, paddr, data) PT_LOAD segments."""
    phoff = 52
    phentsize = 32
    phnum = len(segments)
    data_offset = phoff + phnum * phentsize
    phdrs = bytearray()
    payload = bytearray()
    for vaddr, paddr, raw in segments:
        off = data_offset + len(payload)
        phdrs += struct.pack("<IIIIIIII", 1, off, vaddr, paddr, len(raw), len(raw), 5, 4)
        payload += raw
    entry = segments[0][0] if segments else 0
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2,
        40,
        1,
        entry,
        phoff,
        0,
        0,
        52,
        phentsize,
        phnum,
        40,
        0,
        0,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ehdr + bytes(phdrs) + bytes(payload))


def _hex_rec(addr16: int, rec_type: int, data: bytes) -> str:
    body = bytes([len(data), (addr16 >> 8) & 0xFF, addr16 & 0xFF, rec_type]) + data
    chk = (-sum(body)) & 0xFF
    return ":" + (body + bytes([chk])).hex().upper()


def _build_intel_hex(path: Path, chunks: list[tuple[int, bytes]]) -> None:
    lines: list[str] = []
    cur_hi: int | None = None
    for addr, data in chunks:
        pos = 0
        while pos < len(data):
            cur_addr = addr + pos
            hi = (cur_addr >> 16) & 0xFFFF
            if hi != cur_hi:
                lines.append(_hex_rec(0, 0x04, hi.to_bytes(2, "big")))
                cur_hi = hi
            off16 = cur_addr & 0xFFFF
            step = min(16, len(data) - pos, 0x10000 - off16)
            lines.append(_hex_rec(off16, 0x00, data[pos : pos + step]))
            pos += step
    lines.append(":00000001FF")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_project(
    ws: Path,
    rel_cfg: str = "debug/project.json",
    *,
    project_id: str = "ext-app",
    build_system: str = "external",
    project_file: str | None = "CMakeLists.txt",
    target_name: str | None = None,
    symbol_file: str = "build/app.elf",
    flash_artifact: str = "build/app.hex",
    flash_owner: str = "jlink-mcp",
    image_role: str = "app",
    default_flash_allowed: bool = True,
    allowed_ranges: list[dict[str, str]] | None = None,
    protected_ranges: list[dict[str, str]] | None = None,
    binding: dict[str, Any] | None = None,
    bin_base_address: str | None = None,
) -> Path:
    build_obj: dict[str, Any] = {
        "system": build_system,
        "imageRole": image_role,
        "symbolFile": symbol_file,
        "flashArtifact": flash_artifact,
    }
    if project_file is not None:
        build_obj["projectFile"] = project_file
    if target_name is not None:
        build_obj["targetName"] = target_name
    flash_obj: dict[str, Any] = {
        "owner": flash_owner,
        "defaultFlashAllowed": default_flash_allowed,
        "allowedRanges": allowed_ranges
        if allowed_ranges is not None
        else [{"name": "app_flash", "start": "0x08010000", "size": "0x00020000"}],
        "protectedRanges": protected_ranges
        if protected_ranges is not None
        else [{"name": "bootloader", "start": "0x08000000", "size": "0x00010000"}],
        "requireVerify": True,
    }
    if bin_base_address is not None:
        flash_obj["binBaseAddress"] = bin_base_address
    cfg: dict[str, Any] = {
        "schemaVersion": 2,
        "projectId": project_id,
        "target": {"device": "ARMCM4_GENERIC", "architecture": "cortex-m4"},
        "build": build_obj,
        "flash": flash_obj,
        "evidence": {"channels": ["uart", "gdb"], "prefer": ["uart"]},
        "debug": {
            "defaultIntent": "preserve-attach",
            "allowAutoReset": False,
            "haltSafetyPolicy": "confirm-before-halt",
            "exitPolicy": "leave-halted",
        },
    }
    if binding is not None:
        cfg["binding"] = binding
    cfg_path = ws / rel_cfg
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg_path


def _write_minimal_uvprojx(path: Path, *, target_name: str = "AppTarget", device: str = "ARMCM4_GENERIC") -> None:
    xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<Project>
  <Targets>
    <Target>
      <TargetName>{target_name}</TargetName>
      <uAC6>0</uAC6>
      <TargetOption>
        <TargetCommonOption>
          <Device>{device}</Device>
          <Vendor>Generic</Vendor>
          <Cpu>IRAM(0x20000000,0x10000) IROM(0x08000000,0x40000) CPUTYPE("Cortex-M4")</Cpu>
          <OutputDirectory>.\\Objects\\</OutputDirectory>
          <OutputName>App</OutputName>
          <CreateHexFile>1</CreateHexFile>
        </TargetCommonOption>
      </TargetOption>
    </Target>
  </Targets>
</Project>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")


class TestKeilDecouplingAndPrebuilt(unittest.TestCase):
    def test_hygiene_of_test_module(self) -> None:
        txt = Path(__file__).read_text(encoding="utf-8")
        self.assertIsNone(WINDOWS_DRIVE_RE.search(txt))
        self.assertIsNone(TRAILING_WS_RE.search(txt))

    def test_standard_and_full_pass_without_keil(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / "bin"
            jl_dir = base / "JLink_V894"
            bin_dir.mkdir(parents=True)
            jl_dir.mkdir(parents=True)
            node = _make_fake_cli(bin_dir, "node", "v22.11.0")
            npm = _make_fake_cli(bin_dir, "npm", "10.9.0")
            gdb = _make_fake_cli(bin_dir, "arm-none-eabi-gdb", "GNU gdb 15.2")
            code_cli = _make_fake_cli(bin_dir, "code", "1.96.0")
            (jl_dir / ("JLinkGDBServerCL.exe" if os.name == "nt" else "JLinkGDBServerCL")).write_text("m", encoding="utf-8")
            jl_repo = base / "jlink-mcp"
            (jl_repo / "out" / "mcp").mkdir(parents=True)
            (jl_repo / "package.json").write_text(json.dumps({"version": "0.8.0-fwdbg.2"}), encoding="utf-8")
            (jl_repo / "out" / "mcp" / "standalone.js").write_text("// ok\n", encoding="utf-8")
            sa_repo = base / "Serial-Agent"
            (sa_repo / "dist").mkdir(parents=True)
            (sa_repo / "package.json").write_text(json.dumps({"version": "1.1.0"}), encoding="utf-8")
            sa_js = sa_repo / "dist" / "serial-agent-mcp-1.1.0.js"
            sa_js.write_text("// " + ("x" * 280) + "\nconst t='run_custom_command';\n", encoding="utf-8")
            ext_root = base / "ext"
            (ext_root / "ranceowo.serialagent-vscode-1.2.1").mkdir(parents=True)
            (ext_root / "ranceowo.serialagent-vscode-1.2.1" / "package.json").write_text(json.dumps({"version": "1.2.1"}), encoding="utf-8")
            bridge = base / "bridge.json"
            bridge.write_text(json.dumps({"port": 12345, "token": "tok-abc-123"}), encoding="utf-8")
            skills = base / "skills"
            for sn in ("firmware-debug-workflow", "firmware-debug-gdb"):
                (skills / sn).mkdir(parents=True)
                (skills / sn / "SKILL.md").write_text(f"# {sn}\n", encoding="utf-8")

            c_std, r_std = check_dependencies.run_dependency_check(
                profile="standard",
                node_path=node,
                npm_path=npm,
                jlink_dir=jl_dir,
                gdb_path=gdb,
                keil_path=None,
                jlink_mcp_path=jl_repo,
                skills_dirs=[skills],
                allow_system_discovery=False,
            )
            self.assertEqual(c_std, 0, msg=r_std)
            self.assertEqual(r_std["overallStatus"], "PASS")
            keil_std = next(c for c in r_std["components"] if c["componentId"] == "keil-uv4")
            self.assertEqual(keil_std["status"], "NOT_INSTALLED")
            self.assertEqual(keil_std["requirementLevel"], "optional")

            c_full, r_full = check_dependencies.run_dependency_check(
                profile="full",
                node_path=node,
                npm_path=npm,
                jlink_dir=jl_dir,
                gdb_path=gdb,
                keil_path=None,
                jlink_mcp_path=jl_repo,
                vscode_cli_path=code_cli,
                vscode_ext_dir=ext_root,
                serial_agent_mcp_path=sa_js,
                bridge_file=bridge,
                skills_dirs=[skills],
                allow_system_discovery=False,
            )
            self.assertEqual(c_full, 0, msg=r_full)
            self.assertEqual(r_full["overallStatus"], "PASS")
            keil_full = next(c for c in r_full["components"] if c["componentId"] == "keil-uv4")
            self.assertEqual(keil_full["status"], "NOT_INSTALLED")

    def test_keil_build_blocks_when_uv4_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            dh = ws / "data_home"
            dh.mkdir()
            uvp = ws / "App.uvprojx"
            _write_minimal_uvprojx(uvp)
            code, rep = keil_build.run_keil_build(
                workspace=ws,
                mode="build",
                project_ref="App.uvprojx",
                target_ref="AppTarget",
                explicit_uv4=str(ws / "missing-UV4.exe"),
                explicit_data_home=str(dh),
                dry_run=True,
            )
            self.assertEqual(code, 2)
            self.assertEqual(rep["status"], "MISSING_UV4")

    def test_non_keil_cmake_and_makefile_skip_xml_binding_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
            (ws / "Makefile").write_text("all:\n\t@echo ok\n", encoding="utf-8")
            elf = ws / "build" / "app.elf"
            hx = ws / "build" / "app.hex"
            _build_elf32(elf, [(0x08010000, 0x08010000, b"\xAA\xBB\xCC\xDD" * 16)])
            _build_intel_hex(hx, [(0x08010000, b"\xAA\xBB\xCC\xDD" * 16)])

            for sys_name, pfile in (("cmake", "CMakeLists.txt"), ("make", "Makefile")):
                cfg = _write_project(ws, f"debug/{sys_name}.json", build_system=sys_name, project_file=pfile)
                code, rep = check_flash_image.verify_flash_image(hx, cfg, workspace=ws)
                self.assertEqual(code, 0, msg=rep)
                self.assertEqual(rep["status"], "PASS")
                self.assertTrue(any(s["check"] == "keil_xml_binding" and not s["applicable"] for s in rep["skippedChecks"]))

    def test_anti_bypass_unrecognized_system_and_corrupt_keil_xml_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            elf = ws / "build" / "app.elf"
            hx = ws / "build" / "app.hex"
            _build_elf32(elf, [(0x08010000, 0x08010000, b"\x11" * 32)])
            _build_intel_hex(hx, [(0x08010000, b"\x11" * 32)])

            # 1. Relabeling .uvprojx project as cmake -> BUILD_SYSTEM_BINDING_CONFLICT
            _write_minimal_uvprojx(ws / "App.uvprojx")
            cfg_bypass = _write_project(ws, "debug/bypass.json", build_system="cmake", project_file="App.uvprojx")
            c1, r1 = check_flash_image.verify_flash_image(hx, cfg_bypass, workspace=ws)
            self.assertEqual(c1, 1)
            self.assertTrue(any(i["code"] == "BUILD_SYSTEM_BINDING_CONFLICT" for i in r1["issues"]))

            # 2. binding.keilProjectFile present while system='external' -> BUILD_SYSTEM_BINDING_CONFLICT
            cfg_b2 = _write_project(
                ws,
                "debug/bypass2.json",
                build_system="external",
                project_file="CMakeLists.txt",
                binding={"keilProjectFile": "App.uvprojx"},
            )
            c2, r2 = check_flash_image.verify_flash_image(hx, cfg_b2, workspace=ws)
            self.assertEqual(c2, 1)
            self.assertTrue(any(i["code"] == "BUILD_SYSTEM_BINDING_CONFLICT" for i in r2["issues"]))

            # 3. Unrecognized build.system -> UNRECOGNIZED_BUILD_SYSTEM
            cfg_unk = _write_project(ws, "debug/unk.json", build_system="mystery-builder", project_file="foo.bar")
            c3, r3 = check_flash_image.verify_flash_image(hx, cfg_unk, workspace=ws)
            self.assertEqual(c3, 1)
            self.assertTrue(any(i["code"] == "UNRECOGNIZED_BUILD_SYSTEM" for i in r3["issues"]))

            # 4. Keil project wrong extension -> KEIL_PROJECT_EXTENSION_INVALID
            (ws / "notes.txt").write_text("not a keil project\n", encoding="utf-8")
            cfg_ext = _write_project(ws, "debug/badext.json", build_system="keil", project_file="notes.txt")
            c4, r4 = check_flash_image.verify_flash_image(hx, cfg_ext, workspace=ws)
            self.assertEqual(c4, 1)
            self.assertTrue(any(i["code"] == "KEIL_PROJECT_EXTENSION_INVALID" for i in r4["issues"]))

            # 5. Corrupt Keil XML -> structured KEIL_XML_PARSE_FAILED (no uncaught exception)
            (ws / "Corrupt.uvprojx").write_text("<Project><Broken", encoding="utf-8")
            cfg_xml = _write_project(ws, "debug/badxml.json", build_system="keil", project_file="Corrupt.uvprojx")
            c5, r5 = check_flash_image.verify_flash_image(hx, cfg_xml, workspace=ws)
            self.assertEqual(c5, 1)
            self.assertTrue(any(i["code"] == "KEIL_XML_PARSE_FAILED" for i in r5["issues"]))

    def test_record_prebuilt_hex_and_bin_with_padding_and_auth_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            dh = ws / "data_home"
            (ws / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
            seg1 = b"\x01\x02\x03\x04" * 8  # 32 B at 0x08010000
            seg2 = b"\x05\x06\x07\x08" * 4  # 16 B at 0x08010040 (gap 0x20..0x3F filled with 0xFF)
            elf = ws / "build" / "app.elf"
            hx = ws / "build" / "app.hex"
            bn = ws / "build" / "app.bin"
            _build_elf32(elf, [(0x08010000, 0x08010000, seg1), (0x08010040, 0x08010040, seg2)])
            _build_intel_hex(hx, [(0x08010000, seg1), (0x08010020, b"\xFF" * 32), (0x08010040, seg2)])
            bn.write_bytes(seg1 + (b"\xFF" * 32) + seg2)

            cfg_hex = _write_project(ws, "debug/ext_hex.json", build_system="cmake", project_file="CMakeLists.txt")
            c_cr, r_cr = session_record.create_session(
                project_config_path=cfg_hex,
                station_id="st-no-keil",
                session_id="preb-hex-1",
                gdb_intent="launch",
                explicit_data_home=str(dh),
                workspace=ws,
            )
            self.assertEqual(c_cr, 0, msg=r_cr)

            c_reg, r_reg = session_record.record_prebuilt_artifacts(
                "preb-hex-1",
                elf_path=elf,
                flash_artifact_path=hx,
                build_source="gcc-cmake",
                workspace=ws,
                project_config_path=cfg_hex,
                explicit_data_home=str(dh),
            )
            self.assertEqual(c_reg, 0, msg=r_reg)
            self.assertEqual(r_reg["artifactOrigin"], "external-prebuilt")
            self.assertFalse(r_reg["flashPerformed"])
            self.assertEqual(r_reg["symbolTrustState"], "UNTRUSTED")
            self.assertEqual(r_reg["contentConsistency"]["evidenceLevel"], "CONTENT_CONSISTENT_WITH_LEGAL_PADDING")
            sess = r_reg["session"]
            self.assertNotEqual(sess["build"]["buildEngine"], "local-uv4-cli")
            self.assertEqual(sess["final"]["mcuState"], "unknown")
            self.assertEqual(sess["operations"]["flashVerification"], "not-flashed")

            # preflight-flash without --user-authorized must BLOCK
            c_noauth, r_noauth = session_record.check_preflight_flash(
                "preb-hex-1",
                requested_flash_owner="jlink-mcp",
                workspace=ws,
                project_config_path=cfg_hex,
                user_authorized=False,
                explicit_data_home=str(dh),
            )
            self.assertEqual(c_noauth, 1)
            self.assertFalse(r_noauth["allowedToFlash"])
            self.assertTrue(any("FLASH_AUTHORIZATION_REQUIRED" in r for r in r_noauth["reasons"]))

            # preflight-flash WITH --user-authorized passes with flashOwner=jlink-mcp (no Keil needed)
            c_ok, r_ok = session_record.check_preflight_flash(
                "preb-hex-1",
                requested_flash_owner="jlink-mcp",
                workspace=ws,
                project_config_path=cfg_hex,
                user_authorized=True,
                explicit_data_home=str(dh),
            )
            self.assertEqual(c_ok, 0, msg=r_ok)
            self.assertTrue(r_ok["allowedToFlash"])

            # Post-registration tamper must block preflight-flash
            hx_orig = hx.read_bytes()
            hx.write_bytes(hx_orig + b"\n")
            c_tamper, r_tamper = session_record.check_preflight_flash(
                "preb-hex-1",
                requested_flash_owner="jlink-mcp",
                workspace=ws,
                project_config_path=cfg_hex,
                user_authorized=True,
                explicit_data_home=str(dh),
            )
            self.assertEqual(c_tamper, 1)
            self.assertFalse(r_tamper["allowedToFlash"])

            # BIN registration with explicit base address
            cfg_bin = _write_project(
                ws, "debug/ext_bin.json", build_system="external", project_file="CMakeLists.txt", flash_artifact="build/app.bin"
            )
            session_record.create_session(
                project_config_path=cfg_bin,
                station_id="st-no-keil",
                session_id="preb-bin-1",
                gdb_intent="launch",
                explicit_data_home=str(dh),
                workspace=ws,
            )
            c_bin, r_bin = session_record.record_prebuilt_artifacts(
                "preb-bin-1",
                elf_path=elf,
                flash_artifact_path=bn,
                base_address="0x08010000",
                workspace=ws,
                project_config_path=cfg_bin,
                explicit_data_home=str(dh),
            )
            self.assertEqual(c_bin, 0, msg=r_bin)
            self.assertEqual(r_bin["session"]["build"]["artifactOrigin"], "external-prebuilt")
            self.assertEqual(r_bin["session"]["build"]["buildEngine"], "external-prebuilt")

    def test_record_prebuilt_rejects_mismatch_extra_bytes_bounds_and_cross_project(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            dh = ws / "data_home"
            elf = ws / "build" / "app.elf"
            hx_bad = ws / "build" / "app.hex"
            _build_elf32(elf, [(0x08010000, 0x08010000, b"\x11" * 16)])
            cfg = _write_project(ws, "debug/proj.json", build_system="external", project_file=None)
            session_record.create_session(
                project_config_path=cfg, station_id="s1", session_id="bad-1", gdb_intent="launch", explicit_data_home=str(dh), workspace=ws
            )

            # 1. Byte mismatch between ELF and HEX
            _build_intel_hex(hx_bad, [(0x08010000, b"\x22" * 16)])
            c_mis, r_mis = session_record.record_prebuilt_artifacts(
                "bad-1", elf_path=elf, flash_artifact_path=hx_bad, workspace=ws, project_config_path=cfg, explicit_data_home=str(dh)
            )
            self.assertEqual(c_mis, 1)
            self.assertEqual(r_mis["code"], "ELF_FLASH_CONTENT_MISMATCH")

            # 2. Non-fill unexpected extra bytes
            _build_intel_hex(hx_bad, [(0x08010000, b"\x11" * 16), (0x08010020, b"\xAB\xCD")])
            c_ext, r_ext = session_record.record_prebuilt_artifacts(
                "bad-1", elf_path=elf, flash_artifact_path=hx_bad, workspace=ws, project_config_path=cfg, explicit_data_home=str(dh)
            )
            self.assertEqual(c_ext, 1)
            self.assertEqual(r_ext["code"], "UNEXPECTED_EXTRA_FLASH_BYTES")

            # 3. Protected Bootloader range overlap & out-of-bounds
            elf_bl = ws / "build" / "bl.elf"
            hx_bl = ws / "build" / "bl.hex"
            _build_elf32(elf_bl, [(0x08000000, 0x08000000, b"\x33" * 16)])
            _build_intel_hex(hx_bl, [(0x08000000, b"\x33" * 16)])
            cfg_bl = _write_project(
                ws, "debug/proj_bl.json", build_system="external", project_file=None, symbol_file="build/bl.elf", flash_artifact="build/bl.hex"
            )
            session_record.create_session(
                project_config_path=cfg_bl, station_id="s1", session_id="bad-bl", gdb_intent="launch", explicit_data_home=str(dh), workspace=ws
            )
            c_bl, r_bl = session_record.record_prebuilt_artifacts(
                "bad-bl", elf_path=elf_bl, flash_artifact_path=hx_bl, workspace=ws, project_config_path=cfg_bl, explicit_data_home=str(dh)
            )
            self.assertEqual(c_bl, 1)
            self.assertEqual(r_bl["code"], "PROTECTED_RANGE_OVERLAP")

            # 4. Cross-project artifact mixing rejected
            other_elf = ws / "other" / "other.elf"
            _build_elf32(other_elf, [(0x08010000, 0x08010000, b"\x11" * 16)])
            _build_intel_hex(hx_bad, [(0x08010000, b"\x11" * 16)])
            c_mix, r_mix = session_record.record_prebuilt_artifacts(
                "bad-1", elf_path=other_elf, flash_artifact_path=hx_bad, workspace=ws, project_config_path=cfg, explicit_data_home=str(dh)
            )
            self.assertEqual(c_mix, 1)
            self.assertEqual(r_mix["code"], "ARTIFACT_PATH_MISMATCH")

    def test_record_build_default_engine_not_uv4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            dh = ws / "data_home"
            elf = ws / "build" / "app.elf"
            _build_elf32(elf, [(0x08010000, 0x08010000, b"\x44" * 16)])
            sha = check_flash_image.sha256_file(elf)
            cfg = _write_project(
                ws, "debug/ext.json", build_system="external", project_file=None, flash_artifact="build/app.elf"
            )
            session_record.create_session(
                project_config_path=cfg, station_id="s1", session_id="rb-ext", gdb_intent="launch", explicit_data_home=str(dh), workspace=ws
            )
            code, rep = session_record.record_build_result(
                "rb-ext",
                {
                    "status": "OK",
                    "provenance": {
                        "symbolFile": "build/app.elf",
                        "symbolSha256": sha,
                        "symbolUpdated": True,
                        "flashArtifact": "build/app.elf",
                        "flashArtifactSha256": sha,
                        "flashArtifactUpdated": True,
                    },
                },
                workspace=ws,
                project_config_path=cfg,
                explicit_data_home=str(dh),
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["session"]["build"]["buildEngine"], "external-unspecified")
            self.assertEqual(rep["session"]["build"]["artifactOrigin"], "external-build")


if __name__ == "__main__":
    unittest.main()
