"""Offline unit tests for FIRMWARE_DEBUG_HOME, config validation, station check, and ELF/DWARF checks."""

from __future__ import annotations

import json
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

import check_station  # noqa: E402
import check_symbols  # noqa: E402
import firmware_debug_paths  # noqa: E402
import validate_configs  # noqa: E402


def _build_synthetic_elf32(path: Path, include_dwarf: bool = True, thumb_entry: bool = True) -> Path:
    """Create a valid minimal little-endian ARM ELF32 file in a temp path for offline tests."""
    sec_names = ["", ".shstrtab", ".text"]
    if include_dwarf:
        sec_names.extend([".debug_info", ".debug_line", ".debug_abbrev"])

    strtab = bytearray()
    offsets: dict[str, int] = {}
    for name in sec_names:
        offsets[name] = len(strtab)
        strtab.extend(name.encode("ascii") + b"\x00")

    ehdr_size = 52
    shdr_size = 40
    strtab_offset = ehdr_size
    strtab_len = len(strtab)
    pad_len = (4 - (strtab_len % 4)) % 4
    text_offset = strtab_offset + strtab_len + pad_len
    text_bytes = b"\x00\xbf\x70\x47"  # NOP; BX LR (Thumb)
    shoff = text_offset + len(text_bytes)

    e_entry = 0x08004101 if thumb_entry else 0x08004100
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\x00" * 8,
        2,          # ET_EXEC
        40,         # EM_ARM
        1,          # EV_CURRENT
        e_entry,
        0,          # e_phoff
        shoff,
        0x05000000, # ARM EABI5
        ehdr_size,
        0,
        0,
        shdr_size,
        len(sec_names),
        1,          # .shstrtab index
    )

    shdrs = bytearray()
    for name in sec_names:
        if name == "":
            sh_type, sh_flags, sh_addr, sh_off, sh_sz = 0, 0, 0, 0, 0
        elif name == ".shstrtab":
            sh_type, sh_flags, sh_addr, sh_off, sh_sz = 3, 0, 0, strtab_offset, strtab_len
        elif name == ".text":
            sh_type, sh_flags, sh_addr, sh_off, sh_sz = 1, 6, 0x08004100, text_offset, len(text_bytes)
        else:
            sh_type, sh_flags, sh_addr, sh_off, sh_sz = 1, 0, 0, text_offset, 4
        shdrs.extend(
            struct.pack(
                "<IIIIIIIIII",
                offsets[name],
                sh_type,
                sh_flags,
                sh_addr,
                sh_off,
                sh_sz,
                0,
                0,
                4,
                0,
            )
        )

    blob = ehdr + bytes(strtab) + (b"\x00" * pad_len) + text_bytes + bytes(shdrs)
    path.write_bytes(blob)
    return path


