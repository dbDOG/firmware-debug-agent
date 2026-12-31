"""Regression tests for workspace confinement, multi-target binding, user-program gating, and symbol trust.

Uses independent synthetic Cortex-M4 targets (GENERIC_CM4_DEMO, RevA/RevB, 256 KiB Flash layout).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

WINDOWS_DRIVE_RE = re.compile(r"\b[A-Za-z]:\\")
TRAILING_WS_RE = re.compile(r"[ \t]+$", re.MULTILINE)

import check_symbols  # noqa: E402
import deploy_external_skills as des  # noqa: E402
import firmware_debug_paths as fdp  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_variant_elf32(
    path: Path,
    marker_text: str,
    *,
    paddr: int = 0x08004000,
    with_dwarf: bool = True,
) -> str:
    """Create a minimal valid ARM ELF32 file with Thumb entry, variant marker payload, and optional DWARF sections."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ehdr_size = 52
    phdr_size = 32
    shdr_size = 40

    payload = b"\x00\x00\x01\x20\xe1\x41\x00\x08" + marker_text.encode("utf-8") + b"\x00" * 16
    load_offset = ehdr_size + phdr_size
    blob = bytearray(load_offset)
    blob.extend(payload)

    shstr_names = [b"", b".text", b".shstrtab"]
    if with_dwarf:
        shstr_names.extend([b".debug_info", b".debug_line", b".debug_abbrev"])

    shstrtab = bytearray()
    name_offsets: dict[bytes, int] = {}
    for name in shstr_names:
        name_offsets[name] = len(shstrtab)
        shstrtab.extend(name + b"\x00")

    shstr_offset = len(blob)
    blob.extend(shstrtab)
    while len(blob) % 4 != 0:
        blob.append(0)

    shoff = len(blob)
    sections = [
        (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        (name_offsets[b".text"], 1, 0x6, paddr, load_offset, len(payload), 0, 0, 4, 0),
        (name_offsets[b".shstrtab"], 3, 0, 0, shstr_offset, len(shstrtab), 0, 0, 1, 0),
    ]
    if with_dwarf:
        for dname in (b".debug_info", b".debug_line", b".debug_abbrev"):
            sections.append((name_offsets[dname], 1, 0, 0, load_offset, 4, 0, 0, 1, 0))

    for sec in sections:
        blob.extend(struct.pack("<IIIIIIIIII", *sec))

    e_entry = paddr + 0x101  # Thumb bit set
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2,  # ET_EXEC
        40,  # EM_ARM
        1,
        e_entry,
        ehdr_size,
        shoff,
        0x05000000,
        ehdr_size,
        phdr_size,
        1,
        shdr_size,
        len(sections),
        2,
    )
    phdr = struct.pack(
        "<IIIIIIII",
        1,  # PT_LOAD
        load_offset,
        paddr,
        paddr,
        len(payload),
        len(payload) + 64,
        0x5,
        4,
    )
    blob[0:ehdr_size] = ehdr
    blob[ehdr_size : ehdr_size + phdr_size] = phdr

    data = bytes(blob)
    path.write_bytes(data)
    return _sha256_bytes(data)


def _ihex_line(rec_type: int, addr16: int, payload: bytes) -> str:
    body = bytes([len(payload), (addr16 >> 8) & 0xFF, addr16 & 0xFF, rec_type]) + payload
    cksum = (-sum(body)) & 0xFF
    return ":" + body.hex().upper() + f"{cksum:02X}"


def _write_ihex(path: Path, base_addr: int, payload: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        _ihex_line(0x04, 0x0000, struct.pack(">H", (base_addr >> 16) & 0xFFFF)),
        _ihex_line(0x00, base_addr & 0xFFFF, payload),
        ":00000001FF",
    ]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="ascii")
    return _sha256_bytes(text.encode("ascii"))


