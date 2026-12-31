#!/usr/bin/env python3
"""Offline regression tests for V1.0-RC-UX-01 closure:
- P2-1: L0-L3 on-demand task tiering documentation checks
- P2-2: Unified --project / --project-config CLI flags and conflict rejection
- P2-3: Pre-flashed device 3-tier symbol trust promotion & parity probe gating
- P2-4: Serial port resource ownership & exception/timeout/cancel cleanup model
- P2-5 / P3 / Multi-MCP: Version lineage, GDB mem pairing, bilingual tags, coexistence rules
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT_DIR / "scripts"


def _clean_env(data_home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "FIRMWARE_DEBUG_HOME",
        "FIRMWARE_DEBUG_STATION",
        "FIRMWARE_DEBUG_PROJECT",
        "FIRMWARE_DEBUG_SESSION",
    ):
        env.pop(key, None)
    env["FIRMWARE_DEBUG_HOME"] = str(data_home)
    return env


def _run_py(script_name: str, args: list[str], *, cwd: Path, env: dict[str, str]) -> tuple[int, dict | None, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS_DIR / script_name), *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parsed = None
    out = proc.stdout.strip()
    if out.startswith("{") or out.startswith("["):
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError:
            parsed = None
    return proc.returncode, parsed, (proc.stdout + "\n" + proc.stderr)


def _make_dwarf_elf32(path: Path, *, load_addr: int = 0x08004000, marker: bytes = b"demo_rev_a\0") -> str:
    """Create a minimal synthetic ARM ELF32 with PT_LOAD and .debug_info/.debug_line section headers."""
    shstrtab = b"\x00.shstrtab\x00.text\x00.debug_info\x00.debug_line\x00"
    text_bytes = bytearray(128)
    text_bytes[: len(marker)] = marker
    debug_info = b"\x01\x02\x03\x04" * 8
    debug_line = b"\x05\x06\x07\x08" * 8

    ehdr_size = 52
    phdr_size = 32
    shdr_size = 40
    phoff = ehdr_size

    text_off = phoff + phdr_size
    dinfo_off = text_off + len(text_bytes)
    dline_off = dinfo_off + len(debug_info)
    shstr_off = dline_off + len(debug_line)
    shoff = shstr_off + len(shstrtab)
    pad = (4 - (shoff % 4)) % 4
    shoff += pad

    e_ident = b"\x7fELF\x01\x01\x01" + b"\x00" * 9
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        e_ident,
        2,              # ET_EXEC
        40,             # EM_ARM
        1,              # EV_CURRENT
        load_addr | 1,  # entry
        phoff,
        shoff,
        0x05000000,
        ehdr_size,
        phdr_size,
        1,              # e_phnum
        shdr_size,
        5,              # e_shnum (NULL + .shstrtab + .text + .debug_info + .debug_line)
        1,              # e_shstrndx
    )
    phdr = struct.pack("<IIIIIIII", 1, text_off, load_addr, load_addr, len(text_bytes), len(text_bytes), 5, 4)

    sh_null = struct.pack("<IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_shstr = struct.pack("<IIIIIIIIII", 1, 3, 0, 0, shstr_off, len(shstrtab), 0, 0, 1, 0)
    sh_text = struct.pack("<IIIIIIIIII", 11, 1, 6, load_addr, text_off, len(text_bytes), 0, 0, 4, 0)
    sh_dinfo = struct.pack("<IIIIIIIIII", 17, 1, 0, 0, dinfo_off, len(debug_info), 0, 0, 1, 0)
    sh_dline = struct.pack("<IIIIIIIIII", 29, 1, 0, 0, dline_off, len(debug_line), 0, 0, 1, 0)

    raw = ehdr + phdr + bytes(text_bytes) + debug_info + debug_line + shstrtab + (b"\x00" * pad) + sh_null + sh_shstr + sh_text + sh_dinfo + sh_dline
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


class SerialOwnershipLifecycleModel:
    """Offline model verifying the P2-4 serial ownership and cleanup protocol contract."""

    def __init__(self, *, initially_connected: bool, port: str = "COM99", disconnect_fails: bool = False) -> None:
        self.connected = initially_connected
        self.port = port if initially_connected else None
        self.disconnect_fails = disconnect_fails
        self.calls: list[str] = []

    def get_serial_status(self) -> dict:
        self.calls.append("get_serial_status")
        return {"connected": self.connected, "port": self.port, "isReconnecting": False}

    def connect_serial(self, port: str) -> dict:
        self.calls.append(f"connect_serial:{port}")
        self.connected = True
        self.port = port
        return {"connected": True, "port": port}

    def disconnect_serial(self) -> dict:
        self.calls.append("disconnect_serial")
        if self.disconnect_fails:
            return {"connected": True, "error": "MOCK_CLOSE_HANDLE_ERROR"}
        self.connected = False
        self.port = None
        return {"connected": False}

    def run_triage(
        self,
        *,
        target_port: str,
        read_outcome: str = "ok",
        keep_open_requested: bool = False,
    ) -> dict:
        pre = self.get_serial_status()
        if pre["connected"]:
            ownership = "user-owned"
        else:
            self.connect_serial(target_port)
            ownership = "agent-temporary"

        read_error = None
        try:
            self.calls.append(f"read_serial:{read_outcome}")
            if read_outcome in ("timeout", "crc_error", "empty", "exception", "cancelled"):
                read_error = read_outcome
        finally:
            release_verified = None
            release_warning = None
            if ownership == "agent-temporary" and not keep_open_requested:
                res = self.disconnect_serial()
                post = self.get_serial_status()
                if res.get("error") or post["connected"]:
                    release_verified = False
                    release_warning = "DISCONNECT_FAILED_PORT_STILL_OPEN"
                else:
                    release_verified = True
            elif ownership == "user-owned":
                release_verified = "not-applicable-user-owned"
            else:
                release_verified = "intentionally-kept-open-by-user-request"

        return {
            "ownership": ownership,
            "readError": read_error,
            "finalConnected": self.connected,
            "releaseVerified": release_verified,
            "releaseWarning": release_warning,
            "enforcementLayer": "skill-protocol-only-no-mcp-os-lock",
        }


class TestUxClosureAndContracts(unittest.TestCase):
    def _setup_workspace(self, root: Path) -> dict:
        ws = root / "demo_ws"
        data_home = root / "data_home"
        (ws / "debug" / "targets").mkdir(parents=True)
        (ws / "mdk").mkdir(parents=True)
        uvprojx = ws / "mdk" / "demo.uvprojx"
        uvprojx.write_text(
            """<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<Project>
  <Targets>
    <Target>
      <TargetName>Demo_RevA_App</TargetName>
      <TargetOption>
        <TargetCommonOption>
          <Device>GENERIC_CM4_DEMO</Device>
          <OutputDirectory>..\\build\\rev_a\\</OutputDirectory>
          <OutputName>demo_app</OutputName>
        </TargetCommonOption>
      </TargetOption>
    </Target>
  </Targets>