class TestConfigsAndScripts(unittest.TestCase):
    def test_firmware_debug_home_resolution_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            explicit = tmp_path / "explicit-root"
            env_dir = tmp_path / "env-root"
            fake_home = tmp_path / "user-home"

            resolved, src = firmware_debug_paths.resolve_firmware_debug_home(
                explicit_dir=str(explicit),
                env={"FIRMWARE_DEBUG_HOME": str(env_dir)},
                home_dir=fake_home,
            )
            self.assertEqual(src, "explicit")
            self.assertEqual(resolved, explicit.resolve(strict=False))

            resolved, src = firmware_debug_paths.resolve_firmware_debug_home(
                explicit_dir=None,
                env={"FIRMWARE_DEBUG_HOME": str(env_dir)},
                home_dir=fake_home,
            )
            self.assertEqual(src, "env")
            self.assertEqual(resolved, env_dir.resolve(strict=False))

            resolved, src = firmware_debug_paths.resolve_firmware_debug_home(
                explicit_dir="  ",
                env={},
                home_dir=fake_home,
            )
            self.assertEqual(src, "default")
            self.assertEqual(resolved, (fake_home / ".firmware-debug").resolve(strict=False))

            layout = firmware_debug_paths.get_data_layout(env_dir, create=True)
            for name in ("stations", "sessions", "logs", "tmp"):
                self.assertTrue(layout[name].is_dir())

    def test_example_configs_validate_cleanly(self) -> None:
        proj = json.loads((REPO_ROOT / "config" / "project.example.json").read_text(encoding="utf-8"))
        stat = json.loads((REPO_ROOT / "config" / "station.example.json").read_text(encoding="utf-8"))
        sess = json.loads((REPO_ROOT / "config" / "session-record.example.json").read_text(encoding="utf-8"))

        proj_res = validate_configs.validate_project_config(proj)
        stat_res = validate_configs.validate_station_config(stat)
        sess_res = validate_configs.validate_session_record(sess)

        self.assertEqual(proj_res["errors"], [])
        self.assertEqual(stat_res["errors"], [])
        self.assertEqual(sess_res["errors"], [])
        self.assertTrue(any("placeholder" in w for w in proj_res["warnings"]))
        self.assertTrue(any("placeholder" in w for w in stat_res["warnings"]))

    def test_project_flash_range_safety_rejects_overlap_and_empty_allowed(self) -> None:
        proj = json.loads((REPO_ROOT / "config" / "project.example.json").read_text(encoding="utf-8"))
        proj["flash"]["allowedRanges"] = []
        res_empty = validate_configs.validate_project_config(proj)
        self.assertTrue(any("must not be empty" in e for e in res_empty["errors"]))

        proj["flash"]["allowedRanges"] = [
            {"name": "bad_app", "start": "0x08002000", "size": "0x00010000"}
        ]
        res_overlap = validate_configs.validate_project_config(proj)
        self.assertTrue(any("overlaps protectedRanges" in e for e in res_overlap["errors"]))

    def test_station_allows_non_official_probe_without_serial_when_auto_single(self) -> None:
        stat = json.loads((REPO_ROOT / "config" / "station.example.json").read_text(encoding="utf-8"))
        self.assertIsNone(stat["probe"]["serialNumber"])
        self.assertFalse(stat["preflight"]["requireOfficialProbe"])
        self.assertFalse(stat["preflight"]["requireSerialNumber"])
        self.assertEqual(validate_configs.validate_station_config(stat)["errors"], [])

        stat["probe"]["selection"] = "serial-number"
        res = validate_configs.validate_station_config(stat)
        self.assertTrue(any("serialNumber is required" in e for e in res["errors"]))

    def test_check_station_reports_missing_gdb_and_port_occupied_without_killing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_home = tmp_path / "fw_data"
            stations_dir = data_home / "stations"
            stations_dir.mkdir(parents=True)

            jlink_root = tmp_path / "SEGGER"
            jlink_ver = jlink_root / "JLink_V900"
            jlink_ver.mkdir(parents=True)
            (jlink_ver / "JLink.exe").write_text("", encoding="utf-8")

            fake_gdb = tmp_path / "bin" / "arm-none-eabi-gdb.exe"
            fake_gdb.parent.mkdir(parents=True)
            fake_gdb.write_text("", encoding="utf-8")

            station_cfg = {
                "schemaVersion": 2,
                "stationId": "bench-test",
                "probe": {
                    "provider": "jlink",
                    "interface": "SWD",
                    "speedKHz": 4000,
                    "selection": "auto-if-single",
                    "serialNumber": None,
                },
                "uart": {"port": "COM9", "baudRate": 115200},
                "tools": {
                    "keilPath": str(tmp_path / "missing_uv4.exe"),
                    "jlinkInstallDir": str(jlink_root),
                    "gdbPath": str(fake_gdb),
                },
                "gdbServer": {"host": "localhost", "port": 2331, "rttTelnetPort": 19021},
                "preflight": {
                    "requireOfficialProbe": False,
                    "requireSerialNumber": False,
                    "allowUnknownHardwareVersion": True,
                },
            }
            (stations_dir / "bench-test.json").write_text(json.dumps(station_cfg), encoding="utf-8")

            report_occ = check_station.inspect_station(
                station_ref="bench-test",
                explicit_data_home=str(data_home),
                intent="preserve-attach",
                port_checker=lambda _h, port: port == 2331,
            )
            self.assertEqual(report_occ["status"], "PORT_OCCUPIED")
            self.assertIn("versionedCandidates", report_occ["tools"]["jlink"])

            fake_gdb.unlink()
            with mock.patch("shutil.which", return_value=None):
                report_no_gdb = check_station.inspect_station(
                    station_ref="bench-test",
                    explicit_data_home=str(data_home),
                    intent="preserve-attach",
                    port_checker=lambda _h, _p: False,
                )
            self.assertEqual(report_no_gdb["status"], "MISSING_GDB")
            self.assertTrue(report_no_gdb["blockingReasons"])

    def test_check_symbols_elf32_dwarf_and_explicit_missing_gdb_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            elf_dwarf = _build_synthetic_elf32(tmp_path / "app_dwarf.axf", include_dwarf=True)
            elf_nodwarf = _build_synthetic_elf32(tmp_path / "app_stripped.elf", include_dwarf=False)

            code, rep = check_symbols.verify_symbols(elf_dwarf, symbol="main", gdb_executable=None)
            self.assertEqual(code, 2)
            self.assertEqual(rep["status"], "MISSING_GDB")
            self.assertTrue(rep["elf"]["validElf"])
            self.assertTrue(rep["elf"]["hasDwarfSections"])
            self.assertTrue(rep["elf"]["entryPointThumbBit"])

            fake_gdb = tmp_path / "arm-none-eabi-gdb"
            ok_proc = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout='Line 18 of "src/main.c" starts at address 0x8004100 <main> and ends at 0x8004104.\n',
                stderr="",
            )
            with mock.patch("subprocess.run", return_value=ok_proc):
                code_ok, rep_ok = check_symbols.verify_symbols(elf_dwarf, symbol="main", gdb_executable=fake_gdb)
            self.assertEqual(code_ok, 0)
            self.assertEqual(rep_ok["status"], "OK")

            no_line_proc = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout='No line number information available for address 0x8004100 <main>\n',
                stderr="",
            )
            with mock.patch("subprocess.run", return_value=no_line_proc):
                code_nodwarf, rep_nodwarf = check_symbols.verify_symbols(
                    elf_nodwarf, symbol="main", gdb_executable=fake_gdb
                )
            self.assertEqual(code_nodwarf, 1)
            self.assertEqual(rep_nodwarf["status"], "MISSING_DWARF")

            # Raw bytes with GBK stderr + UTF-8 stdout (synthetic non-ASCII Windows GDB paths)
            mixed_bytes_proc = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=(
                    'Line 80 of "work\\示例固件工程_Rev2\\main.c" starts at address 0x8004100 <main>\n'.encode(
                        "utf-8"
                    )
                ),
                stderr='warning: Loadable section in work\\示例固件工程_Rev2\\app.axf\r\n'.encode("gbk"),
            )
            with mock.patch("subprocess.run", return_value=mixed_bytes_proc):
                code_bytes, rep_bytes = check_symbols.verify_symbols(
                    elf_dwarf, symbol="main", gdb_executable=fake_gdb
                )
            self.assertEqual(code_bytes, 0)
            self.assertEqual(rep_bytes["status"], "OK")
            self.assertIn("示例固件工程_Rev2", rep_bytes["gdb"]["output"])


if __name__ == "__main__":
    unittest.main()
