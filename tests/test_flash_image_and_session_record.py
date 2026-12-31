#!/usr/bin/env python3
"""Offline unit, subprocess, and lock-concurrency tests for P2-D2."""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_flash_image import verify_flash_image  # noqa: E402
from check_symbols import sha256_file  # noqa: E402
from keil_build import run_keil_build  # noqa: E402
from session_record import (  # noqa: E402
    begin_operation,
    check_preflight_flash,
    close_session,
    create_session,
    finish_operation,
    record_build_result,
    record_image_check_result,
    resolve_recovery,
    show_session,
)
from validate_configs import validate_session_record  # noqa: E402


def _build_custom_elf32(
    path: Path,
    *,
    e_type: int = 2,
    segments: list[tuple[int, int, int, bytes, int, int]] | None = None,
    e_entry: int = 0x08010001,
) -> None:
    """Create a minimal synthetic ARM ELF32 file from (p_type, p_vaddr, p_paddr, data, p_memsz, p_flags)."""
    segs = segments or []
    ehdr_size = 52
    phdr_size = 32
    phnum = len(segs)
    phoff = ehdr_size if phnum > 0 else 0
    payload_cursor = ehdr_size + phnum * phdr_size

    phdrs = bytearray()
    payloads = bytearray()
    for p_type, p_vaddr, p_paddr, seg_bytes, p_memsz, p_flags in segs:
        p_filesz = len(seg_bytes)
        p_offset = payload_cursor if p_filesz > 0 else 0
        phdrs.extend(
            struct.pack(
                "<IIIIIIII",
                p_type,
                p_offset,
                p_vaddr,
                p_paddr,
                p_filesz,
                p_memsz,
                p_flags,
                4,
            )
        )
        if p_filesz > 0:
            payloads.extend(seg_bytes)
            payload_cursor += p_filesz

    e_ident = b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\x00" * 8
    ehdr = e_ident + struct.pack(
        "<HHIIIIIHHHHHH",
        e_type,
        40,  # EM_ARM
        1,
        e_entry,
        phoff,
        0,
        0x05000200,
        ehdr_size,
        phdr_size,
        phnum,
        40,
        0,
        0,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ehdr + phdrs + payloads)


def _ihex_line(rec_type: int, offset16: int, payload: bytes) -> str:
    body = bytes([len(payload), (offset16 >> 8) & 0xFF, offset16 & 0xFF, rec_type]) + payload
    checksum = (-sum(body)) & 0xFF
    return ":" + (body + bytes([checksum])).hex().upper()