def _write_uvprojx(
    path: Path,
    *,
    target_name: str = "Demo_App",
    device: str = "GENERIC_CM4_DEMO",
    output_dir: str = "./objects/",
    output_name: str = "demo_app",
    before_make_cmd: str | None = None,
    after_make_cmd: str | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    before_run = "1" if before_make_cmd else "0"
    before_name = before_make_cmd or ""
    after_run = "1" if after_make_cmd else "0"
    after_name = after_make_cmd or ""
    xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<Project>
  <SchemaVersion>2.1</SchemaVersion>
  <Targets>
    <Target>
      <TargetName>{target_name}</TargetName>
      <TargetOption>
        <TargetCommonOption>
          <Device>{device}</Device>
          <Vendor>GenericSilicon</Vendor>
          <Cpu>IRAM(0x20000000,0x10000) IROM(0x08000000,0x40000) CPUTYPE("Cortex-M4") FPU2</Cpu>
          <OutputDirectory>{output_dir}</OutputDirectory>
          <OutputName>{output_name}</OutputName>
          <HexSelection>1</HexSelection>
          <BeforeCompile><RunUserProg1>0</RunUserProg1><RunUserProg2>0</RunUserProg2></BeforeCompile>
          <BeforeMake><RunUserProg1>{before_run}</RunUserProg1><UserProg1Name>{before_name}</UserProg1Name><RunUserProg2>0</RunUserProg2></BeforeMake>
          <AfterMake><RunUserProg1>{after_run}</RunUserProg1><UserProg1Name>{after_name}</UserProg1Name><RunUserProg2>0</RunUserProg2></AfterMake>
        </TargetCommonOption>
        <TargetArmAds>
          <ArmAdsMisc>
            <ARM_Compiler>5</ARM_Compiler>
          </ArmAdsMisc>
        </TargetArmAds>
      </TargetOption>
    </Target>
  </Targets>
</Project>
"""
    path.write_text(xml, encoding="utf-8")


def _write_profile(
    path: Path,
    *,
    ws: Path,
    project_id: str,
    hw_rev: str,
    image_role: str,
    keil_rel: str,
    target_name: str,
    symbol_rel: str,
    flash_rel: str,
    exp_sym_sha: str | None,
    exp_flash_sha: str | None,
    required_markers: list[str] | None = None,
    forbidden_markers: list[str] | None = None,
    allowed_ranges: list[dict[str, str]] | None = None,
    protected_ranges: list[dict[str, str]] | None = None,
    default_flash_allowed: bool | None = None,
    source_freshness: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rel_cfg = path.resolve().relative_to(ws.resolve()).as_posix()
    build_sec: dict[str, object] = {
        "system": "keil",
        "projectFile": keil_rel,
        "targetName": target_name,
        "imageRole": image_role,
        "symbolFile": symbol_rel,
        "flashArtifact": flash_rel,
        "expectedSymbolSha256": exp_sym_sha,
        "expectedFlashArtifactSha256": exp_flash_sha,
    }
    if source_freshness is not None:
        build_sec["sourceFreshnessStatus"] = source_freshness
    if required_markers is not None or forbidden_markers is not None:
        build_sec["artifactChecks"] = {
            "requiredMarkers": required_markers or [],
            "forbiddenMarkers": forbidden_markers or [],
        }

    flash_sec: dict[str, object] = {
        "owner": "serial-agent-keil",
        "requireVerify": True,
        "allowedRanges": allowed_ranges
        or [{"name": "app_slot", "start": "0x08004000", "size": "0x0003C000"}],
        "protectedRanges": protected_ranges
        or [{"name": "bootloader", "start": "0x08000000", "size": "0x00004000"}],
    }
    if default_flash_allowed is not None:
        flash_sec["defaultFlashAllowed"] = default_flash_allowed

    payload = {
        "schemaVersion": 2,
        "projectId": project_id,
        "target": {
            "device": "GENERIC_CM4_DEMO",
            "architecture": "cortex-m4",
            "hardwareRevision": hw_rev,
        },
        "build": build_sec,
        "binding": {
            "workspaceRoot": ws.resolve().as_posix(),
            "projectConfigPath": rel_cfg,
            "keilProjectFile": keil_rel,
            "targetName": target_name,
            "device": "GENERIC_CM4_DEMO",
            "hardwareRevision": hw_rev,
            "imageRole": image_role,
        },
        "flash": flash_sec,
        "evidence": {"channels": ["uart", "gdb"], "prefer": ["uart", "gdb"]},
        "debug": {
            "defaultIntent": "preserve-attach",
            "allowAutoReset": False,
            "haltSafetyPolicy": "confirm-before-halt",
            "exitPolicy": "leave-halted",
            "entrySymbol": "main",
        },
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _write_station(
    data_home: Path,
    station_id: str,
    *,
    gdb_path: Path | None = None,
    keil_path: Path | None = None,
    jlink_dir: Path | None = None,
) -> Path:
    stations_dir = data_home / "stations"
    stations_dir.mkdir(parents=True, exist_ok=True)
    p = stations_dir / f"{station_id}.json"
    cfg = {
        "schemaVersion": 2,
        "stationId": station_id,
        "probe": {
            "provider": "jlink",
            "interface": "SWD",
            "speedKHz": 1000,
            "selection": "auto-if-single",
            "serialNumber": None,
        },
        "uart": {"port": "COM_UNSET", "baudRate": 115200},
        "gdbServer": {"host": "localhost", "port": 2331, "rttTelnetPort": 19021},
        "tools": {
            "gdbPath": gdb_path.as_posix() if gdb_path else (data_home / "missing-gdb.exe").as_posix(),
            "keilPath": keil_path.as_posix() if keil_path else (data_home / "missing-UV4.exe").as_posix(),
            "jlinkInstallDir": jlink_dir.as_posix() if jlink_dir else (data_home / "missing-jlink").as_posix(),
        },
        "preflight": {
            "requireOfficialProbe": False,
            "requireSerialNumber": False,
            "allowUnknownHardwareVersion": False,
        },
    }
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def _run_script(script_name: str, args: list[str], *, cwd: Path | None = None) -> tuple[int, dict]:
    cmd = [sys.executable, str(SCRIPTS_DIR / script_name), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    out = proc.stdout.strip()
    data = json.loads(out) if out.startswith("{") else {"rawStdout": out, "rawStderr": proc.stderr}
    return proc.returncode, data


class TestSecurityBoundariesAndBinding(unittest.TestCase):
    def _build_dual_variant_workspace(self, root: Path) -> dict[str, object]:
        ws = root / "demo_dual_rev_ws"
        ws.mkdir(parents=True, exist_ok=True)

        # RevA App
        ra_dir = ws / "fw_rev_a"
        ra_uv = ra_dir / "demo_app.uvprojx"
        _write_uvprojx(ra_uv, target_name="Demo_App", output_dir="./objects/", output_name="demo_app")
        ra_axf = ra_dir / "objects" / "demo_app.axf"
        ra_hex = ra_dir / "objects" / "demo_app.hex"
        ra_axf_sha = _write_variant_elf32(ra_axf, "sensor_alpha_rev_a", paddr=0x08004000)
        ra_hex_sha = _write_ihex(ra_hex, 0x08004000, b"REVA_APP_IMAGE_DATA")

        # RevB App
        rb_dir = ws / "fw_rev_b"
        rb_uv = rb_dir / "demo_app.uvprojx"
        _write_uvprojx(rb_uv, target_name="Demo_App", output_dir="./objects/", output_name="demo_app")
        rb_axf = rb_dir / "objects" / "demo_app.axf"
        rb_hex = rb_dir / "objects" / "demo_app.hex"
        rb_axf_sha = _write_variant_elf32(rb_axf, "sensor_beta_rev_b", paddr=0x08004000)
        rb_hex_sha = _write_ihex(rb_hex, 0x08004000, b"REVB_APP_IMAGE_DATA")

        # RevA Bootloader
        ba_dir = ws / "fw_rev_a_boot"
        ba_uv = ba_dir / "demo_boot.uvprojx"
        _write_uvprojx(
            ba_uv,
            target_name="Demo_Bootloader",
            output_dir="./objects/",
            output_name="demo_boot",
        )
        ba_axf = ba_dir / "objects" / "demo_boot.axf"
        ba_hex = ba_dir / "objects" / "demo_boot.hex"
        ba_axf_sha = _write_variant_elf32(ba_axf, "rev_a_bootloader", paddr=0x08000000)
        ba_hex_sha = _write_ihex(ba_hex, 0x08000000, b"REVA_BOOT_IMAGE")

        ra_cfg = _write_profile(
            ws / "debug" / "targets" / "rev-a-app.json",
            ws=ws,
            project_id="rev-a-app",
            hw_rev="RevA",
            image_role="app",
            keil_rel="fw_rev_a/demo_app.uvprojx",
            target_name="Demo_App",
            symbol_rel="fw_rev_a/objects/demo_app.axf",
            flash_rel="fw_rev_a/objects/demo_app.hex",
            exp_sym_sha=ra_axf_sha,
            exp_flash_sha=ra_hex_sha,
            required_markers=["sensor_alpha", "rev_a"],
            forbidden_markers=["sensor_beta", "rev_b"],
            default_flash_allowed=True,
            source_freshness="STALE_VS_HEAD",
        )
        rb_cfg = _write_profile(
            ws / "debug" / "targets" / "rev-b-app.json",
            ws=ws,
            project_id="rev-b-app",
            hw_rev="RevB",
            image_role="app",
            keil_rel="fw_rev_b/demo_app.uvprojx",
            target_name="Demo_App",
            symbol_rel="fw_rev_b/objects/demo_app.axf",
            flash_rel="fw_rev_b/objects/demo_app.hex",
            exp_sym_sha=rb_axf_sha,
            exp_flash_sha=rb_hex_sha,
            required_markers=["sensor_beta", "rev_b"],
            forbidden_markers=["sensor_alpha", "rev_a"],
            default_flash_allowed=True,
        )
        ba_cfg = _write_profile(
            ws / "debug" / "targets" / "rev-a-boot.json",
            ws=ws,
            project_id="rev-a-boot",
            hw_rev="RevA",
            image_role="bootloader",
            keil_rel="fw_rev_a_boot/demo_boot.uvprojx",
            target_name="Demo_Bootloader",
            symbol_rel="fw_rev_a_boot/objects/demo_boot.axf",
            flash_rel="fw_rev_a_boot/objects/demo_boot.hex",
            exp_sym_sha=ba_axf_sha,
            exp_flash_sha=ba_hex_sha,
            allowed_ranges=[{"name": "bootloader", "start": "0x08000000", "size": "0x00004000"}],
            protected_ranges=[{"name": "app_slot", "start": "0x08004000", "size": "0x0003C000"}],
            default_flash_allowed=False,
        )
        return {
            "ws": ws,
            "ra_axf": ra_axf,
            "ra_hex": ra_hex,
            "rb_axf": rb_axf,
            "rb_hex": rb_hex,
            "ba_axf": ba_axf,
            "ra_cfg": ra_cfg,
            "rb_cfg": rb_cfg,
            "ba_cfg": ba_cfg,
        }

    def test_01_cross_version_axf_blocked_and_bootloader_default_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._build_dual_variant_workspace(Path(td))
            ws = env["ws"]

            code, res_ok = _run_script(
                "check_flash_image.py",
                ["--image", str(env["ra_axf"]), "--project", str(env["ra_cfg"]), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(code, 0)
            self.assertEqual(res_ok["status"], "PASS")

            code, res_cross = _run_script(
                "check_flash_image.py",
                ["--image", str(env["ra_axf"]), "--project", str(env["rb_cfg"]), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(code, 1)
            self.assertEqual(res_cross["status"], "BLOCKED")
            issue_codes = {item["code"] for item in res_cross["issues"]}
            self.assertIn("ARTIFACT_PATH_MISMATCH", issue_codes)
            self.assertIn("SHA256_MISMATCH", issue_codes)
            self.assertIn("ARTIFACT_MARKER_MISMATCH", issue_codes)

            code, res_boot = _run_script(
                "check_flash_image.py",
                ["--image", str(env["ba_axf"]), "--project", str(env["ba_cfg"]), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(code, 1)
            self.assertEqual(res_boot["status"], "BLOCKED")
            self.assertTrue(res_boot["flashRangeCheckPassed"])
            self.assertIn("BOOTLOADER_FLASH_DISABLED_BY_DEFAULT", {i["code"] for i in res_boot["issues"]})

            code, res_boot_allow = _run_script(
                "check_flash_image.py",
                [
                    "--image",
                    str(env["ba_axf"]),
                    "--project",
                    str(env["ba_cfg"]),
                    "--workspace",
                    str(ws),
                    "--allow-bootloader-flash",
                    "--json",
                ],
            )
            self.assertEqual(code, 0)
            self.assertEqual(res_boot_allow["status"], "PASS")

    def test_02_copied_rev_a_axf_and_hex_into_rev_b_output_path_still_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._build_dual_variant_workspace(Path(td))
            ws = env["ws"]

            shutil.copyfile(env["ra_axf"], env["rb_axf"])
            shutil.copyfile(env["ra_hex"], env["rb_hex"])

            code_axf, res_axf = _run_script(
                "check_flash_image.py",
                ["--image", str(env["rb_axf"]), "--project", str(env["rb_cfg"]), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(code_axf, 1)
            self.assertEqual(res_axf["status"], "BLOCKED")
            axf_codes = {item["code"] for item in res_axf["issues"]}
            self.assertIn("SHA256_MISMATCH", axf_codes)
            self.assertIn("ARTIFACT_MARKER_MISMATCH", axf_codes)

            code_hex, res_hex = _run_script(
                "check_flash_image.py",
                ["--image", str(env["rb_hex"]), "--project", str(env["rb_cfg"]), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(code_hex, 1)
            self.assertEqual(res_hex["status"], "BLOCKED")
            self.assertIn("SHA256_MISMATCH", {item["code"] for item in res_hex["issues"]})

    def test_03_multi_profile_directory_blocks_implicit_fallback_everywhere(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._build_dual_variant_workspace(root)
            ws: Path = env["ws"]
            data_home = root / "data_home"
            fake_gdb = root / "stub_gdb.exe"
            fake_gdb.write_bytes(b"MZ")
            fake_uv4 = root / "UV4.exe"
            fake_uv4.write_bytes(b"MZ")
            _write_station(data_home, "st-multi", gdb_path=fake_gdb, keil_path=fake_uv4)

            shutil.copyfile(env["ra_cfg"], ws / "debug" / "project.json")

            c_disc, r_disc = _run_script("discover_project.py", ["--workspace", str(ws), "--json"])
            self.assertNotEqual(c_disc, 0)
            self.assertEqual(r_disc["status"], "AMBIGUOUS_TARGET_PROFILE")
            self.assertTrue(r_disc.get("legacyFallbackDisabled"))

            c_kb, r_kb = _run_script(
                "keil_build.py",
                [
                    "--workspace",
                    str(ws),
                    "--station",
                    "st-multi",
                    "--data-home",
                    str(data_home),
                    "--dry-run",
                    "--json",
                ],
            )
            self.assertNotEqual(c_kb, 0)
            self.assertEqual(r_kb["status"], "AMBIGUOUS_TARGET_PROFILE")

            c_img, r_img = _run_script(
                "check_flash_image.py",
                ["--image", str(env["ra_axf"]), "--workspace", str(ws), "--json"],
            )
            self.assertNotEqual(c_img, 0)
            self.assertEqual(r_img["status"], "AMBIGUOUS_TARGET_PROFILE")

            c_st, r_st = _run_script(
                "check_station.py",
                ["--station", "st-multi", "--data-home", str(data_home), "--intent", "preserve-attach", "--json"],
                cwd=ws,
            )
            self.assertNotEqual(c_st, 0)
            self.assertTrue(any("AMBIGUOUS_TARGET_PROFILE" in b for b in r_st.get("blockingReasons", [])))

            c_sess, r_sess = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "create",
                    "--workspace",
                    str(ws),
                    "--station",
                    "st-multi",
                ],
            )
            self.assertNotEqual(c_sess, 0)
            self.assertEqual(r_sess["code"], "AMBIGUOUS_TARGET_PROFILE")

            c_ok, r_ok = _run_script(
                "discover_project.py",
                ["--workspace", str(ws), "--project-config", str(env["ra_cfg"]), "--json"],
            )
            self.assertEqual(c_ok, 0)
            self.assertEqual(r_ok["status"], "READY")

    def test_04_session_reuse_across_profiles_or_workspaces_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env1 = self._build_dual_variant_workspace(root / "repo1")
            env2 = self._build_dual_variant_workspace(root / "repo2")
            data_home = root / "data_home"
            _write_station(data_home, "st-bind")

            c_create, r_create = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "create",
                    "--workspace",
                    str(env1["ws"]),
                    "--project",
                    str(env1["ra_cfg"]),
                    "--station",
                    "st-bind",
                    "--session-id",
                    "sess-reva-bound",
                ],
            )
            self.assertEqual(c_create, 0, msg=r_create)
            self.assertEqual(r_create["status"], "SUCCESS")

            build_json = root / "build.json"
            build_json.write_text(
                json.dumps(
                    {
                        "status": "OK",
                        "projectFile": "fw_rev_b/demo_app.uvprojx",
                        "targetName": "Demo_App",
                        "provenance": {
                            "buildEngine": "local-uv4-cli",
                            "projectFile": "fw_rev_b/demo_app.uvprojx",
                            "targetName": "Demo_App",
                            "symbolFile": "fw_rev_b/objects/demo_app.axf",
                            "symbolSha256": "0" * 64,
                            "flashArtifact": "fw_rev_b/objects/demo_app.hex",
                            "flashArtifactSha256": "1" * 64,
                            "sameBuildVerified": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            c_rb, r_rb = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "record-build",
                    "--session",
                    "sess-reva-bound",
                    "--build-json",
                    str(build_json),
                    "--workspace",
                    str(env1["ws"]),
                    "--project",
                    str(env1["rb_cfg"]),
                ],
            )
            self.assertEqual(c_rb, 1)
            self.assertEqual(r_rb["code"], "TARGET_BINDING_MISMATCH")

            c_ri, r_ri = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "record-image-check",
                    "--session",
                    "sess-reva-bound",
                    "--image",
                    str(env1["rb_axf"]),
                    "--project",
                    str(env1["rb_cfg"]),
                ],
            )
            self.assertEqual(c_ri, 1)
            self.assertEqual(r_ri["code"], "TARGET_BINDING_MISMATCH")

            c_pf1, r_pf1 = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-flash",
                    "--session",
                    "sess-reva-bound",
                    "--flash-owner",
                    "serial-agent-keil",
                    "--workspace",
                    str(env1["ws"]),
                    "--project",
                    str(env1["rb_cfg"]),
                ],
            )
            self.assertEqual(c_pf1, 1)
            self.assertEqual(r_pf1["status"], "BLOCKED")

            c_pf2, r_pf2 = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-flash",
                    "--session",
                    "sess-reva-bound",
                    "--flash-owner",
                    "serial-agent-keil",
                    "--workspace",
                    str(env2["ws"]),
                    "--project",
                    str(env2["ra_cfg"]),
                ],
            )
            self.assertEqual(c_pf2, 1)
            self.assertEqual(r_pf2["status"], "BLOCKED")

            c_pg, r_pg = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-gdb",
                    "--session",
                    "sess-reva-bound",
                    "--workspace",
                    str(env2["ws"]),
                    "--project",
                    str(env2["ra_cfg"]),
                    "--raw-hardware-only",
                ],
            )
            self.assertEqual(c_pg, 1)
            self.assertEqual(r_pg["status"], "BLOCKED")

    def test_05_ntfs_junction_escape_and_agent_repo_hardlink_blocked_while_preserving_readonly_links(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root / "outside_secret"
            outside.mkdir(parents=True)
            _write_uvprojx(outside / "secret.uvprojx", target_name="EvilTarget")
            env = self._build_dual_variant_workspace(root)
            ws: Path = env["ws"]

            junc = ws / "escape_junc"
            if os.name == "nt":
                mk = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc), str(outside)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(mk.returncode, 0, msg=mk.stderr + mk.stdout)
            else:
                junc.symlink_to(outside, target_is_directory=True)

            chk_junc = fdp.check_confined_path(
                junc / "secret.uvprojx",
                [ws],
                workspace_root=ws,
                reject_reparse_in_workspace=True,
            )
            self.assertFalse(chk_junc["ok"])
            self.assertEqual(chk_junc["code"], "REPARSE_ESCAPE_BLOCKED")

            c_disc, r_disc = _run_script(
                "discover_project.py",
                ["--workspace", str(ws), "--project-config", str(env["ra_cfg"]), "--json"],
            )
            self.assertEqual(c_disc, 0)
            discovered_files = [p["projectFile"] for p in r_disc["projects"]]
            self.assertFalse(any("escape_junc" in p or "secret.uvprojx" in p for p in discovered_files))

            chk_agent = fdp.check_confined_path(
                REPO_ROOT / "scripts" / "keil_build.py",
                [REPO_ROOT, ws],
                deny_agent_write=True,
            )
            self.assertFalse(chk_agent["ok"])
            self.assertEqual(chk_agent["code"], "AGENT_REPO_WRITE_BLOCKED")

            mock_agent = root / "mock_agent_repo"
            mock_skill = mock_agent / "skills" / "demo" / "SKILL.md"
            mock_skill.parent.mkdir(parents=True)
            mock_skill.write_text("# read-only source skill\n", encoding="utf-8")
            alias_link = ws / "alias_skill.md"
            os.link(str(mock_skill), str(alias_link))
            chk_hardlink = fdp.check_confined_path(
                alias_link,
                [ws],
                workspace_root=ws,
                agent_root=mock_agent,
                deny_agent_write=True,
            )
            self.assertFalse(chk_hardlink["ok"])
            self.assertEqual(chk_hardlink["code"], "AGENT_REPO_WRITE_BLOCKED")

            mock_src = root / "mock_agent_src"
            shutil.copytree(REPO_ROOT / "skills", mock_src / "skills")
            shutil.copytree(
                REPO_ROOT / "scripts",
                mock_src / "scripts",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            target_ext = root / "ext_fw_repo"
            target_ext.mkdir(parents=True)
            data_home = root / "ext_data"
            data_home.mkdir(parents=True)
            _write_station(data_home, "st-ext")
            c_dep, r_dep = des.deploy_external_repo(
                target_ext,
                firmware_debug_home=str(data_home),
                default_station="st-ext",
                skills_src_dir=mock_src / "skills",
                scripts_src_dir=mock_src / "scripts",
            )
            self.assertEqual(c_dep, 0, msg=r_dep)
            c_ver, r_ver = des.verify_external_repo(
                target_ext,
                skills_src_dir=mock_src / "skills",
                scripts_src_dir=mock_src / "scripts",
            )
            self.assertEqual(c_ver, 0, msg=r_ver)
            self.assertEqual(r_ver["status"], "OK")

            deployed_skill = target_ext / ".agents" / "skills" / "firmware-debug-workflow" / "SKILL.md"
            chk_deployed_write = fdp.check_confined_path(
                deployed_skill,
                [target_ext],
                workspace_root=target_ext,
                agent_root=mock_src,
                deny_agent_write=True,
            )
            self.assertFalse(chk_deployed_write["ok"])
            self.assertEqual(chk_deployed_write["code"], "AGENT_REPO_WRITE_BLOCKED")

    def test_06_chinese_spaces_and_mixed_case_windows_paths_supported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "通用 固件 示例 RevA Project"
            fw_dir = ws / "Firmware Dir" / "示例 RevA App"
            _write_uvprojx(fw_dir / "demo_app.uvprojx", output_dir="./Objects/", output_name="App_CN")
            axf = fw_dir / "Objects" / "App_CN.axf"
            axf_sha = _write_variant_elf32(axf, "sensor_alpha_cn", paddr=0x08004000)

            cfg = _write_profile(
                ws / "debug" / "targets" / "rev-a-app.json",
                ws=ws,
                project_id="cn-rev-a",
                hw_rev="RevA",
                image_role="app",
                keil_rel="Firmware Dir/示例 RevA App/demo_app.uvprojx",
                target_name="Demo_App",
                symbol_rel=(
                    "firmware dir/示例 RevA App/objects/App_CN.axf"
                    if os.name == "nt"
                    else "Firmware Dir/示例 RevA App/Objects/App_CN.axf"
                ),
                flash_rel=(
                    "firmware dir/示例 RevA App/objects/App_CN.hex"
                    if os.name == "nt"
                    else "Firmware Dir/示例 RevA App/Objects/App_CN.hex"
                ),
                exp_sym_sha=axf_sha,
                exp_flash_sha=None,
            )
            data_home = root / "数据目录 01"
            station_path = _write_station(data_home, "工位 01")
            self.assertEqual(fdp.validate_safe_identifier("工位 01", "stationId"), "工位 01")

            c_val, r_val = _run_script(
                "validate_configs.py",
                ["--project", str(cfg), "--station", str(station_path), "--json"],
            )
            self.assertEqual(c_val, 0, msg=r_val)
            self.assertTrue(r_val["valid"])

            c_img, r_img = _run_script(
                "check_flash_image.py",
                ["--image", str(axf), "--project", str(cfg), "--workspace", str(ws), "--json"],
            )
            self.assertEqual(c_img, 0, msg=r_img)
            self.assertEqual(r_img["status"], "PASS")

            c_sess, r_sess = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "create",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(cfg),
                    "--station",
                    "工位 01",
                    "--session-id",
                    "会话 RevA 测试",
                ],
            )
            self.assertEqual(c_sess, 0, msg=r_sess)
            self.assertEqual(r_sess["status"], "SUCCESS")

    def test_07_session_id_traversal_and_parent_env_climb_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_home = root / "data_home"
            data_home.mkdir(parents=True)

            for bad_id in ("../../evil", "../escape", "sub/dir", "sub\\dir", ".hidden", "dot.", "a:b"):
                with self.assertRaises(ValueError):
                    fdp.validate_safe_identifier(bad_id, "sessionId")
                c_bad, r_bad = _run_script(
                    "session_record.py",
                    ["--data-home", str(data_home), "--json", "show", "--session", bad_id],
                )
                self.assertEqual(c_bad, 1, msg=r_bad)
                self.assertEqual(r_bad.get("code"), "PATH_TRAVERSAL_REJECTED")

            decoy_env = root / ".agents" / "firmware-debug-env.json"
            decoy_env.parent.mkdir(parents=True)
            decoy_env.write_text(
                json.dumps({"firmwareDebugHome": (root / "evil_home").as_posix()}),
                encoding="utf-8",
            )
            child_repo = root / "child_repo"
            (child_repo / ".git").mkdir(parents=True)
            nested_dir = child_repo / "sub" / "deep"
            nested_dir.mkdir(parents=True)

            self.assertIsNone(fdp.find_local_env_file(nested_dir, stop_root=child_repo))
            self.assertIsNone(fdp.find_local_env_file(nested_dir))

            c_paths, r_paths = _run_script(
                "firmware_debug_paths.py",
                ["--workspace", str(child_repo), "--json"],
                cwd=nested_dir,
            )
            self.assertEqual(c_paths, 0, msg=r_paths)
            self.assertIsNone(r_paths["localEnvFile"])
            self.assertNotEqual(r_paths["source"], "local-env")

    def test_08_keil_user_programs_blocked_by_default_and_flagged_when_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws_userprog"
            uv = ws / "proj" / "app.uvprojx"
            _write_uvprojx(uv, before_make_cmd="cmd /c echo before", after_make_cmd="cmd /c echo after")
            _write_variant_elf32(ws / "proj" / "objects" / "demo_app.axf", "rev_a_up")
            cfg = _write_profile(
                ws / "debug" / "targets" / "app.json",
                ws=ws,
                project_id="up-app",
                hw_rev="RevA",
                image_role="app",
                keil_rel="proj/app.uvprojx",
                target_name="Demo_App",
                symbol_rel="proj/objects/demo_app.axf",
                flash_rel="proj/objects/demo_app.hex",
                exp_sym_sha=None,
                exp_flash_sha=None,
            )
            data_home = root / "data_home"
            fake_uv4 = root / "UV4.exe"
            fake_uv4.write_bytes(b"MZ")
            _write_station(data_home, "st-up", keil_path=fake_uv4)

            c_disc, r_disc = _run_script(
                "discover_project.py",
                ["--workspace", str(ws), "--project-config", str(cfg), "--json"],
            )
            self.assertEqual(c_disc, 0)
            self.assertTrue(r_disc["selectedTarget"]["userPrograms"]["hasEnabledUserPrograms"])
            self.assertEqual(len(r_disc["selectedTarget"]["userPrograms"]["enabledEntries"]), 2)

            c_blk, r_blk = _run_script(
                "keil_build.py",
                [
                    "--workspace",
                    str(ws),
                    "--project",
                    "proj/app.uvprojx",
                    "--target",
                    "Demo_App",
                    "--project-config",
                    str(cfg),
                    "--station",
                    "st-up",
                    "--data-home",
                    str(data_home),
                    "--dry-run",
                    "--json",
                ],
            )
            self.assertEqual(c_blk, 1, msg=r_blk)
            self.assertEqual(r_blk["status"], "KEIL_USER_PROG_BLOCKED")

            c_ok, r_ok = _run_script(
                "keil_build.py",
                [
                    "--workspace",
                    str(ws),
                    "--project",
                    "proj/app.uvprojx",
                    "--target",
                    "Demo_App",
                    "--project-config",
                    str(cfg),
                    "--station",
                    "st-up",
                    "--data-home",
                    str(data_home),
                    "--allow-user-prog",
                    "--dry-run",
                    "--json",
                ],
            )
            self.assertEqual(c_ok, 0)
            self.assertEqual(r_ok["status"], "DRY_RUN")
            self.assertTrue(r_ok["userProgramExternalResourceRisk"])

    def test_09_symbol_trust_layers_stale_axf_and_preflight_gdb_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._build_dual_variant_workspace(root)
            ws: Path = env["ws"]
            data_home = root / "data_home"
            fake_gdb = root / "arm-none-eabi-gdb.exe"
            fake_gdb.write_bytes(b"MZ")
            _write_station(data_home, "st-sym", gdb_path=fake_gdb)

            fake_gdb_stdout = b'Line 42 of "../src/main.c" starts at address 0x08004100 <main> and ends at 0x08004110.'
            mock_proc = mock.Mock(returncode=0, stdout=fake_gdb_stdout, stderr=b"")
            with mock.patch.object(check_symbols.subprocess, "run", return_value=mock_proc):
                code, sym_rep = check_symbols.verify_symbols(
                    elf_path=env["ra_axf"],
                    symbol="main",
                    gdb_executable=fake_gdb,
                    gdb_source="station:st-sym",
                    project_config_path=env["ra_cfg"],
                    workspace=ws,
                    explicit_data_home=str(data_home),
                    board_firmware_confirmed=False,
                )
            self.assertEqual(code, 0)
            self.assertEqual(sym_rep["status"], "OK")
            self.assertTrue(sym_rep["trustLayers"]["elfDwarfValid"])
            self.assertFalse(sym_rep["trustLayers"]["matchesCurrentSourceBuild"])
            self.assertFalse(sym_rep["trustLayers"]["matchesBoardRunningFirmware"])
            self.assertEqual(sym_rep["symbolTrustState"], "UNTRUSTED")
            self.assertFalse(sym_rep["sourceMappingAllowed"])
            self.assertTrue(sym_rep["rawHardwareInspectionAllowed"])

            c_req, r_req = _run_script(
                "check_symbols.py",
                [
                    "--elf",
                    str(env["ra_axf"]),
                    "--project",
                    str(env["ra_cfg"]),
                    "--workspace",
                    str(ws),
                    "--require-trusted",
                    "--json",
                ],
            )
            self.assertNotEqual(c_req, 0)
            self.assertEqual(r_req["symbolTrustState"], "UNTRUSTED")

            c_sess, r_sess = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "create",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(env["ra_cfg"]),
                    "--station",
                    "st-sym",
                    "--session-id",
                    "sess-sym",
                    "--intent",
                    "preserve-attach",
                ],
            )
            self.assertEqual(c_sess, 0, msg=r_sess)

            c_blk, r_blk = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-gdb",
                    "--session",
                    "sess-sym",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(env["ra_cfg"]),
                    "--symbol-trust",
                    "UNTRUSTED",
                ],
            )
            self.assertEqual(c_blk, 1)
            self.assertEqual(r_blk["status"], "BLOCKED")
            self.assertEqual(r_blk["code"], "UNTRUSTED_SYMBOLS")
            self.assertFalse(r_blk["sourceMappingAllowed"])
            self.assertTrue(r_blk["rawHardwareInspectionAllowed"])

            c_raw, r_raw = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-gdb",
                    "--session",
                    "sess-sym",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(env["ra_cfg"]),
                    "--symbol-trust",
                    "UNTRUSTED",
                    "--raw-hardware-only",
                ],
            )
            self.assertEqual(c_raw, 0)
            self.assertEqual(r_raw["status"], "LIMITED_RAW_HARDWARE_ONLY")
            self.assertFalse(r_raw["sourceMappingAllowed"])
            self.assertTrue(r_raw["rawHardwareInspectionAllowed"])

            with mock.patch.object(check_symbols.subprocess, "run", return_value=mock_proc):
                code_t, sym_trusted = check_symbols.verify_symbols(
                    elf_path=env["rb_axf"],
                    symbol="main",
                    gdb_executable=fake_gdb,
                    gdb_source="station:st-sym",
                    project_config_path=env["rb_cfg"],
                    workspace=ws,
                    explicit_data_home=str(data_home),
                    expected_source_commit="abc1234",
                    current_source_commit="abc1234",
                    board_firmware_confirmed=True,
                    board_identity="uart-banner=DEMO_REVB_1.0",
                )
            self.assertEqual(code_t, 0)
            self.assertEqual(sym_trusted["symbolTrustState"], "TRUSTED")
            self.assertTrue(sym_trusted["sourceMappingAllowed"])

    def test_10_h0_probe_test_regression_and_public_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_home = root / "data_home"
            _write_station(data_home, "st-h0")

            c_h0, r_h0 = _run_script(
                "check_station.py",
                ["--station", "st-h0", "--data-home", str(data_home), "--intent", "probe-test", "--json"],
            )
            self.assertEqual(c_h0, 0, msg=r_h0)
            self.assertIn(r_h0["status"], ("READY", "PORT_OCCUPIED"))

        checked_paths = (
            list((REPO_ROOT / "scripts").glob("*.py"))
            + list((REPO_ROOT / "skills").rglob("*.md"))
            + list((REPO_ROOT / "config").glob("*.json"))
            + list((REPO_ROOT / "tests").glob("*.py"))
            + list((REPO_ROOT / "docs").glob("*.md"))
        )
        for path in checked_paths:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(text), f"Windows drive backslash found in {path.as_posix()}")
            self.assertIsNone(TRAILING_WS_RE.search(text), f"Trailing whitespace found in {path.as_posix()}")

    def test_11_cross_cwd_local_env_station_and_gdb_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._build_dual_variant_workspace(root)
            ws: Path = env["ws"]
            data_home = root / "local_data_home"
            fake_uv4 = root / "UV4.exe"
            fake_uv4.write_bytes(b"MZ")
            if os.name == "nt":
                fake_gdb = root / "arm-none-eabi-gdb.cmd"
                fake_gdb.write_text(
                    '@echo off\r\necho Line 80 of "src/main.c" starts at address 0x8004100 ^<main^> and ends at 0x8004104.\r\nexit /b 0\r\n',
                    encoding="ascii",
                )
            else:
                fake_gdb = root / "arm-none-eabi-gdb"
                fake_gdb.write_text(
                    '#!/usr/bin/env sh\necho \'Line 80 of "src/main.c" starts at address 0x8004100 <main> and ends at 0x8004104.\'\nexit 0\n',
                    encoding="ascii",
                )
                fake_gdb.chmod(0o755)
            _write_station(data_home, "st-cross", gdb_path=fake_gdb, keil_path=fake_uv4)

            env_dir = ws / ".agents"
            env_dir.mkdir(parents=True, exist_ok=True)
            (env_dir / "firmware-debug-env.json").write_text(
                json.dumps({"firmwareDebugHome": data_home.as_posix(), "defaultStation": "st-cross"}),
                encoding="utf-8",
            )

            c_sym, r_sym = _run_script(
                "check_symbols.py",
                ["--elf", str(env["ra_axf"]), "--project", str(env["ra_cfg"]), "--json"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_sym, 0, msg=r_sym)
            self.assertEqual(r_sym["status"], "OK")
            self.assertTrue(r_sym["trustLayers"]["elfDwarfValid"])
            self.assertEqual(r_sym["symbolTrustState"], "UNTRUSTED")
            self.assertFalse(r_sym["sourceMappingAllowed"])
            self.assertTrue(r_sym["rawHardwareInspectionAllowed"])

            c_elf, r_elf = _run_script(
                "check_symbols.py",
                ["--elf", str(env["ra_axf"]), "--json"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_elf, 0, msg=r_elf)
            self.assertEqual(r_elf["status"], "OK")
            self.assertEqual(r_elf["symbolTrustState"], "UNTRUSTED")

            c_val, r_val = _run_script(
                "validate_configs.py",
                ["--project", str(env["ra_cfg"]), "--station", "st-cross", "--json"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_val, 0, msg=r_val)
            self.assertTrue(r_val["valid"])

            c_st, r_st = _run_script(
                "check_station.py",
                ["--project", str(env["ra_cfg"]), "--intent", "probe-test", "--json"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_st, 0, msg=r_st)
            self.assertEqual(r_st["status"], "READY")
            self.assertEqual(r_st["tools"]["gdb"]["status"], "OK")

            c_kb, r_kb = _run_script(
                "keil_build.py",
                ["--workspace", str(ws), "--project-config", str(env["ra_cfg"]), "--dry-run", "--json"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_kb, 0, msg=r_kb)
            self.assertEqual(r_kb["status"], "DRY_RUN")
            self.assertTrue(str(r_kb.get("command", [""])[0]).endswith("UV4.exe"))

            c_sr, r_sr = _run_script(
                "session_record.py",
                ["--json", "create", "--workspace", str(ws), "--project", str(env["ra_cfg"]), "--station", "st-cross"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(c_sr, 0, msg=r_sr)
            self.assertTrue(Path(r_sr["sessionPath"]).is_file())
            self.assertEqual(Path(r_sr["sessionPath"]).resolve().parent, (data_home / "sessions").resolve())

    def test_12_bootloader_offline_pass_does_not_authorize_flash_without_same_build(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._build_dual_variant_workspace(root)
            ws: Path = env["ws"]
            data_home = root / "data_home"
            _write_station(data_home, "st-boot")

            c_img, r_img = _run_script(
                "check_flash_image.py",
                [
                    "--image",
                    str(env["ba_axf"]),
                    "--project",
                    str(env["ba_cfg"]),
                    "--workspace",
                    str(ws),
                    "--allow-bootloader-flash",
                    "--json",
                ],
            )
            self.assertEqual(c_img, 0, msg=r_img)
            self.assertEqual(r_img["status"], "PASS")
            self.assertTrue(r_img["flashRangeCheckPassed"])
            self.assertFalse(r_img["flashAuthorized"])
            self.assertFalse(r_img["hardwareTouched"])

            c_sc, r_sc = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "create",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(env["ba_cfg"]),
                    "--station",
                    "st-boot",
                    "--session-id",
                    "sess-boot-check",
                ],
            )
            self.assertEqual(c_sc, 0, msg=r_sc)

            c_ri, r_ri = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "record-image-check",
                    "--session",
                    "sess-boot-check",
                    "--image",
                    str(env["ba_axf"]),
                    "--project",
                    str(env["ba_cfg"]),
                    "--allow-bootloader-flash",
                ],
            )
            self.assertEqual(c_ri, 0, msg=r_ri)

            c_pf, r_pf = _run_script(
                "session_record.py",
                [
                    "--data-home",
                    str(data_home),
                    "--json",
                    "preflight-flash",
                    "--session",
                    "sess-boot-check",
                    "--flash-owner",
                    "serial-agent-keil",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(env["ba_cfg"]),
                    "--allow-bootloader-flash",
                ],
            )
            self.assertEqual(c_pf, 1)
            self.assertEqual(r_pf["status"], "BLOCKED")
            self.assertFalse(r_pf["allowedToFlash"])


if __name__ == "__main__":
    unittest.main()