</Project>
""",
            encoding="utf-8",
        )
        elf = ws / "build" / "rev_a" / "demo_app.axf"
        elf_sha = _make_dwarf_elf32(elf, load_addr=0x08004000, marker=b"demo_rev_a\0")

        cfg_a = {
            "schemaVersion": 2,
            "projectId": "demo-rev-a-app",
            "target": {"device": "GENERIC_CM4_DEMO", "architecture": "cortex-m4", "hardwareRevision": "RevA"},
            "build": {
                "system": "keil",
                "projectFile": "mdk/demo.uvprojx",
                "targetName": "Demo_RevA_App",
                "imageRole": "app",
                "symbolFile": "build/rev_a/demo_app.axf",
                "flashArtifact": "build/rev_a/demo_app.axf",
                "expectedSymbolSha256": elf_sha,
                "artifactChecks": {"requiredMarkers": ["demo_rev_a"], "forbiddenMarkers": ["demo_rev_b"]},
            },
            "flash": {
                "owner": "serial-agent-keil",
                "allowedRanges": [{"name": "app", "start": "0x08004000", "size": "0x0003C000"}],
                "protectedRanges": [{"name": "boot", "start": "0x08000000", "size": "0x00004000"}],
                "requireVerify": True,
            },
            "evidence": {"channels": ["uart", "gdb"], "prefer": ["uart", "gdb"]},
            "debug": {
                "defaultIntent": "preserve-attach",
                "allowAutoReset": False,
                "haltSafetyPolicy": "confirm-before-halt",
                "exitPolicy": "leave-halted",
                "entrySymbol": "main",
            },
        }
        cfg_b = json.loads(json.dumps(cfg_a))
        cfg_b["projectId"] = "demo-rev-b-app"
        cfg_b["target"]["hardwareRevision"] = "RevB"

        p_a = ws / "debug" / "targets" / "rev-a-app.json"
        p_b = ws / "debug" / "targets" / "rev-b-app.json"
        p_a.write_text(json.dumps(cfg_a, indent=2), encoding="utf-8")
        p_b.write_text(json.dumps(cfg_b, indent=2), encoding="utf-8")

        st = {
            "schemaVersion": 2,
            "stationId": "bench-ux",
            "probe": {"provider": "jlink", "interface": "SWD", "speedKHz": 100, "selection": "serial-number", "serialNumber": "99000001"},
            "uart": {"port": "COM99", "baudRate": 115200, "usbIdentity": {"vid": "1209", "pid": "0001", "serial": "DEMO99", "pnpDeviceId": None}},
            "tools": {"keilPath": "<KEIL_INSTALL_DIR>/UV4/UV4.exe", "jlinkInstallDir": "<JLINK_INSTALL_DIR>", "gdbPath": "<GDB_PATH>"},
            "gdbServer": {"host": "localhost", "port": 2331, "rttTelnetPort": 19021, "swoPort": 2332},
            "preflight": {"requireOfficialProbe": False, "requireSerialNumber": True, "allowUnknownHardwareVersion": True},
        }
        st_path = data_home / "stations" / "bench-ux.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(json.dumps(st, indent=2), encoding="utf-8")

        return {
            "ws": ws,
            "data_home": data_home,
            "env": _clean_env(data_home),
            "uvprojx": uvprojx,
            "elf": elf,
            "elf_sha": elf_sha,
            "cfg_a": p_a,
            "cfg_b": p_b,
            "station": st_path,
        }

    def test_p2_2_unified_cli_aliases_and_conflict_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ux01_cli_") as td:
            ctx = self._setup_workspace(Path(td))
            ws, env = ctx["ws"], ctx["env"]
            p_a, p_b, st, elf = str(ctx["cfg_a"]), str(ctx["cfg_b"]), str(ctx["station"]), str(ctx["elf"])

            # 1. validate_configs.py: --project, --project-config, identical pair, conflicting pair
            rc1, d1, _ = _run_py("validate_configs.py", ["--project", p_a, "--station", st, "--json"], cwd=ws, env=env)
            rc2, d2, _ = _run_py("validate_configs.py", ["--project-config", p_a, "--station", st, "--json"], cwd=ws, env=env)
            rc3, d3, _ = _run_py("validate_configs.py", ["--project", p_a, "--project-config", p_a, "--station", st, "--json"], cwd=ws, env=env)
            rc_c, dc, _ = _run_py("validate_configs.py", ["--project", p_a, "--project-config", p_b, "--station", st, "--json"], cwd=ws, env=env)
            self.assertEqual((rc1, rc2, rc3), (0, 0, 0))
            self.assertTrue(d1["valid"] and d2["valid"] and d3["valid"])
            self.assertEqual(rc_c, 2)
            self.assertEqual(dc["code"], "PROJECT_ARG_CONFLICT")

            # 2. check_station.py: both aliases + conflict
            rc1, _, _ = _run_py("check_station.py", ["--station", st, "--project", p_a, "--intent", "probe-test", "--json"], cwd=ws, env=env)
            rc2, _, _ = _run_py("check_station.py", ["--station", st, "--project-config", p_a, "--intent", "probe-test", "--json"], cwd=ws, env=env)
            rc_c, dc, _ = _run_py("check_station.py", ["--station", st, "--project", p_a, "--project-config", p_b, "--intent", "probe-test", "--json"], cwd=ws, env=env)
            self.assertEqual(rc1, rc2)
            self.assertEqual(rc_c, 2)
            self.assertEqual(dc["code"], "PROJECT_ARG_CONFLICT")

            # 3. check_flash_image.py: both aliases + conflict
            rc1, d1, _ = _run_py("check_flash_image.py", ["--image", elf, "--project", p_a, "--workspace", str(ws), "--json"], cwd=ws, env=env)
            rc2, d2, _ = _run_py("check_flash_image.py", ["--image", elf, "--project-config", p_a, "--workspace", str(ws), "--json"], cwd=ws, env=env)
            rc_c, dc, _ = _run_py("check_flash_image.py", ["--image", elf, "--project", p_a, "--project-config", p_b, "--workspace", str(ws), "--json"], cwd=ws, env=env)
            self.assertEqual((rc1, rc2), (0, 0))
            self.assertEqual(d1["status"], "PASS")
            self.assertEqual(d2["status"], "PASS")
            self.assertEqual(rc_c, 2)
            self.assertEqual(dc["code"], "PROJECT_ARG_CONFLICT")

            # 4. check_symbols.py: both aliases + conflict (note: check_symbols exits 2 on MISSING_GDB when gdb absent, check JSON field!)
            _, d1, _ = _run_py("check_symbols.py", ["--elf", elf, "--project", p_a, "--workspace", str(ws), "--station", st, "--json"], cwd=ws, env=env)
            _, d2, _ = _run_py("check_symbols.py", ["--elf", elf, "--project-config", p_a, "--workspace", str(ws), "--station", st, "--json"], cwd=ws, env=env)
            rc_c, dc, _ = _run_py("check_symbols.py", ["--elf", elf, "--project", p_a, "--project-config", p_b, "--workspace", str(ws), "--station", st, "--json"], cwd=ws, env=env)
            self.assertEqual(d1["sha256"], d2["sha256"])
            self.assertEqual(rc_c, 2)
            self.assertEqual(dc["code"], "PROJECT_ARG_CONFLICT")

            # 5. session_record.py: create + preflight-gdb via --project-config and conflict rejection
            rc_cr, _, out_cr = _run_py(
                "session_record.py",
                ["--json", "create", "--session-id", "sess-ux-01", "--project-config", p_a, "--station", "bench-ux", "--workspace", str(ws)],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_cr, 0, msg=out_cr)
            rc_cc, dc, _ = _run_py(
                "session_record.py",
                ["--json", "create", "--session-id", "sess-ux-02", "--project", p_a, "--project-config", p_b, "--station", "bench-ux", "--workspace", str(ws)],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_cc, 2)
            self.assertEqual(dc["code"], "PROJECT_ARG_CONFLICT")

            # 6. discover_project.py & keil_build.py reject .json passed to --project (distinct semantics!)
            rc_d, dd, _ = _run_py("discover_project.py", ["--workspace", str(ws), "--project", p_a, "--json"], cwd=ws, env=env)
            self.assertEqual(rc_d, 2)
            self.assertEqual(dd["code"], "INVALID_KEIL_PROJECT_ARG")

            rc_k, dk, _ = _run_py("keil_build.py", ["--workspace", str(ws), "--project", p_a, "--station", st, "--dry-run", "--json"], cwd=ws, env=env)
            self.assertEqual(rc_k, 2)
            self.assertEqual(dk["code"], "INVALID_KEIL_PROJECT_ARG")

            # Valid discover_project.py using --project <uvprojx> + --project-config <json> succeeds
            rc_ok, dok, out_ok = _run_py(
                "discover_project.py",
                ["--workspace", str(ws), "--project", str(ctx["uvprojx"]), "--project-config", p_a, "--json"],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_ok, 0, msg=out_ok)
            self.assertEqual(dok["selectedTarget"]["name"], "Demo_RevA_App")

    def test_p2_3_preflashed_device_symbol_trust_promotion_and_parity_probe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ux01_sym_") as td:
            ctx = self._setup_workspace(Path(td))
            ws, env = ctx["ws"], ctx["env"]
            p_a, st, elf = str(ctx["cfg_a"]), str(ctx["station"]), str(ctx["elf"])

            # Fake GDB stub in temp dir so check_symbols.py completes DWARF + symbol-line check cleanly offline
            fake_gdb = Path(td) / "fake_gdb.py"
            fake_gdb.write_text(
                "import sys\nprint('Line 42 of \"src/main.c\" starts at address 0x08004100 <main> and ends at 0x08004110.')\n",
                encoding="utf-8",
            )
            fake_gdb_cmd = Path(td) / ("fake_gdb.cmd" if os.name == "nt" else "fake_gdb.sh")
            if os.name == "nt":
                fake_gdb_cmd.write_text(f'@"{sys.executable}" -B "{fake_gdb}" %*\n', encoding="utf-8")
            else:
                fake_gdb_cmd.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{fake_gdb}" "$@"\n', encoding="utf-8")
                fake_gdb_cmd.chmod(0o755)

            # Level 1: none (default pre-flashed unknown) -> UNTRUSTED
            rc_none, d_none, out_none = _run_py(
                "check_symbols.py",
                ["--elf", elf, "--symbol", "main", "--gdb", str(fake_gdb_cmd), "--project-config", p_a, "--workspace", str(ws), "--json"],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_none, 0, msg=out_none)
            self.assertEqual(d_none["symbolTrustState"], "UNTRUSTED")
            self.assertEqual(d_none["boardParityLevel"], "none")
            self.assertFalse(d_none["scopedSourceInspectionAllowed"])
            self.assertFalse(d_none["wholeFirmwareParityProven"])

            # Level 2: partial-code-sample -> PARTIALLY_VERIFIED (local match ONLY, NOT whole-firmware parity!)
            rc_part, d_part, out_part = _run_py(
                "check_symbols.py",
                [
                    "--elf", elf, "--symbol", "main", "--gdb", str(fake_gdb_cmd),
                    "--project-config", p_a, "--workspace", str(ws),
                    "--board-parity-level", "partial-code-sample",
                    "--sampled-regions", "VTOR@0x08004000,main@0x08004100:64",
                    "--json",
                ],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_part, 0, msg=out_part)
            self.assertEqual(d_part["symbolTrustState"], "PARTIALLY_VERIFIED")
            self.assertEqual(d_part["boardParityLevel"], "partial-code-sample")
            self.assertTrue(d_part["scopedSourceInspectionAllowed"])
            self.assertTrue(d_part["localCodeSampleMatched"])
            self.assertFalse(d_part["wholeFirmwareParityProven"])
            self.assertFalse(d_part["trustLayers"]["matchesBoardRunningFirmware"])

            # Level 3: full-image-verify -> TRUSTED (whole-firmware parity proven)
            rc_full, d_full, out_full = _run_py(
                "check_symbols.py",
                [
                    "--elf", elf, "--symbol", "main", "--gdb", str(fake_gdb_cmd),
                    "--project-config", p_a, "--workspace", str(ws),
                    "--board-parity-level", "full-image-verify",
                    "--json",
                ],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_full, 0, msg=out_full)
            self.assertEqual(d_full["symbolTrustState"], "TRUSTED")
            self.assertTrue(d_full["wholeFirmwareParityProven"])
            self.assertTrue(d_full["trustLayers"]["matchesBoardRunningFirmware"])

            # Conflicting --board-firmware-confirmed + --board-parity-level none -> PARITY_ARG_CONFLICT
            rc_pconf, d_pconf, _ = _run_py(
                "check_symbols.py",
                [
                    "--elf", elf, "--symbol", "main", "--gdb", str(fake_gdb_cmd),
                    "--project-config", p_a, "--workspace", str(ws),
                    "--board-firmware-confirmed", "--board-parity-level", "none",
                    "--json",
                ],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_pconf, 2)
            self.assertEqual(d_pconf["code"], "PARITY_ARG_CONFLICT")

            # Session preflight-gdb gating progression
            rc_cr, _, _ = _run_py(
                "session_record.py",
                ["--json", "create", "--session-id", "sess-parity", "--project-config", p_a, "--station", "bench-ux", "--workspace", str(ws)],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_cr, 0)

            # (a) UNTRUSTED without --allow-parity-probe -> blocked
            rc_blk, d_blk, _ = _run_py(
                "session_record.py",
                ["--json", "preflight-gdb", "--session", "sess-parity", "--project-config", p_a, "--workspace", str(ws), "--symbol-trust", "UNTRUSTED"],
                cwd=ws,
                env=env,
            )
            self.assertNotEqual(rc_blk, 0)
            self.assertEqual(d_blk["status"], "BLOCKED")
            self.assertEqual(d_blk["code"], "UNTRUSTED_SYMBOLS")
            self.assertFalse(d_blk["sourceMappingAllowed"])

            # (b) UNTRUSTED with --allow-parity-probe -> allowed ONLY for read-only parity probe, discloses Attach side effects
            rc_prb, d_prb, out_prb = _run_py(
                "session_record.py",
                ["--json", "preflight-gdb", "--session", "sess-parity", "--project-config", p_a, "--workspace", str(ws), "--symbol-trust", "UNTRUSTED", "--allow-parity-probe"],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_prb, 0, msg=out_prb)
            self.assertEqual(d_prb["status"], "LIMITED_PARITY_PROBE_ONLY")
            self.assertFalse(d_prb["sourceMappingAllowed"])
            self.assertTrue(d_prb["parityProbeAttachAllowed"])
            self.assertIn("InitTarget", d_prb["attachSideEffectNotice"])

            # (c) PARTIALLY_VERIFIED -> SCOPED_PARTIAL_TRUST (local match ONLY, wholeFirmwareParityProven=False)
            rc_sc, d_sc, out_sc = _run_py(
                "session_record.py",
                ["--json", "preflight-gdb", "--session", "sess-parity", "--project-config", p_a, "--workspace", str(ws), "--symbol-trust", "PARTIALLY_VERIFIED"],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_sc, 0, msg=out_sc)
            self.assertEqual(d_sc["status"], "SCOPED_PARTIAL_TRUST")
            self.assertTrue(d_sc["scopedSourceInspectionAllowed"])
            self.assertFalse(d_sc["sourceMappingAllowed"])
            self.assertFalse(d_sc["wholeFirmwareParityProven"])

            # (d) TRUSTED -> PASS (full source trust)
            rc_tr, d_tr, out_tr = _run_py(
                "session_record.py",
                ["--json", "preflight-gdb", "--session", "sess-parity", "--project-config", p_a, "--workspace", str(ws), "--symbol-trust", "TRUSTED"],
                cwd=ws,
                env=env,
            )
            self.assertEqual(rc_tr, 0, msg=out_tr)
            self.assertEqual(d_tr["status"], "PASS")
            self.assertTrue(d_tr["sourceMappingAllowed"])
            self.assertTrue(d_tr["wholeFirmwareParityProven"])

    def test_p2_4_serial_ownership_and_cleanup_model(self) -> None:
        # 1. Pre-existing user-owned connection MUST NOT be closed on normal OR error path
        for outcome in ("ok", "timeout", "crc_error", "exception"):
            m_user = SerialOwnershipLifecycleModel(initially_connected=True, port="COM99")
            res = m_user.run_triage(target_port="COM99", read_outcome=outcome)
            self.assertEqual(res["ownership"], "user-owned")
            self.assertTrue(res["finalConnected"])
            self.assertNotIn("disconnect_serial", m_user.calls)

        # 2. Agent-temporary connection MUST be released on normal, timeout, empty, crc_error, exception, and cancel
        for outcome in ("ok", "timeout", "empty", "crc_error", "exception", "cancelled"):
            m_tmp = SerialOwnershipLifecycleModel(initially_connected=False)
            res = m_tmp.run_triage(target_port="COM99", read_outcome=outcome)
            self.assertEqual(res["ownership"], "agent-temporary")
            self.assertFalse(res["finalConnected"])
            self.assertTrue(res["releaseVerified"])
            self.assertIn("disconnect_serial", m_tmp.calls)
            self.assertEqual(m_tmp.calls[-1], "get_serial_status")

        # 3. Explicit user continuous monitoring keeps port open intentionally
        m_keep = SerialOwnershipLifecycleModel(initially_connected=False)
        res_keep = m_keep.run_triage(target_port="COM99", read_outcome="ok", keep_open_requested=True)
        self.assertTrue(res_keep["finalConnected"])
        self.assertEqual(res_keep["releaseVerified"], "intentionally-kept-open-by-user-request")
        self.assertNotIn("disconnect_serial", m_keep.calls)

        # 4. Cleanup failure MUST be reported honestly (never falsified as released)
        m_fail = SerialOwnershipLifecycleModel(initially_connected=False, disconnect_fails=True)
        res_fail = m_fail.run_triage(target_port="COM99", read_outcome="timeout")
        self.assertTrue(res_fail["finalConnected"])
        self.assertFalse(res_fail["releaseVerified"])
        self.assertEqual(res_fail["releaseWarning"], "DISCONNECT_FAILED_PORT_STILL_OPEN")

    def test_p2_1_p2_5_p3_and_multi_mcp_docs_coverage(self) -> None:
        wf_skill = (ROOT_DIR / "skills" / "firmware-debug-workflow" / "SKILL.md").read_text(encoding="utf-8")
        gdb_skill = (ROOT_DIR / "skills" / "firmware-debug-gdb" / "SKILL.md").read_text(encoding="utf-8")
        ev_ref = (ROOT_DIR / "skills" / "firmware-debug-workflow" / "references" / "evidence-routing.md").read_text(encoding="utf-8")
        gdb_ref = (ROOT_DIR / "skills" / "firmware-debug-gdb" / "references" / "gdb-session.md").read_text(encoding="utf-8")
        compat = (ROOT_DIR / "docs" / "mcp-compatibility.md").read_text(encoding="utf-8")
        vmat = (ROOT_DIR / "docs" / "verification-matrix.md").read_text(encoding="utf-8")
        trouble = (ROOT_DIR / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
        demo_readme = (ROOT_DIR / "examples" / "generic-cm4-demo" / "README.md").read_text(encoding="utf-8")

        # P2-1: L0-L3 on-demand tiering present in both Skills
        for txt in (wf_skill, gdb_skill):
            for tier in ("L0", "L1", "L2", "L3"):
                self.assertIn(tier, txt)

        # P2-3: Pre-flashed symbol trust flow & honest partial-vs-full boundary
        self.assertIn("--allow-parity-probe", gdb_skill)
        self.assertIn("PARTIALLY_VERIFIED", gdb_ref)
        self.assertIn("partial-code-sample", gdb_ref)

        # P2-4: Serial ownership + honest enforcement disclosure
        self.assertIn("user-owned", ev_ref)
        self.assertIn("agent-temporary", ev_ref)
        self.assertIn("does not enforce an automatic OS release hook", wf_skill)

        # P2-5: Version lineage + Windows MI async + mem inaccessible-by-default off
        for txt in (compat, vmat):
            self.assertIn("0.8.0-local.2-rc.1", txt)
            self.assertIn("0.8.0-fwdbg.2", txt)
        self.assertIn("set mem inaccessible-by-default off", gdb_skill)
        self.assertIn("set mem inaccessible-by-default off", gdb_ref)
        self.assertIn("set mem inaccessible-by-default off", trouble)
        self.assertIn("set mem inaccessible-by-default off", demo_readme)

        # P3-1: Bilingual verification tags
        self.assertIn("[Offline Verified]", vmat)
        self.assertIn("[Not Hardware Verified]", vmat)
        self.assertIn("[Not Hardware Verified]", wf_skill)
        self.assertIn("[Not Hardware Verified]", gdb_skill)

        # P3-3: .uvprojx OutputDirectory alignment guidance
        self.assertIn("OutputDirectory", demo_readme)
        self.assertIn("OutputDirectory", trouble)

        # Section 9: Multi-MCP coexistence & honest lack of cross-process OS mutex
        self.assertIn("Multi-MCP", compat)
        self.assertIn("atomic", compat.lower())


if __name__ == "__main__":
    unittest.main()