def _write_project_json(
    path: Path,
    *,
    device: str = "ARMCM4_GENERIC",
    allowed_ranges: list[dict[str, str]] | None = None,
    protected_ranges: list[dict[str, str]] | None = None,
    flash_owner: str = "serial-agent-keil",
    symbol_file: str = "Objects/App.axf",
    flash_artifact: str | None = None,
    bin_base_address: str | None = None,
) -> None:
    flash_cfg: dict[str, object] = {
        "owner": flash_owner,
        "allowedRanges": allowed_ranges
        if allowed_ranges is not None
        else [
            {"name": "app_slot", "start": "0x08010000", "size": "0x00030000"},
            {"name": "cfg_mirror", "start": "0x08060000", "size": "0x00008000"},
        ],
        "protectedRanges": protected_ranges
        if protected_ranges is not None
        else [
            {"name": "bootloader", "start": "0x08000000", "size": "0x00010000"},
        ],
        "requireVerify": True,
    }
    if bin_base_address is not None:
        flash_cfg["binBaseAddress"] = bin_base_address

    payload = {
        "schemaVersion": 2,
        "projectId": "p2d2-sample",
        "target": {
            "device": device,
            "arch": "cortex-m4",
            "endian": "little",
            "svdPath": None,
        },
        "build": {
            "system": "keil",
            "projectFile": "App.uvprojx",
            "targetName": "AppTarget",
            "symbolFile": symbol_file,
            "flashArtifact": flash_artifact or symbol_file,
            "entrySymbol": "main",
        },
        "flash": flash_cfg,
        "acceptance": {
            "postFlashCheck": "uart-banner",
            "defaultExitPolicy": "resume-if-previously-running",
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class FlashImageVerificationTests(unittest.TestCase):
    """Test real ELF32/AXF, Intel HEX, and BIN load-address safety validation."""

    def test_elf32_lma_vs_vma_and_bss_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "debug/project.json"
            _write_project_json(proj, symbol_file="Objects/App.axf")

            elf_ok = root / "Objects/App.axf"
            # PT_LOAD[0]: .text at flash 0x08010000 (vaddr==paddr)
            # PT_LOAD[1]: .data VMA=0x20000000 (SRAM), LMA p_paddr=0x08012000 (Flash)
            # PT_LOAD[2]: .bss in SRAM 0x20001000 with filesz=0 -> skipped for flash write check
            _build_custom_elf32(
                elf_ok,
                segments=[
                    (1, 0x08010000, 0x08010000, b"\x00" * 0x200, 0x200, 5),
                    (1, 0x20000000, 0x08012000, b"\x11" * 0x80, 0x80, 6),
                    (1, 0x20001000, 0x20001000, b"", 0x400, 6),
                ],
            )

            code, rep = verify_flash_image(elf_ok, proj)
            self.assertEqual(code, 0)
            self.assertEqual(rep["status"], "PASS")
            self.assertTrue(rep["flashRangeCheckPassed"])
            self.assertFalse(rep["hardwareTouched"])
            self.assertFalse(rep["flashAuthorized"])
            self.assertFalse(rep["mcpHardwareLockPresent"])
            self.assertEqual(len(rep["writeIntervals"]), 2)
            self.assertEqual(rep["writeIntervals"][1]["start"], "0x08012000")
            self.assertEqual(rep["writeIntervals"][1]["vaddr"], "0x20000000")
            self.assertTrue(rep["writeIntervals"][1]["lmaDiffersFromVma"])
            self.assertEqual(len(rep["nonLoadedSegments"]), 1)

            # Real subprocess CLI execution on PASS image
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "check_flash_image.py"),
                    "--image",
                    str(elf_ok),
                    "--project",
                    str(proj),
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            cli_data = json.loads(proc.stdout)
            self.assertEqual(cli_data["status"], "PASS")
            self.assertEqual(cli_data["imageSha256"], sha256_file(elf_ok))

    def test_elf32_blocks_protected_oob_empty_allowed_overflow_and_unknown_device(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "debug/project.json"
            _write_project_json(proj, symbol_file="Objects/App.axf")

            # Overlap bootloader protected range (0x0800F000..0x08010100)
            elf_prot = root / "prot.axf"
            _build_custom_elf32(
                elf_prot,
                segments=[(1, 0x0800F000, 0x0800F000, b"\xAA" * 0x1100, 0x1100, 5)],
            )
            c1, r1 = verify_flash_image(elf_prot, proj)
            self.assertEqual(c1, 1)
            self.assertEqual(r1["status"], "BLOCKED")
            codes1 = {i["code"] for i in r1["issues"]}
            self.assertIn("PROTECTED_RANGE_OVERLAP", codes1)
            self.assertIn("OUTSIDE_ALLOWED_RANGE", codes1)

            # Outside allowed range (0x08050000)
            elf_oob = root / "oob.axf"
            _build_custom_elf32(
                elf_oob,
                segments=[(1, 0x08050000, 0x08050000, b"\x55" * 64, 64, 5)],
            )
            c2, r2 = verify_flash_image(elf_oob, proj)
            self.assertEqual(c2, 1)
            self.assertEqual(r2["status"], "BLOCKED")
            self.assertIn("OUTSIDE_ALLOWED_RANGE", {i["code"] for i in r2["issues"]})

            # Empty allowedRanges must block
            proj_empty = root / "debug/empty_allowed.json"
            _write_project_json(proj_empty, allowed_ranges=[])
            elf_app = root / "app.axf"
            _build_custom_elf32(
                elf_app,
                segments=[(1, 0x08010000, 0x08010000, b"\x00" * 64, 64, 5)],
            )
            c3, r3 = verify_flash_image(elf_app, proj_empty)
            self.assertEqual(c3, 1)
            self.assertEqual(r3["status"], "BLOCKED")
            self.assertIn("INVALID_FLASH_RANGES", {i["code"] for i in r3["issues"]})

            # Placeholder device -> UNKNOWN (exit 3)
            proj_unk = root / "debug/unknown_dev.json"
            _write_project_json(proj_unk, device="CONFIRM_REQUIRED_TARGET")
            c4, r4 = verify_flash_image(elf_app, proj_unk)
            self.assertEqual(c4, 3)
            self.assertEqual(r4["status"], "UNKNOWN")
            self.assertIn("UNKNOWN_TARGET_MAPPING", {i["code"] for i in r4["issues"]})

            # 32-bit address overflow
            elf_ovf = root / "overflow.axf"
            _build_custom_elf32(
                elf_ovf,
                segments=[(1, 0xFFFFFFF0, 0xFFFFFFF0, b"\x01" * 32, 32, 5)],
            )
            c5, r5 = verify_flash_image(elf_ovf, proj)
            self.assertEqual(c5, 1)
            self.assertEqual(r5["status"], "BLOCKED")
            self.assertIn("ADDRESS_OVERFLOW", {i["code"] for i in r5["issues"]})

            # ET_REL (relocatable object e_type=1) blocked
            elf_rel = root / "reloc.axf"
            _build_custom_elf32(
                elf_rel,
                e_type=1,
                segments=[(1, 0x08010000, 0x08010000, b"\x00" * 16, 16, 5)],
            )
            c6, r6 = verify_flash_image(elf_rel, proj)
            self.assertEqual(c6, 1)
            self.assertEqual(r6["status"], "BLOCKED")
            self.assertIn("NON_EXECUTABLE_ELF", {i["code"] for i in r6["issues"]})

    def test_intel_hex_extended_addresses_checksum_and_disjoint_regions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "debug/project.json"
            _write_project_json(proj, symbol_file="Objects/App.axf", flash_artifact="valid.hex")

            # Valid multi-region Intel HEX:
            # Type 04 (0x0801 << 16) -> 0x08010000..0x08010008
            # Type 02 (0x8060 << 4 = 0x00080600) -> wait: use 04 for 0x08060000, and test 02 explicitly too!
            hex_ok = root / "valid.hex"
            lines_ok = [
                _ihex_line(0x04, 0x0000, bytes([0x08, 0x01])),
                _ihex_line(0x00, 0x0000, b"\x01\x02\x03\x04"),
                _ihex_line(0x00, 0x0004, b"\x05\x06\x07\x08"),
                _ihex_line(0x04, 0x0000, bytes([0x08, 0x06])),
                _ihex_line(0x00, 0x0010, b"\xAA\xBB\xCC\xDD"),
                _ihex_line(0x05, 0x0000, bytes.fromhex("08010001")),
                ":00000001FF",
            ]
            hex_ok.write_text("\n".join(lines_ok) + "\n", encoding="utf-8")
            code, rep = verify_flash_image(hex_ok, proj)
            self.assertEqual(code, 0, msg=rep)
            self.assertEqual(rep["status"], "PASS")
            self.assertEqual(rep["startAddress"], "0x08010001")
            self.assertEqual(len(rep["writeIntervals"]), 2)
            self.assertEqual(rep["writeIntervals"][0]["start"], "0x08010000")
            self.assertEqual(rep["writeIntervals"][0]["end"], "0x08010008")
            self.assertEqual(rep["writeIntervals"][1]["start"], "0x08060010")
            self.assertEqual(rep["writeIntervals"][1]["end"], "0x08060014")

            # Type 02 extended segment address test (0x1000 << 4 = 0x00010000)
            proj_seg02 = root / "debug/seg02.json"
            _write_project_json(
                proj_seg02,
                allowed_ranges=[{"name": "low_flash", "start": "0x00010000", "size": "0x00010000"}],
                protected_ranges=[],
                symbol_file="seg02.hex",
            )
            hex_seg02 = root / "seg02.hex"
            hex_seg02.write_text(
                "\n".join(
                    [
                        _ihex_line(0x02, 0x0000, bytes([0x10, 0x00])),
                        _ihex_line(0x00, 0x0200, b"\xDE\xAD\xBE\xEF"),
                        ":00000001FF",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            c_seg, r_seg = verify_flash_image(hex_seg02, proj_seg02)
            self.assertEqual(c_seg, 0, msg=r_seg)
            self.assertEqual(r_seg["writeIntervals"][0]["start"], "0x00010200")

            # Bad checksum
            hex_bad_ck = root / "bad_ck.hex"
            hex_bad_ck.write_text(":020000040801F1\n:040000000102030400\n:00000001FF\n", encoding="utf-8")
            c_ck, r_ck = verify_flash_image(hex_bad_ck, proj)
            self.assertEqual(c_ck, 1)
            self.assertIn("HEX_CHECKSUM_MISMATCH", {i["code"] for i in r_ck["issues"]})

            # Missing EOF
            hex_no_eof = root / "no_eof.hex"
            hex_no_eof.write_text("\n".join(lines_ok[:-1]) + "\n", encoding="utf-8")
            c_eof, r_eof = verify_flash_image(hex_no_eof, proj)
            self.assertEqual(c_eof, 1)
            self.assertIn("MISSING_HEX_EOF", {i["code"] for i in r_eof["issues"]})

            # 64KiB segment wrap
            hex_wrap = root / "wrap.hex"
            hex_wrap.write_text(
                "\n".join(
                    [
                        _ihex_line(0x04, 0x0000, bytes([0x08, 0x01])),
                        _ihex_line(0x00, 0xFFFE, b"\x01\x02\x03\x04"),
                        ":00000001FF",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            c_wrap, r_wrap = verify_flash_image(hex_wrap, proj)
            self.assertEqual(c_wrap, 1)
            self.assertIn("HEX_SEGMENT_WRAP", {i["code"] for i in r_wrap["issues"]})

    def test_bin_requires_explicit_base_and_rejects_guessing_and_sha_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "debug/project.json"
            _write_project_json(proj, symbol_file="Objects/App.axf", flash_artifact="Objects/App.bin")

            fw_bin = root / "Objects/App.bin"
            fw_bin.parent.mkdir(parents=True, exist_ok=True)
            fw_bin.write_bytes(b"\xFF" * 128)

            # Without base -> BLOCKED
            c1, r1 = verify_flash_image(fw_bin, proj)
            self.assertEqual(c1, 1)
            self.assertEqual(r1["status"], "BLOCKED")
            self.assertIn("MISSING_BIN_BASE_ADDRESS", {i["code"] for i in r1["issues"]})

            # Explicit base inside allowedRanges -> PASS
            c2, r2 = verify_flash_image(fw_bin, proj, base_address="0x08010000")
            self.assertEqual(c2, 0, msg=r2)
            self.assertEqual(r2["status"], "PASS")
            self.assertEqual(r2["writeIntervals"][0]["end"], "0x08010080")

            # Explicit base touching bootloader protected range -> BLOCKED
            c3, r3 = verify_flash_image(fw_bin, proj, base_address="0x0800FF00")
            self.assertEqual(c3, 1)
            self.assertIn("PROTECTED_RANGE_OVERLAP", {i["code"] for i in r3["issues"]})

            # Expected SHA256 mismatch -> BLOCKED
            c4, r4 = verify_flash_image(
                fw_bin,
                proj,
                base_address="0x08010000",
                expected_sha256="0" * 64,
            )
            self.assertEqual(c4, 1)
            self.assertIn("SHA256_MISMATCH", {i["code"] for i in r4["issues"]})


class KeilTimeoutAndSessionSafetyTests(unittest.TestCase):
    """Test real keil_build timeout PID tracking, session locks, crash recovery, and concurrency."""

    def _create_mock_keil_env(self, root: Path, *, hang_seconds: float = 0.0) -> tuple[Path, Path, Path, Path, Path]:
        ws = root / "fw-repo"
        ws.mkdir(parents=True, exist_ok=True)
        uvprojx = ws / "App.uvprojx"
        uvprojx.write_text(
            """<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<Project xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <SchemaVersion>2.1</SchemaVersion>
  <Targets>
    <Target>
      <TargetName>AppTarget</TargetName>
      <TargetOption>
        <TargetCommonOption>
          <Device>ARMCM4_GENERIC</Device>
          <OutputDirectory>.\\Objects\\</OutputDirectory>
          <OutputName>App</OutputName>
        </TargetCommonOption>
        <TargetArmAds>
          <Cads><uAC6>1</uAC6></Cads>
        </TargetArmAds>
      </TargetOption>
    </Target>
  </Targets>
</Project>
""",
            encoding="utf-8",
        )
        proj_cfg = ws / "debug/project.json"
        _write_project_json(proj_cfg)

        axf = ws / "Objects/App.axf"
        _build_custom_elf32(
            axf,
            segments=[(1, 0x08010000, 0x08010000, b"\x00\x20\x00\x20\x09\x00\x01\x08" + b"\x00" * 56, 64, 5)],
        )
        # Keep initial pre-build artifact byte slightly different & backdated so mock build updates it
        os.utime(axf, (1700000000, 1700000000))
        fresh_axf_bytes = axf.read_bytes()

        mock_py = root / "mock_uv4.py"
        if hang_seconds > 0:
            mock_py.write_text(
                f"import time\ntime.sleep({hang_seconds})\n",
                encoding="utf-8",
            )
        else:
            updated_b64 = fresh_axf_bytes.hex()
            mock_py.write_text(
                f"""import sys
from pathlib import Path

args = sys.argv[1:]
log_path = Path(args[args.index("-o") + 1])
log_path.parent.mkdir(parents=True, exist_ok=True)
axf_path = Path({repr(axf.as_posix())})
axf_path.write_bytes(bytes.fromhex({repr(updated_b64)}))
log_path.write_text(
    'Build target "AppTarget"\\nlinking...\\nProgram Size: Code=128 RO-data=16 RW-data=4 ZI-data=64\\n"App.axf" - 0 Error(s), 0 Warning(s).\\n',
    encoding="utf-8",
)
sys.exit(0)
""",
                encoding="utf-8",
            )

        if os.name == "nt":
            keil_exe = root / "UV4.cmd"
            keil_exe.write_text(f'@"{sys.executable}" "{mock_py}" %*\r\n', encoding="utf-8")
        else:
            keil_exe = root / "UV4.sh"
            keil_exe.write_text(f'#!/usr/bin/env sh\n"{sys.executable}" "{mock_py}" "$@"\n', encoding="utf-8")
            keil_exe.chmod(0o755)

        data_home = root / "fd_home"
        station_json = data_home / "stations/bench-1.json"
        station_json.parent.mkdir(parents=True, exist_ok=True)
        station_json.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "stationId": "bench-1",
                    "probe": {"provider": "jlink", "interface": "SWD", "speedKHz": 4000},
                    "tools": {"keilPath": keil_exe.as_posix()},
                    "safety": {
                        "requireUserConfirmationForFlash": True,
                        "allowAutoFlash": False,
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return ws, proj_cfg, station_json, axf, data_home

    def test_timeout_kills_child_and_reports_confirmed_stopped_vs_live_child_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, proj_cfg, station_json, _, data_home = self._create_mock_keil_env(root, hang_seconds=2.0)

            # 1) Default kill_on_timeout=True terminates child cleanly and records UNKNOWN
            code_killed, rep_killed = run_keil_build(
                workspace=ws,
                project_ref="App.uvprojx",
                target_ref="AppTarget",
                station_ref=station_json.as_posix(),
                project_config_path=proj_cfg,
                timeout_sec=1,
                explicit_data_home=data_home.as_posix(),
                kill_on_timeout=True,
            )
            self.assertEqual(code_killed, 3)
            self.assertEqual(rep_killed["status"], "UNKNOWN")
            self.assertTrue(rep_killed["processObservedAliveAtTimeout"])
            self.assertTrue(rep_killed["terminatedOnTimeout"])
            self.assertFalse(rep_killed["processStillRunning"])
            self.assertTrue(rep_killed["allBuildActivityConfirmedStopped"])

            # 2) Simulate timeout where a child process outlives timeout (--no-kill-on-timeout)
            # Launch an explicit Python child whose PID we record as alive in session recovery test
            sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
            try:
                c_cre, r_cre = create_session(
                    project_config_path=proj_cfg,
                    station_id="bench-1",
                    session_id="timeout-live-pid",
                    explicit_data_home=data_home.as_posix(),
                    workspace=ws,
                )
                self.assertEqual(c_cre, 0, msg=r_cre)

                fake_unknown_build = {
                    "status": "UNKNOWN",
                    "buildOutcome": "unknown",
                    "childPid": sleeper.pid,
                    "processObservedAliveAtTimeout": True,
                    "processStillRunning": True,
                    "allBuildActivityConfirmedStopped": False,
                    "error": "Timed out with child still alive",
                }
                c_rb, r_rb = record_build_result(
                    "timeout-live-pid",
                    fake_unknown_build,
                    workspace=ws,
                    explicit_data_home=data_home.as_posix(),
                )
                self.assertEqual(c_rb, 3)
                self.assertTrue(r_rb["session"]["operations"]["unknownLock"])
                self.assertTrue(r_rb["session"]["operations"]["buildProcessMayStillBeRunning"])

                # Cannot resolve recovery while sleeper.pid is actually alive!
                c_bad_rec, r_bad_rec = resolve_recovery(
                    "timeout-live-pid",
                    evidence="Checked log prematurely",
                    confirm_process_stopped=True,
                    explicit_data_home=data_home.as_posix(),
                )
                self.assertEqual(c_bad_rec, 3)
                self.assertIn("still running", r_bad_rec["error"])
            finally:
                sleeper.terminate()
                sleeper.wait(timeout=5)

            # Once real OS process has exited, resolve_recovery succeeds
            c_ok_rec, r_ok_rec = resolve_recovery(
                "timeout-live-pid",
                evidence="Confirmed sleeper child PID exited and no UV4 running",
                confirm_process_stopped=True,
                resolved_outcome="FAILED",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_ok_rec, 0, msg=r_ok_rec)
            self.assertFalse(r_ok_rec["session"]["operations"]["unknownLock"])

    def test_full_preflight_same_build_sha_link_and_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, proj_cfg, station_json, axf, data_home = self._create_mock_keil_env(root, hang_seconds=0.0)

            code_bld, rep_bld = run_keil_build(
                workspace=ws,
                project_ref="App.uvprojx",
                target_ref="AppTarget",
                station_ref=station_json.as_posix(),
                project_config_path=proj_cfg,
                timeout_sec=30,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(code_bld, 0, msg=rep_bld)
            self.assertTrue(rep_bld["provenance"]["sameBuildVerified"])

            c_cre, r_cre = create_session(
                project_config_path=proj_cfg,
                station_id="bench-1",
                session_id="flow-001",
                explicit_data_home=data_home.as_posix(),
                workspace=ws,
            )
            self.assertEqual(c_cre, 0, msg=r_cre)

            c_rb, r_rb = record_build_result(
                "flow-001",
                rep_bld,
                workspace=ws,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_rb, 0, msg=r_rb)
            self.assertTrue(r_rb["session"]["build"]["sameBuildVerified"])

            # Preflight blocked before flash image check
            c_pre0, r_pre0 = check_preflight_flash(
                "flow-001",
                requested_flash_owner="serial-agent-keil",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_pre0, 1)
            self.assertFalse(r_pre0["allowedToFlash"])

            # Mutated alternate image fails imageSha256 linkage against build.flashArtifactSha256
            alt_axf = ws / "Objects/Other.axf"
            _build_custom_elf32(
                alt_axf,
                segments=[(1, 0x08010000, 0x08010000, b"\xDE" * 64, 64, 5)],
            )
            c_bad_img, r_bad_img = record_image_check_result(
                "flow-001",
                image_path=alt_axf,
                project_config_path=proj_cfg,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_bad_img, 1)
            self.assertIn(
                "SESSION_SHA256_MISMATCH",
                {i["code"] for i in r_bad_img["session"]["flashImageCheck"]["issues"]},
            )

            # Matching build artifact check succeeds
            c_good_img, r_good_img = record_image_check_result(
                "flow-001",
                image_path=axf,
                project_config_path=proj_cfg,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_good_img, 0, msg=r_good_img)

            # Wrong flash owner is blocked
            c_own, _ = check_preflight_flash(
                "flow-001",
                requested_flash_owner="jlink-mcp",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_own, 1)

            # Matching flash owner passes offline preflight
            c_pre1, r_pre1 = check_preflight_flash(
                "flow-001",
                requested_flash_owner="serial-agent-keil",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_pre1, 0, msg=r_pre1)
            self.assertTrue(r_pre1["allowedToFlash"])

            # Two-phase begin-op simulates crash if finish-op never runs
            c_bg, r_bg = begin_operation(
                "flow-001",
                op_type="flash",
                owner="serial-agent-keil",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_bg, 0)
            op_id = r_bg["opId"]

            # show_session flags unrecovered pendingOperation (exit=3)
            c_sh, r_sh = show_session("flow-001", data_home.as_posix())
            self.assertEqual(c_sh, 3)
            self.assertTrue(r_sh["recoveryRequired"])

            # Preflight blocked during in-flight/crashed pendingOperation
            c_pre_blk, _ = check_preflight_flash(
                "flow-001",
                requested_flash_owner="serial-agent-keil",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_pre_blk, 3)

            # Complete operation cleanly & close
            c_fn, _ = finish_operation(
                "flow-001",
                op_id=op_id,
                outcome="SUCCESS",
                detail="Verified via post-flash log",
                mcu_state="running",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_fn, 0)

            c_cl, r_cl = close_session(
                "flow-001",
                exit_policy="resume-with-approval",
                mcu_state="running",
                probe_released=True,
                breakpoints_cleared=True,
                regression="passed",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_cl, 0, msg=r_cl)
            val = validate_session_record(r_cl["session"])
            self.assertEqual(val["errors"], [])

    def test_concurrent_subprocesses_preserve_session_json_under_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_home = root / "fd_home"
            session_script = SCRIPTS_DIR / "session_record.py"

            c_cre, r_cre = create_session(
                station_id="bench-lock",
                session_id="conc-001",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_cre, 0, msg=r_cre)

            worker_code = """
import subprocess, sys
script, dh, sid, worker_tag, count = sys.argv[1:]
for idx in range(int(count)):
    res = subprocess.run(
        [
            sys.executable,
            script,
            "--data-home", dh,
            "--json",
            "update",
            "--session", sid,
            "--add-breakpoint", f"{worker_tag}_{idx}",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if res.returncode != 0:
        sys.stderr.write(res.stdout + res.stderr)
        sys.exit(res.returncode)
"""
            p1 = subprocess.Popen(
                [sys.executable, "-c", worker_code, str(session_script), data_home.as_posix(), "conc-001", "w1", "6"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            p2 = subprocess.Popen(
                [sys.executable, "-c", worker_code, str(session_script), data_home.as_posix(), "conc-001", "w2", "6"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            out1, err1 = p1.communicate(timeout=30)
            out2, err2 = p2.communicate(timeout=30)
            self.assertEqual(p1.returncode, 0, msg=out1 + err1)
            self.assertEqual(p2.returncode, 0, msg=out2 + err2)

            c_sh, r_sh = show_session("conc-001", data_home.as_posix())
            self.assertEqual(c_sh, 0, msg=r_sh)
            bps = r_sh["session"]["operations"]["breakpointsCreated"]
            expected = {f"w1_{i}" for i in range(6)} | {f"w2_{i}" for i in range(6)}
            self.assertEqual(set(bps), expected)
            val = validate_session_record(r_sh["session"])
            self.assertEqual(val["errors"], [])

    def test_same_build_verified_false_blocks_preflight_flash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, proj_cfg, _, axf, data_home = self._create_mock_keil_env(root, hang_seconds=0.0)
            axf_sha = sha256_file(axf)

            c_cre, r_cre = create_session(
                project_config_path=proj_cfg,
                station_id="bench-1",
                session_id="stale-link-001",
                explicit_data_home=data_home.as_posix(),
                workspace=ws,
            )
            self.assertEqual(c_cre, 0, msg=r_cre)

            # Matching filename & SHA256, but symbolUpdated/flashArtifactUpdated did not come from same build
            build_payload = {
                "status": "OK",
                "targetName": "AppTarget",
                "incrementalUpToDate": False,
                "provenance": {
                    "buildEngine": "local-uv4-cli",
                    "projectFile": "App.uvprojx",
                    "targetName": "AppTarget",
                    "symbolFile": "Objects/App.axf",
                    "symbolSha256": axf_sha,
                    "symbolUpdated": True,
                    "flashArtifact": "Objects/App.axf",
                    "flashArtifactSha256": axf_sha,
                    "flashArtifactUpdated": True,
                    "sameBuildVerified": False,
                },
            }
            c_rb, r_rb = record_build_result(
                "stale-link-001",
                build_payload,
                workspace=ws,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_rb, 0, msg=r_rb)
            self.assertFalse(r_rb["session"]["build"]["sameBuildVerified"])

            c_img, _ = record_image_check_result(
                "stale-link-001",
                image_path=axf,
                project_config_path=proj_cfg,
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_img, 0)

            c_pre, r_pre = check_preflight_flash(
                "stale-link-001",
                requested_flash_owner="serial-agent-keil",
                explicit_data_home=data_home.as_posix(),
            )
            self.assertEqual(c_pre, 1)
            self.assertFalse(r_pre["allowedToFlash"])
            self.assertTrue(any("sameBuildVerified" in msg for msg in r_pre["reasons"]))

    def test_cli_subprocesses_session_lifecycle_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_home = root / "fd_home"
            proj_cfg = root / "debug/project.json"
            _write_project_json(proj_cfg)
            session_script = str(SCRIPTS_DIR / "session_record.py")

            r_cre = subprocess.run(
                [
                    sys.executable,
                    session_script,
                    "--data-home",
                    data_home.as_posix(),
                    "--json",
                    "create",
                    "--project",
                    proj_cfg.as_posix(),
                    "--station",
                    "bench-cli",
                    "--session-id",
                    "cli-001",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r_cre.returncode, 0, msg=r_cre.stdout + r_cre.stderr)

            # Begin operation via CLI without finish -> show via CLI must exit 3 (UNKNOWN/recoveryRequired)
            r_bg = subprocess.run(
                [
                    sys.executable,
                    session_script,
                    "--data-home",
                    data_home.as_posix(),
                    "--json",
                    "begin-op",
                    "--session",
                    "cli-001",
                    "--op-type",
                    "flash",
                    "--owner",
                    "serial-agent-keil",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r_bg.returncode, 0, msg=r_bg.stdout + r_bg.stderr)

            r_sh = subprocess.run(
                [
                    sys.executable,
                    session_script,
                    "--data-home",
                    data_home.as_posix(),
                    "--json",
                    "show",
                    "--session",
                    "cli-001",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r_sh.returncode, 3)
            self.assertTrue(json.loads(r_sh.stdout)["recoveryRequired"])

    def test_p2d2_files_sanitized_no_trailing_whitespace_and_workflow_integrated(self) -> None:
        win_drive_pat = re.compile(r"\b[A-Za-z]:" + r"\\")
        trailing_ws_pat = re.compile(r"[ \t]+$", re.MULTILINE)
        checked_paths = [
            ROOT_DIR / "scripts/check_flash_image.py",
            ROOT_DIR / "scripts/session_record.py",
            ROOT_DIR / "scripts/keil_build.py",
            ROOT_DIR / "skills/firmware-debug-workflow/SKILL.md",
            ROOT_DIR / "skills/firmware-debug-workflow/references/evidence-routing.md",
            ROOT_DIR / "README.md",
            ROOT_DIR / "CHANGELOG.md",
            ROOT_DIR / "docs/verification-matrix.md",
            ROOT_DIR / "tests/test_flash_image_and_session_record.py",
        ]
        for path in checked_paths:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(win_drive_pat.search(text), msg=f"Windows drive path leaked in {path}")
            self.assertIsNone(trailing_ws_pat.search(text), msg=f"Trailing whitespace found in {path}")

        wf_text = (ROOT_DIR / "skills/firmware-debug-workflow/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("check_flash_image.py", wf_text)
        self.assertIn("session_record.py", wf_text)
        gdb_text = (ROOT_DIR / "skills/firmware-debug-gdb/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("probe test", gdb_text.lower())
        self.assertIn("preserve attach", gdb_text.lower())


if __name__ == "__main__":
    unittest.main()
