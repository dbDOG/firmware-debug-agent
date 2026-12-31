#!/usr/bin/env python3
"""Offline firmware image load-address and Flash range safety validator (ELF32/AXF, Intel HEX, BIN)."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__" or ".agents" in SCRIPT_DIR.parts:
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_symbols import sha256_file  # noqa: E402
from firmware_debug_paths import (  # noqa: E402
    canonicalize_windows_path,
    check_confined_path,
    configure_utf8_stdio,
    detect_target_profiles,
    infer_project_workspace_root,
    is_placeholder_value,
    load_json_file,
    path_key,
    resolve_project_config_arg,
    resolve_session_path,
)
from validate_configs import _parse_range_list, _ranges_overlap  # noqa: E402

PT_LOAD = 1
ET_EXEC = 2
SHT_NOBITS = 8
SHF_ALLOC = 0x2
U32_LIMIT = 0x100000000
ELF_SUFFIXES: frozenset[str] = frozenset({".elf", ".axf"})
HEX_SUFFIXES: frozenset[str] = frozenset({".hex", ".ihex"})
BIN_SUFFIXES: frozenset[str] = frozenset({".bin"})
KEIL_PROJECT_SUFFIXES: frozenset[str] = frozenset({".uvprojx", ".uvproj"})
KEIL_BUILD_SYSTEMS: frozenset[str] = frozenset({"keil"})
KNOWN_NON_KEIL_BUILD_SYSTEMS: frozenset[str] = frozenset({
    "cmake",
    "gcc",
    "arm-gcc",
    "make",
    "makefile",
    "eide",
    "external",
    "prebuilt",
    "custom",
    "ninja",
    "scons",
    "bazel",
    "cargo",
    "platformio",
    "iar",
})


def _parse_hex_or_int_addr(raw: str | int | None) -> tuple[int | None, str | None]:
    if raw is None or isinstance(raw, bool):
        return None, "base address missing"
    if isinstance(raw, int):
        val = raw
    else:
        text = str(raw).strip()
        if not text:
            return None, "base address missing"
        try:
            val = int(text, 0)
        except ValueError:
            return None, f"invalid base address {raw!r}"
    if val < 0 or val >= U32_LIMIT:
        return None, f"base address out of 32-bit range: {hex(val)}"
    return val, None


def _merge_sorted_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda item: (item[0], item[1]))
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _extract_elf32_sections(data: bytes, endian: str, e_shoff: int, e_shentsize: int, e_shnum: int, e_shstrndx: int) -> list[dict[str, Any]]:
    if not e_shoff or e_shentsize < 40 or e_shnum == 0 or e_shstrndx >= e_shnum:
        return []
    if e_shoff + e_shnum * e_shentsize > len(data):
        return []
    shstr_off = e_shoff + e_shstrndx * e_shentsize
    _, _, _, _, strtab_offset, strtab_size, *_ = struct.unpack(
        f"{endian}IIIIIIIIII", data[shstr_off : shstr_off + 40]
    )
    if strtab_offset + strtab_size > len(data):
        return []
    strtab = data[strtab_offset : strtab_offset + strtab_size]
    sections: list[dict[str, Any]] = []
    for idx in range(e_shnum):
        off = e_shoff + idx * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, *_ = struct.unpack(
            f"{endian}IIIIIIIIII", data[off : off + 40]
        )
        name = ""
        if sh_name < len(strtab):
            end = strtab.find(b"\x00", sh_name)
            name = strtab[sh_name : end if end != -1 else len(strtab)].decode("ascii", errors="replace")
        sections.append(
            {
                "name": name,
                "type": sh_type,
                "flags": sh_flags,
                "addr": sh_addr,
                "offset": sh_offset,
                "size": sh_size,
            }
        )
    return sections


def parse_elf32_load_intervals(image_path: Path) -> dict[str, Any]:
    """Parse ARM ELF32/AXF PT_LOAD segments by LMA (p_paddr, p_filesz), distinguishing VMA and NOBITS."""
    data = image_path.read_bytes()
    if len(data) < 52 or data[:4] != b"\x7fELF":
        return {"ok": False, "status": "BLOCKED", "code": "INVALID_ELF", "error": "missing ELF magic header"}

    ei_class, ei_data = data[4], data[5]
    if ei_class != 1:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "UNSUPPORTED_ELF_CLASS",
            "error": f"unsupported ELF class {ei_class} (expected 32-bit ELF32=1)",
        }
    if ei_data not in (1, 2):
        return {"ok": False, "status": "BLOCKED", "code": "INVALID_ELF", "error": f"invalid ELF endianness {ei_data}"}

    endian = "<" if ei_data == 1 else ">"
    (
        e_type,
        _e_machine,
        _e_version,
        e_entry,
        e_phoff,
        e_shoff,
        _e_flags,
        _e_ehsize,
        e_phentsize,
        e_phnum,
        e_shentsize,
        e_shnum,
        e_shstrndx,
    ) = struct.unpack(f"{endian}HHIIIIIHHHHHH", data[16:52])

    if e_type != ET_EXEC:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "NON_EXECUTABLE_ELF",
            "error": f"ELF e_type={e_type} is not ET_EXEC (2); cannot guarantee resolved load addresses",
        }
    if e_phoff == 0 or e_phnum == 0 or e_phentsize < 32:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "MISSING_PROGRAM_HEADERS",
            "error": "ELF has no valid Program Headers (PT_LOAD); cannot safely infer Flash load ranges",
        }
    if e_phoff + e_phnum * e_phentsize > len(data):
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "TRUNCATED_ELF",
            "error": "ELF Program Header table extends past end of file",
        }

    sections = _extract_elf32_sections(data, endian, e_shoff, e_shentsize, e_shnum, e_shstrndx)
    write_intervals: list[dict[str, Any]] = []
    non_loaded_segments: list[dict[str, Any]] = []

    for idx in range(e_phnum):
        off = e_phoff + idx * e_phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, _p_align = struct.unpack(
            f"{endian}IIIIIIII", data[off : off + 32]
        )
        if p_type != PT_LOAD:
            continue
        if p_filesz > 0 and (p_offset + p_filesz > len(data)):
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "TRUNCATED_ELF",
                "error": f"PT_LOAD[{idx}] file slice ({p_offset}+{p_filesz}) exceeds ELF size ({len(data)})",
            }
        if p_paddr + p_filesz > U32_LIMIT or p_vaddr + p_memsz > U32_LIMIT:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "ADDRESS_OVERFLOW",
                "error": f"PT_LOAD[{idx}] address range overflows 32-bit address space",
            }
        if p_filesz == 0:
            non_loaded_segments.append(
                {
                    "segmentIndex": idx,
                    "vaddr": f"0x{p_vaddr:08x}",
                    "paddr": f"0x{p_paddr:08x}",
                    "filesz": 0,
                    "memsz": p_memsz,
                }
            )
            continue

        seg_sections = [
            sec["name"]
            for sec in sections
            if sec["name"]
            and sec["type"] != SHT_NOBITS
            and (sec["flags"] & SHF_ALLOC) != 0
            and sec["size"] > 0
            and p_offset <= sec["offset"]
            and (sec["offset"] + sec["size"]) <= (p_offset + p_filesz)
        ]
        write_intervals.append(
            {
                "segmentIndex": idx,
                "startInt": p_paddr,
                "endInt": p_paddr + p_filesz,
                "start": f"0x{p_paddr:08x}",
                "end": f"0x{(p_paddr + p_filesz):08x}",
                "size": p_filesz,
                "vaddr": f"0x{p_vaddr:08x}",
                "memsz": p_memsz,
                "lmaDiffersFromVma": p_paddr != p_vaddr,
                "flags": p_flags,
                "sections": seg_sections,
            }
        )

    if not write_intervals:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "EMPTY_LOAD_IMAGE",
            "error": "ELF contains no PT_LOAD segments with filesz > 0 to flash",
        }

    return {
        "ok": True,
        "format": "elf32",
        "entryPoint": f"0x{e_entry:08x}",
        "writeIntervals": write_intervals,
        "nonLoadedSegments": non_loaded_segments,
    }


def parse_intel_hex_intervals(image_path: Path) -> dict[str, Any]:
    """Parse Intel HEX records validating checksums, extended addresses, bounds, and disjoint intervals."""
    raw_text = image_path.read_text(encoding="utf-8", errors="strict")
    lines = raw_text.splitlines()
    base_addr = 0
    saw_eof = False
    raw_spans: list[tuple[int, int]] = []
    start_addr: str | None = None

    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        if saw_eof:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "INVALID_HEX_AFTER_EOF",
                "error": f"Intel HEX line {line_no} appears after EOF (:00000001FF) record",
            }
        if not line.startswith(":") or len(line) < 11 or ((len(line) - 1) % 2) != 0:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "INVALID_HEX_RECORD",
                "error": f"Malformed Intel HEX syntax at line {line_no}",
            }
        try:
            rec_bytes = bytes.fromhex(line[1:])
        except ValueError:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "INVALID_HEX_RECORD",
                "error": f"Non-hex characters in Intel HEX line {line_no}",
            }
        byte_count = rec_bytes[0]
        if len(rec_bytes) != byte_count + 5:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "INVALID_HEX_LENGTH",
                "error": f"Intel HEX line {line_no} length mismatch (header={byte_count}, actual={len(rec_bytes) - 5})",
            }
        if (sum(rec_bytes) & 0xFF) != 0:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "HEX_CHECKSUM_MISMATCH",
                "error": f"Intel HEX checksum failed at line {line_no}",
            }

        offset16 = (rec_bytes[1] << 8) | rec_bytes[2]
        rec_type = rec_bytes[3]
        payload = rec_bytes[4:-1]

        if rec_type == 0x00:
            if byte_count == 0:
                continue
            if offset16 + byte_count > 0x10000:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "HEX_SEGMENT_WRAP",
                    "error": f"Intel HEX data record at line {line_no} wraps past 64KiB boundary",
                }
            start = base_addr + offset16
            end = start + byte_count
            if end > U32_LIMIT:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "ADDRESS_OVERFLOW",
                    "error": f"Intel HEX data record at line {line_no} overflows 32-bit address space",
                }
            raw_spans.append((start, end))
        elif rec_type == 0x01:
            if byte_count != 0:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "INVALID_HEX_RECORD",
                    "error": f"Intel HEX EOF record at line {line_no} has non-zero payload",
                }
            saw_eof = True
        elif rec_type == 0x02:
            if byte_count != 2:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "INVALID_HEX_RECORD",
                    "error": f"Intel HEX type 02 record at line {line_no} must be 2 bytes",
                }
            base_addr = ((payload[0] << 8) | payload[1]) << 4
        elif rec_type == 0x04:
            if byte_count != 2:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "INVALID_HEX_RECORD",
                    "error": f"Intel HEX type 04 record at line {line_no} must be 2 bytes",
                }
            base_addr = ((payload[0] << 8) | payload[1]) << 16
        elif rec_type in (0x03, 0x05):
            if byte_count != 4:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "INVALID_HEX_RECORD",
                    "error": f"Intel HEX type {rec_type:02x} record at line {line_no} must be 4 bytes",
                }
            val = int.from_bytes(payload, "big")
            start_addr = f"0x{val:08x}"
        else:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "UNSUPPORTED_HEX_RECORD",
                "error": f"Unsupported Intel HEX record type 0x{rec_type:02x} at line {line_no}",
            }

    if not saw_eof:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "MISSING_HEX_EOF",
            "error": "Intel HEX file ended without an EOF (:00000001FF) record",
        }
    if not raw_spans:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "EMPTY_LOAD_IMAGE",
            "error": "Intel HEX contains zero data bytes",
        }

    ordered = sorted(raw_spans, key=lambda item: (item[0], item[1]))
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start < prev_end:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "OVERLAPPING_HEX_RECORDS",
                "error": f"Intel HEX defines overlapping write at 0x{start:08x} (< 0x{prev_end:08x})",
            }
        if start == prev_end:
            merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))

    intervals = [
        {
            "startInt": s,
            "endInt": e,
            "start": f"0x{s:08x}",
            "end": f"0x{e:08x}",
            "size": e - s,
        }
        for s, e in merged
    ]
    return {
        "ok": True,
        "format": "ihex",
        "startAddress": start_addr,
        "writeIntervals": intervals,
    }


def parse_bin_intervals(image_path: Path, explicit_base: str | int | None, project_cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate raw BIN only when an explicit, unambiguous base address is provided."""
    raw_base = explicit_base
    base_source = "cli"
    if raw_base is None or str(raw_base).strip() == "":
        flash_cfg = project_cfg.get("flash") if isinstance(project_cfg, dict) else {}
        if isinstance(flash_cfg, dict) and flash_cfg.get("binBaseAddress") not in (None, ""):
            raw_base = flash_cfg.get("binBaseAddress")
            base_source = "project.flash.binBaseAddress"
        else:
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "MISSING_BIN_BASE_ADDRESS",
                "error": (
                    "BIN image carries no embedded load address; pass --base-address explicitly "
                    "(never guess default Flash start)"
                ),
            }

    base_int, addr_err = _parse_hex_or_int_addr(raw_base)
    if base_int is None:
        return {"ok": False, "status": "BLOCKED", "code": "INVALID_BASE_ADDRESS", "error": addr_err}

    size = image_path.stat().st_size
    if size <= 0:
        return {"ok": False, "status": "BLOCKED", "code": "EMPTY_LOAD_IMAGE", "error": "BIN image is empty (0 bytes)"}
    if base_int + size > U32_LIMIT:
        return {
            "ok": False,
            "status": "BLOCKED",
            "code": "ADDRESS_OVERFLOW",
            "error": f"BIN image ({hex(base_int)} + {size}) overflows 32-bit address space",
        }

    return {
        "ok": True,
        "format": "bin",
        "baseAddressSource": base_source,
        "writeIntervals": [
            {
                "startInt": base_int,
                "endInt": base_int + size,
                "start": f"0x{base_int:08x}",
                "end": f"0x{(base_int + size):08x}",
                "size": size,
            }
        ],
    }


_infer_workspace_root = infer_project_workspace_root


def _resolve_in_workspace(workspace_root: Path, raw_rel: str) -> Path:
    cleaned = str(raw_rel).strip().replace("\\", "/")
    p = Path(cleaned).expanduser()
    cand = p if p.is_absolute() else (workspace_root / p)
    return canonicalize_windows_path(cand)


def _check_elf_artifact_markers(image_path: Path, build_cfg: dict[str, Any]) -> list[dict[str, str]]:
    checks = build_cfg.get("artifactChecks")
    if not isinstance(checks, dict):
        return []
    raw_lower = image_path.read_bytes().lower()
    issues: list[dict[str, str]] = []
    for marker in checks.get("requiredMarkers", []) or []:
        token = str(marker).encode("utf-8").lower()
        if token and token not in raw_lower:
            issues.append(
                {
                    "code": "ARTIFACT_MARKER_MISMATCH",
                    "message": f"Image missing required build marker {marker!r} for configured profile",
                }
            )
    for marker in checks.get("forbiddenMarkers", []) or []:
        token = str(marker).encode("utf-8").lower()
        if token and token in raw_lower:
            issues.append(
                {
                    "code": "ARTIFACT_MARKER_MISMATCH",
                    "message": f"Image contains forbidden cross-variant marker {marker!r}",
                }
            )
    return issues


def extract_elf32_load_bytes(image_path: Path) -> dict[str, Any]:
    """Extract (p_paddr, raw_bytes) spans from ARM ELF32/AXF PT_LOAD segments (p_filesz > 0)."""
    parsed = parse_elf32_load_intervals(image_path)
    if not parsed.get("ok"):
        return parsed
    data = image_path.read_bytes()
    endian = "<" if data[5] == 1 else ">"
    _, _, _, _, e_phoff, _, _, _, e_phentsize, e_phnum, _, _, _ = struct.unpack(
        f"{endian}HHIIIIIHHHHHH", data[16:52]
    )
    byte_map: dict[int, int] = {}
    spans: list[tuple[int, bytes]] = []
    for idx in range(e_phnum):
        off = e_phoff + idx * e_phentsize
        p_type, p_offset, _p_vaddr, p_paddr, p_filesz, _p_memsz, _p_flags, _p_align = struct.unpack(
            f"{endian}IIIIIIII", data[off : off + 32]
        )
        if p_type != PT_LOAD or p_filesz == 0:
            continue
        chunk = data[p_offset : p_offset + p_filesz]
        spans.append((p_paddr, chunk))
        for i, b in enumerate(chunk):
            addr = p_paddr + i
            if addr in byte_map and byte_map[addr] != b:
                return {
                    "ok": False,
                    "status": "BLOCKED",
                    "code": "CONFLICTING_ELF_SEGMENTS",
                    "error": f"ELF PT_LOAD segments conflict at 0x{addr:08x}",
                }
            byte_map[addr] = b
    if not byte_map:
        return {"ok": False, "status": "BLOCKED", "code": "EMPTY_LOAD_IMAGE", "error": "ELF has zero loadable bytes"}
    return {"ok": True, "format": "elf32", "spans": spans, "byteMap": byte_map}


def extract_intel_hex_load_bytes(image_path: Path) -> dict[str, Any]:
    """Extract address->byte mapping from Intel HEX validating checksums and overlapping writes."""
    check = parse_intel_hex_intervals(image_path)
    if not check.get("ok"):
        return check
    raw_text = image_path.read_text(encoding="utf-8", errors="strict")
    base_addr = 0
    byte_map: dict[int, int] = {}
    spans: list[tuple[int, bytes]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec_bytes = bytes.fromhex(line[1:])
        byte_count = rec_bytes[0]
        offset16 = (rec_bytes[1] << 8) | rec_bytes[2]
        rec_type = rec_bytes[3]
        payload = rec_bytes[4:-1]
        if rec_type == 0x00 and byte_count > 0:
            start = base_addr + offset16
            spans.append((start, payload))
            for i, b in enumerate(payload):
                addr = start + i
                if addr in byte_map and byte_map[addr] != b:
                    return {
                        "ok": False,
                        "status": "BLOCKED",
                        "code": "OVERLAPPING_HEX_RECORDS",
                        "error": f"Intel HEX conflicts at 0x{addr:08x}",
                    }
                byte_map[addr] = b
        elif rec_type == 0x01:
            break
        elif rec_type == 0x02:
            base_addr = ((payload[0] << 8) | payload[1]) << 4
        elif rec_type == 0x04:
            base_addr = ((payload[0] << 8) | payload[1]) << 16
    if not byte_map:
        return {"ok": False, "status": "BLOCKED", "code": "EMPTY_LOAD_IMAGE", "error": "Intel HEX has zero data bytes"}
    return {"ok": True, "format": "ihex", "spans": spans, "byteMap": byte_map}


def extract_bin_load_bytes(image_path: Path, base_address: int) -> dict[str, Any]:
    """Extract address->byte mapping from a raw BIN image at explicit base_address."""
    if base_address < 0 or base_address >= U32_LIMIT:
        return {"ok": False, "status": "BLOCKED", "code": "INVALID_BASE_ADDRESS", "error": f"Invalid base address {hex(base_address)}"}
    raw = image_path.read_bytes()
    if not raw:
        return {"ok": False, "status": "BLOCKED", "code": "EMPTY_LOAD_IMAGE", "error": "BIN image is empty (0 bytes)"}
    if base_address + len(raw) > U32_LIMIT:
        return {"ok": False, "status": "BLOCKED", "code": "ADDRESS_OVERFLOW", "error": "BIN image overflows 32-bit address space"}
    byte_map = {base_address + i: b for i, b in enumerate(raw)}
    return {"ok": True, "format": "bin", "spans": [(base_address, raw)], "byteMap": byte_map}


def compare_loadable_images(
    elf_path: Path,
    flash_path: Path,
    *,
    bin_base_address: int | None = None,
) -> dict[str, Any]:
    """Compare loadable LMA bytes of ELF/AXF against a Flash artifact (.elf/.axf/.hex/.bin)."""
    elf_res = canonicalize_windows_path(elf_path)
    flash_res = canonicalize_windows_path(flash_path)
    if not elf_res.is_file():
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": f"ELF/AXF file not found: {elf_res.as_posix()}",
        }
    if not flash_res.is_file():
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": f"Flash artifact not found: {flash_res.as_posix()}",
        }

    elf_data = extract_elf32_load_bytes(elf_res)
    if not elf_data.get("ok"):
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": f"Cannot parse ELF/AXF load bytes: {elf_data.get('error')}",
        }

    if path_key(elf_res) == path_key(flash_res):
        total = len(elf_data["byteMap"])
        return {
            "consistent": True,
            "code": "SAME_FILE_IDENTICAL",
            "evidenceLevel": "CONTENT_BYTE_EXACT",
            "matchedBytes": total,
            "paddingByteCount": 0,
            "paddingByteValues": [],
        }

    f_suf = flash_res.suffix.lower()
    if f_suf in ELF_SUFFIXES:
        flash_data = extract_elf32_load_bytes(flash_res)
    elif f_suf in HEX_SUFFIXES:
        try:
            flash_data = extract_intel_hex_load_bytes(flash_res)
        except UnicodeDecodeError as exc:
            flash_data = {"ok": False, "error": f"Invalid HEX encoding: {exc}"}
    elif f_suf in BIN_SUFFIXES:
        if bin_base_address is None:
            return {
                "consistent": False,
                "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
                "evidenceLevel": "NONE",
                "error": "BIN comparison requires explicit base address",
            }
        flash_data = extract_bin_load_bytes(flash_res, bin_base_address)
    else:
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": f"Unsupported Flash artifact format {f_suf!r} for byte comparison",
        }

    if not flash_data.get("ok"):
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": f"Cannot parse Flash artifact load bytes: {flash_data.get('error')}",
        }

    elf_map: dict[int, int] = elf_data["byteMap"]
    flash_map: dict[int, int] = flash_data["byteMap"]
    if not elf_map or not flash_map:
        return {
            "consistent": False,
            "code": "INSUFFICIENT_CONSISTENCY_EVIDENCE",
            "evidenceLevel": "NONE",
            "error": "Zero comparable loadable bytes",
        }

    missing_addrs: list[int] = []
    mismatches: list[tuple[int, int, int]] = []
    matched = 0
    for addr in sorted(elf_map):
        if addr not in flash_map:
            missing_addrs.append(addr)
        elif flash_map[addr] != elf_map[addr]:
            mismatches.append((addr, elf_map[addr], flash_map[addr]))
        else:
            matched += 1

    if missing_addrs or mismatches:
        first_detail = (
            f"missing byte at 0x{missing_addrs[0]:08x}"
            if missing_addrs
            else f"0x{mismatches[0][0]:08x}: elf=0x{mismatches[0][1]:02x} vs flash=0x{mismatches[0][2]:02x}"
        )
        return {
            "consistent": False,
            "code": "ELF_FLASH_CONTENT_MISMATCH",
            "evidenceLevel": "CONTENT_COMPARED_MISMATCH",
            "matchedBytes": matched,
            "missingByteCount": len(missing_addrs),
            "mismatchByteCount": len(mismatches),
            "error": (
                f"ELF/AXF and Flash artifact loadable bytes differ "
                f"(missing={len(missing_addrs)}, mismatch={len(mismatches)}, first={first_detail})"
            ),
        }

    extra_addrs = sorted(set(flash_map) - set(elf_map))
    if not extra_addrs:
        return {
            "consistent": True,
            "code": "CONTENT_BYTE_EXACT",
            "evidenceLevel": "CONTENT_BYTE_EXACT",
            "matchedBytes": matched,
            "paddingByteCount": 0,
            "paddingByteValues": [],
        }

    elf_min = min(elf_map)
    elf_max = max(elf_map)
    unexpected_addrs: list[int] = []
    pad_vals: set[int] = set()
    for addr in extra_addrs:
        val = flash_map[addr]
        # Accept strictly 0xFF or 0x00 gap fill inside [elf_min, elf_max] or trailing <= 64 KiB aligned pad
        in_gap_or_trail = (elf_min <= addr <= elf_max) or (elf_max < addr <= elf_max + 0x10000)
        if in_gap_or_trail and val in (0x00, 0xFF):
            pad_vals.add(val)
        else:
            unexpected_addrs.append(addr)

    if unexpected_addrs:
        first_u = unexpected_addrs[0]
        return {
            "consistent": False,
            "code": "UNEXPECTED_EXTRA_FLASH_BYTES",
            "evidenceLevel": "CONTENT_COMPARED_MISMATCH",
            "matchedBytes": matched,
            "unexpectedByteCount": len(unexpected_addrs),
            "error": (
                f"Flash artifact contains {len(unexpected_addrs)} non-padding extra byte(s) outside ELF "
                f"PT_LOAD segments (first at 0x{first_u:08x}=0x{flash_map[first_u]:02x})"
            ),
        }

    return {
        "consistent": True,
        "code": "CONTENT_CONSISTENT_WITH_LEGAL_PADDING",
        "evidenceLevel": "CONTENT_CONSISTENT_WITH_LEGAL_PADDING",
        "matchedBytes": matched,
        "paddingByteCount": len(extra_addrs),
        "paddingByteValues": [f"0x{v:02x}" for v in sorted(pad_vals)],
    }


def _verify_keil_xml_binding(
    workspace_root: Path,
    project_cfg: dict[str, Any],
    target_cfg: dict[str, Any],
    build_cfg: dict[str, Any],
    binding_cfg: dict[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    issues: list[dict[str, str]] = []
    skipped_checks: list[dict[str, Any]] = []

    build_system = str(build_cfg.get("system") or "").strip().lower()
    raw_proj = str(build_cfg.get("projectFile") or "").strip()
    bound_keil = str(binding_cfg.get("keilProjectFile") or "").strip()
    has_raw_proj = bool(raw_proj) and not is_placeholder_value(raw_proj)
    has_bound_keil = bool(bound_keil) and not is_placeholder_value(bound_keil)

    if not build_system:
        issues.append({
            "code": "UNRECOGNIZED_BUILD_SYSTEM",
            "message": "project.json build.system is empty or missing.",
        })
        return issues, skipped_checks

    if build_system in KNOWN_NON_KEIL_BUILD_SYSTEMS:
        # Anti-bypass: forbid relabeling a Keil-bound config as non-Keil to dodge XML checks
        if has_bound_keil or (has_raw_proj and Path(raw_proj).suffix.lower() in KEIL_PROJECT_SUFFIXES):
            issues.append({
                "code": "BUILD_SYSTEM_BINDING_CONFLICT",
                "message": (
                    f"build.system={build_system!r} conflicts with Keil project reference "
                    f"(projectFile={raw_proj!r}, binding.keilProjectFile={bound_keil!r}); "
                    "cannot bypass Keil XML binding checks by changing build.system."
                ),
            })
            return issues, skipped_checks
        if has_raw_proj:
            try:
                non_keil_path = _resolve_in_workspace(workspace_root, raw_proj)
                chk = check_confined_path(
                    non_keil_path, [workspace_root], workspace_root=workspace_root, reject_reparse_in_workspace=True
                )
                if not chk["ok"]:
                    issues.append({"code": chk["code"], "message": chk["error"]})
            except ValueError as exc:
                issues.append({"code": "INVALID_PATH", "message": str(exc)})
        skipped_checks.append({
            "check": "keil_xml_binding",
            "applicable": False,
            "reason": (
                f"Skipped Keil XML binding check for non-Keil build.system={build_system!r}; "
                "workspace confinement, artifact binding, SHA-256, address range, and Bootloader protection checks remain active."
            ),
        })
        return issues, skipped_checks

    if build_system not in KEIL_BUILD_SYSTEMS:
        issues.append({
            "code": "UNRECOGNIZED_BUILD_SYSTEM",
            "message": (
                f"Unrecognized build.system={build_system!r}; expected 'keil' or a supported non-Keil label "
                f"({', '.join(sorted(KNOWN_NON_KEIL_BUILD_SYSTEMS))})."
            ),
        })
        return issues, skipped_checks

    # Keil build.system == "keil"
    if not has_raw_proj:
        return issues, skipped_checks
    try:
        keil_path = _resolve_in_workspace(workspace_root, raw_proj)
    except ValueError as exc:
        return [{"code": "KEIL_PROJECT_PATH_INVALID", "message": str(exc)}], skipped_checks

    chk = check_confined_path(keil_path, [workspace_root], workspace_root=workspace_root, reject_reparse_in_workspace=True)
    if not chk["ok"]:
        return [{"code": chk["code"], "message": chk["error"]}], skipped_checks

    if keil_path.suffix.lower() not in KEIL_PROJECT_SUFFIXES:
        return [{
            "code": "KEIL_PROJECT_EXTENSION_INVALID",
            "message": (
                f"build.system='keil' requires a .uvprojx or .uvproj file, got {raw_proj!r}"
            ),
        }], skipped_checks

    if not keil_path.is_file():
        if has_bound_keil:
            return [{
                "code": "KEIL_PROJECT_FILE_MISSING",
                "message": f"Bound Keil project file does not exist: {keil_path.as_posix()}",
            }], skipped_checks
        skipped_checks.append({
            "check": "keil_xml_binding",
            "applicable": False,
            "reason": f"Keil XML file {raw_proj!r} is not present on disk and not locked via binding.keilProjectFile.",
        })
        return issues, skipped_checks

    from discover_project import parse_keil_project  # noqa: E402

    try:
        parsed_proj = parse_keil_project(keil_path, workspace=workspace_root, compute_hash=False)
    except Exception as exc:
        return [{
            "code": "KEIL_XML_PARSE_FAILED",
            "message": f"Failed to parse Keil project XML {raw_proj!r}: {exc}",
        }], skipped_checks

    want_target = str(build_cfg.get("targetName") or "").strip()
    targets = parsed_proj.get("targets", [])
    matched = [t for t in targets if t["name"] == want_target] if want_target else (targets[:1] if len(targets) == 1 else [])
    if want_target and not matched:
        return [
            {
                "code": "KEIL_TARGET_NOT_FOUND",
                "message": f"Configured targetName {want_target!r} not found in {raw_proj!r}",
            }
        ], skipped_checks
    if not matched:
        return issues, skipped_checks

    tgt = matched[0]
    if tgt.get("outputDirectoryViolation"):
        issues.append(
            {
                "code": "PATH_OUTSIDE_BOUNDARY",
                "message": str(tgt["outputDirectoryViolation"]),
            }
        )
    cfg_dev = str(target_cfg.get("device") or "").strip()
    xml_dev = str(tgt.get("device") or "").strip()
    if cfg_dev and xml_dev and not is_placeholder_value(cfg_dev) and cfg_dev != xml_dev:
        issues.append(
            {
                "code": "TARGET_DEVICE_MISMATCH",
                "message": f"project.json target.device={cfg_dev!r} != Keil XML Device={xml_dev!r}",
            }
        )
    out_dir_abs = str(tgt.get("outputDirectoryAbs") or "")
    out_name = str(tgt.get("outputName") or "")
    raw_sym = str(build_cfg.get("symbolFile") or "").strip()
    if out_dir_abs and out_name and raw_sym and not is_placeholder_value(raw_sym):
        try:
            cfg_sym = _resolve_in_workspace(workspace_root, raw_sym)
            expected_dir_key = path_key(out_dir_abs)
            if path_key(cfg_sym.parent) != expected_dir_key or cfg_sym.stem.lower() != out_name.lower():
                issues.append(
                    {
                        "code": "KEIL_OUTPUT_BINDING_MISMATCH",
                        "message": (
                            f"project.json build.symbolFile ({cfg_sym.as_posix()}) does not match Keil XML "
                            f"output ({out_dir_abs}/{out_name}.*)"
                        ),
                    }
                )
        except ValueError as exc:
            issues.append({"code": "INVALID_PATH", "message": str(exc)})
    return issues, skipped_checks


def verify_flash_image(
    image_path: Path,
    project_config_path: Path,
    *,
    base_address: str | int | None = None,
    expected_sha256: str | None = None,
    workspace: Path | None = None,
    session_ref: str | None = None,
    explicit_data_home: str | None = None,
    allow_bootloader_flash: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Verify actual image load addresses, workspace confinement, profile ownership, and SHA256."""
    report: dict[str, Any] = {
        "imagePath": str(image_path),
        "projectConfigPath": str(project_config_path),
        "status": "BLOCKED",
        "flashRangeCheckPassed": False,
        "mcpHardwareLockPresent": False,
        "flashAuthorized": False,
        "hardwareTouched": False,
        "writeIntervals": [],
        "allowedRanges": [],
        "protectedRanges": [],
        "skippedChecks": [],
        "issues": [],
    }

    try:
        proj_resolved = canonicalize_windows_path(project_config_path)
        img_resolved = canonicalize_windows_path(image_path)
    except ValueError as exc:
        code = str(exc).split(":", 1)[0] if ":" in str(exc) else "INVALID_PATH"
        report["issues"].append({"code": code, "message": str(exc)})
        return 1, report

    report["imagePath"] = img_resolved.as_posix()
    report["projectConfigPath"] = proj_resolved.as_posix()

    if not proj_resolved.is_file():
        report["issues"].append(
            {"code": "MISSING_PROJECT_CONFIG", "message": f"Project config not found: {proj_resolved.as_posix()}"}
        )
        return 1, report

    try:
        project_cfg = load_json_file(proj_resolved)
    except Exception as exc:
        report["issues"].append({"code": "INVALID_PROJECT_JSON", "message": f"Failed to read project.json: {exc}"})
        return 1, report

    if not isinstance(project_cfg, dict):
        report["issues"].append({"code": "INVALID_PROJECT_JSON", "message": "project.json must be a JSON object"})
        return 1, report

    ws_root = _infer_workspace_root(proj_resolved, project_cfg, workspace)
    report["workspace"] = ws_root.as_posix()

    proj_confine = check_confined_path(
        project_config_path,
        [ws_root],
        workspace_root=ws_root,
        reject_reparse_in_workspace=True,
        deny_agent_write=True,
    )
    if not proj_confine["ok"]:
        report["issues"].append({"code": proj_confine["code"], "message": proj_confine["error"]})
        return 1, report

    img_confine = check_confined_path(
        image_path,
        [ws_root],
        workspace_root=ws_root,
        reject_reparse_in_workspace=True,
        deny_agent_write=False,
    )
    if not img_confine["ok"]:
        report["issues"].append({"code": img_confine["code"], "message": img_confine["error"]})
        return 1, report

    if not img_resolved.is_file():
        report["issues"].append({"code": "MISSING_IMAGE", "message": f"Firmware image not found: {img_resolved.as_posix()}"})
        return 1, report

    actual_sha = sha256_file(img_resolved)
    report["imageSha256"] = actual_sha
    report["sizeBytes"] = img_resolved.stat().st_size

    target = project_cfg.get("target") if isinstance(project_cfg.get("target"), dict) else {}
    build_cfg = project_cfg.get("build") if isinstance(project_cfg.get("build"), dict) else {}
    binding_cfg = project_cfg.get("binding") if isinstance(project_cfg.get("binding"), dict) else {}
    report["hardwareRevision"] = target.get("hardwareRevision") or binding_cfg.get("hardwareRevision")
    report["imageRole"] = build_cfg.get("imageRole")

    # Enforce binding consistency when binding block is present
    if binding_cfg.get("workspaceRoot") and not is_placeholder_value(str(binding_cfg.get("workspaceRoot"))):
        try:
            expected_ws = canonicalize_windows_path(str(binding_cfg["workspaceRoot"]))
            if path_key(expected_ws) != path_key(ws_root):
                report["issues"].append(
                    {
                        "code": "WORKSPACE_BINDING_MISMATCH",
                        "message": f"Config bound to workspace {expected_ws.as_posix()}, got {ws_root.as_posix()}",
                    }
                )
        except ValueError as exc:
            report["issues"].append({"code": "WORKSPACE_BINDING_MISMATCH", "message": str(exc)})
    if binding_cfg.get("projectConfigPath"):
        try:
            expected_cfg_p = _resolve_in_workspace(ws_root, str(binding_cfg["projectConfigPath"]))
            if path_key(expected_cfg_p) != path_key(proj_resolved):
                report["issues"].append(
                    {
                        "code": "PROJECT_CONFIG_BINDING_MISMATCH",
                        "message": (
                            f"Config bound to profile {expected_cfg_p.as_posix()}, "
                            f"loaded from {proj_resolved.as_posix()}"
                        ),
                    }
                )
        except ValueError as exc:
            report["issues"].append({"code": "PROJECT_CONFIG_BINDING_MISMATCH", "message": str(exc)})

    for b_key, cmp_val in (
        ("device", target.get("device")),
        ("hardwareRevision", target.get("hardwareRevision")),
        ("targetName", build_cfg.get("targetName")),
    ):
        if binding_cfg.get(b_key) and cmp_val and binding_cfg.get(b_key) != cmp_val:
            report["issues"].append(
                {
                    "code": "TARGET_BINDING_MISMATCH",
                    "message": f"binding.{b_key}={binding_cfg.get(b_key)!r} != {cmp_val!r}",
                }
            )

    xml_issues, skipped_checks = _verify_keil_xml_binding(ws_root, project_cfg, target, build_cfg, binding_cfg)
    report["issues"].extend(xml_issues)
    report["skippedChecks"].extend(skipped_checks)

    # Enforce artifact path ownership against build.symbolFile / build.flashArtifact
    declared_sym_key: str | None = None
    declared_flash_key: str | None = None
    allowed_artifact_keys: set[str] = set()
    for role_key, raw_art in (("symbolFile", build_cfg.get("symbolFile")), ("flashArtifact", build_cfg.get("flashArtifact"))):
        text_art = str(raw_art or "").strip()
        if not text_art or is_placeholder_value(text_art):
            continue
        try:
            art_path = _resolve_in_workspace(ws_root, text_art)
            art_chk = check_confined_path(art_path, [ws_root], workspace_root=ws_root, reject_reparse_in_workspace=True)
            if not art_chk["ok"]:
                report["issues"].append({"code": art_chk["code"], "message": art_chk["error"]})
                continue
            akey = path_key(art_path)
            allowed_artifact_keys.add(akey)
            if role_key == "symbolFile":
                declared_sym_key = akey
                if not build_cfg.get("flashArtifact"):
                    # Same output directory and stem siblings (.hex/.bin/.axf/.elf) allowed when flashArtifact omitted
                    for ext in (".axf", ".elf", ".hex", ".ihex", ".bin"):
                        allowed_artifact_keys.add(path_key(art_path.with_suffix(ext)))
            else:
                declared_flash_key = akey
        except ValueError as exc:
            report["issues"].append({"code": "INVALID_PATH", "message": str(exc)})

    img_key = path_key(img_resolved)
    if allowed_artifact_keys and img_key not in allowed_artifact_keys:
        report["issues"].append(
            {
                "code": "ARTIFACT_PATH_MISMATCH",
                "message": (
                    f"Image {img_resolved.as_posix()} does not match profile build artifacts "
                    f"(symbolFile={build_cfg.get('symbolFile')!r}, flashArtifact={build_cfg.get('flashArtifact')!r})"
                ),
            }
        )

    # Check explicit SHA256, profile-configured expected SHA256, and optional session linkage
    if expected_sha256 and expected_sha256.strip().lower() != actual_sha.lower():
        report["issues"].append(
            {
                "code": "SHA256_MISMATCH",
                "message": f"Image SHA256 {actual_sha} != expected build SHA256 {expected_sha256}",
            }
        )

    matched_expected_key: str | None = None
    if img_key == declared_flash_key and "expectedFlashArtifactSha256" in build_cfg:
        matched_expected_key = "expectedFlashArtifactSha256"
    elif img_key == declared_sym_key and "expectedSymbolSha256" in build_cfg:
        matched_expected_key = "expectedSymbolSha256"
    elif "expectedFlashArtifactSha256" in build_cfg and img_resolved.suffix.lower() in HEX_SUFFIXES | BIN_SUFFIXES:
        matched_expected_key = "expectedFlashArtifactSha256"
    elif "expectedSymbolSha256" in build_cfg and img_resolved.suffix.lower() in ELF_SUFFIXES:
        matched_expected_key = "expectedSymbolSha256"

    if matched_expected_key is not None:
        prof_expected = build_cfg.get(matched_expected_key)
        if prof_expected is None:
            if not session_ref and not expected_sha256:
                report["issues"].append(
                    {
                        "code": "MISSING_VERIFIED_ARTIFACT_HASH",
                        "message": f"Profile declares {matched_expected_key}=null (unbuilt/unverified); build or pass verified --session",
                    }
                )
        elif str(prof_expected).strip().lower() != actual_sha.lower():
            report["issues"].append(
                {
                    "code": "SHA256_MISMATCH",
                    "message": f"Image SHA256 {actual_sha} != profile {matched_expected_key} {prof_expected}",
                }
            )

    if session_ref:
        try:
            sess_path, _ = resolve_session_path(session_ref, explicit_data_home)
            if not sess_path.is_file():
                report["issues"].append({"code": "MISSING_SESSION", "message": f"Session not found: {sess_path.as_posix()}"})
            else:
                sess = load_json_file(sess_path)
                if not isinstance(sess, dict):
                    report["issues"].append({"code": "INVALID_SESSION", "message": "Session JSON invalid"})
                else:
                    sess_cfg_path = sess.get("projectConfigPath")
                    if sess_cfg_path and path_key(sess_cfg_path) != path_key(proj_resolved):
                        report["issues"].append(
                            {
                                "code": "SESSION_BINDING_MISMATCH",
                                "message": f"Session bound to {sess_cfg_path}, cannot check profile {proj_resolved.as_posix()}",
                            }
                        )
                    s_build = sess.get("build") if isinstance(sess.get("build"), dict) else {}
                    s_sha = s_build.get("flashArtifactSha256") or s_build.get("symbolSha256")
                    if not s_build.get("sameBuildVerified") or not s_sha or str(s_sha).lower() != actual_sha.lower():
                        report["issues"].append(
                            {
                                "code": "SESSION_SHA256_MISMATCH",
                                "message": "Image does not match session's sameBuildVerified build SHA256",
                            }
                        )
        except ValueError as exc:
            report["issues"].append({"code": "INVALID_SESSION", "message": str(exc)})

    device_name = str(target.get("device", "")).strip()
    report["device"] = device_name or None
    if is_placeholder_value(device_name) or "CONFIRM_REQUIRED" in device_name.upper():
        report["status"] = "UNKNOWN"
        report["issues"].append(
            {
                "code": "UNKNOWN_TARGET_MAPPING",
                "message": "project.json target.device is unset or placeholder; MCU Flash memory map is unconfirmed",
            }
        )
        return 3, report

    flash_cfg = project_cfg.get("flash")
    if not isinstance(flash_cfg, dict):
        report["issues"].append({"code": "MISSING_FLASH_CONFIG", "message": "project.json missing flash section"})
        return 1, report

    cfg_errors: list[str] = []
    allowed = _parse_range_list(flash_cfg.get("allowedRanges"), "flash.allowedRanges", cfg_errors, allow_empty=False)
    protected = _parse_range_list(flash_cfg.get("protectedRanges", []), "flash.protectedRanges", cfg_errors, allow_empty=True)
    for err in cfg_errors:
        report["issues"].append({"code": "INVALID_FLASH_RANGES", "message": err})

    report["allowedRanges"] = [
        {"name": n, "start": f"0x{s:08x}", "end": f"0x{e:08x}", "size": e - s} for n, s, e in allowed
    ]
    report["protectedRanges"] = [
        {"name": n, "start": f"0x{s:08x}", "end": f"0x{e:08x}", "size": e - s} for n, s, e in protected
    ]
    for a_name, a_s, a_e in allowed:
        for p_name, p_s, p_e in protected:
            if _ranges_overlap(a_s, a_e, p_s, p_e):
                report["issues"].append(
                    {
                        "code": "CONFIG_RANGE_OVERLAP",
                        "message": f"flash.allowedRanges ({a_name}) overlaps protectedRanges ({p_name})",
                    }
                )

    suffix = img_resolved.suffix.lower()
    if suffix in ELF_SUFFIXES:
        report["issues"].extend(_check_elf_artifact_markers(img_resolved, build_cfg))
        parsed = parse_elf32_load_intervals(img_resolved)
    elif suffix in HEX_SUFFIXES:
        try:
            parsed = parse_intel_hex_intervals(img_resolved)
        except UnicodeDecodeError as exc:
            parsed = {
                "ok": False,
                "status": "BLOCKED",
                "code": "INVALID_HEX_ENCODING",
                "error": f"Intel HEX file is not valid UTF-8 ASCII text: {exc}",
            }
    elif suffix in BIN_SUFFIXES:
        parsed = parse_bin_intervals(img_resolved, base_address, project_cfg)
    else:
        report["status"] = "UNKNOWN"
        report["issues"].append(
            {
                "code": "UNSUPPORTED_IMAGE_FORMAT",
                "message": f"Unsupported firmware image extension {suffix!r}; cannot determine load addresses safely",
            }
        )
        return 3, report

    report["imageFormat"] = parsed.get("format") or suffix.lstrip(".")
    if "nonLoadedSegments" in parsed:
        report["nonLoadedSegments"] = parsed["nonLoadedSegments"]
    if "startAddress" in parsed and parsed["startAddress"]:
        report["startAddress"] = parsed["startAddress"]

    if not parsed.get("ok"):
        report["status"] = parsed.get("status", "BLOCKED")
        report["issues"].append({"code": parsed.get("code", "PARSE_ERROR"), "message": parsed.get("error")})
        return (3 if report["status"] == "UNKNOWN" else 1), report

    merged_allowed = _merge_sorted_intervals([(s, e) for _, s, e in allowed])
    raw_intervals: list[dict[str, Any]] = parsed["writeIntervals"]
    public_intervals: list[dict[str, Any]] = []
    range_issues: list[dict[str, str]] = []

    for item in raw_intervals:
        w_start = item["startInt"]
        w_end = item["endInt"]
        pub = {k: v for k, v in item.items() if k not in ("startInt", "endInt")}
        public_intervals.append(pub)

        for p_name, p_start, p_end in protected:
            if _ranges_overlap(w_start, w_end, p_start, p_end):
                ov_s = max(w_start, p_start)
                ov_e = min(w_end, p_end)
                range_issues.append(
                    {
                        "code": "PROTECTED_RANGE_OVERLAP",
                        "message": (
                            f"Write interval {item['start']}..{item['end']} overlaps protected range "
                            f"'{p_name}' (0x{p_start:08x}..0x{p_end:08x}) at 0x{ov_s:08x}..0x{ov_e:08x}"
                        ),
                    }
                )

        if not any(a_start <= w_start and w_end <= a_end for a_start, a_end in merged_allowed):
            range_issues.append(
                {
                    "code": "OUTSIDE_ALLOWED_RANGE",
                    "message": (
                        f"Write interval {item['start']}..{item['end']} is not fully contained within "
                        "flash.allowedRanges"
                    ),
                }
            )

    report["writeIntervals"] = public_intervals
    report["issues"].extend(range_issues)
    range_ok = not range_issues and not cfg_errors
    report["flashRangeCheckPassed"] = range_ok

    is_bootloader = str(build_cfg.get("imageRole") or "").strip().lower() == "bootloader"
    default_flash_allowed = flash_cfg.get("defaultFlashAllowed")
    if (is_bootloader or default_flash_allowed is False) and not allow_bootloader_flash:
        report["issues"].append(
            {
                "code": "BOOTLOADER_FLASH_DISABLED_BY_DEFAULT",
                "message": (
                    "Bootloader profile disables flashing by default; pass explicit --allow-bootloader-flash "
                    "only within a separately authorized bootloader update workflow"
                ),
            }
        )

    if report["issues"]:
        report["status"] = "BLOCKED"
        return 1, report

    report["status"] = "PASS"
    return 0, report


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Verify ELF32/AXF, Intel HEX, or BIN actual load addresses, target ownership, and SHA256."
    )
    parser.add_argument("--image", required=True, help="Firmware image path (.axf, .elf, .hex, .bin).")
    parser.add_argument("--project", help="Path to target debug config JSON containing flash bounds and bindings.")
    parser.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    parser.add_argument("--workspace", help="Explicit workspace root used to enforce confinement and multi-profile checks.")
    parser.add_argument("--base-address", help="Explicit hex/int base address required for raw .bin images.")
    parser.add_argument("--expected-sha256", help="Optional build SHA256 digest to assert parity against disk image.")
    parser.add_argument("--session", help="Optional sessionId to verify provenance linkage.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument(
        "--allow-bootloader-flash",
        action="store_true",
        help="Explicitly authorize offline check of bootloader profiles (disabled by default).",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    args = parser.parse_args(argv)

    try:
        project_raw = resolve_project_config_arg(args.project, args.project_config)
    except ValueError as exc:
        err_payload = {
            "status": "ARGUMENT_CONFLICT",
            "code": "PROJECT_ARG_CONFLICT",
            "error": str(exc),
            "flashRangeCheckPassed": False,
            "flashAuthorized": False,
            "hardwareTouched": False,
        }
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if not project_raw:
        ws_root = canonicalize_windows_path(args.workspace or ".")
        profiles = detect_target_profiles(ws_root)
        if profiles:
            payload = {
                "status": "AMBIGUOUS_TARGET_PROFILE",
                "workspace": ws_root.as_posix(),
                "profiles": [p.relative_to(ws_root).as_posix() for p in profiles],
                "error": "Multiple target profiles exist under debug/targets/; pass --project or --project-config explicitly",
                "flashRangeCheckPassed": False,
                "flashAuthorized": False,
                "hardwareTouched": False,
            }
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(payload["error"], file=sys.stderr)
            return 1
        proj_arg = ws_root / "debug" / "project.json"
    else:
        proj_arg = Path(project_raw).expanduser()

    code, report = verify_flash_image(
        image_path=Path(args.image).expanduser(),
        project_config_path=proj_arg,
        base_address=args.base_address,
        expected_sha256=args.expected_sha256,
        workspace=Path(args.workspace).expanduser() if args.workspace else None,
        session_ref=args.session,
        explicit_data_home=args.data_home,
        allow_bootloader_flash=args.allow_bootloader_flash,
    )

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Flash image check: {report['status']} ({report.get('imageFormat', '?')})")
        print(f"  Image: {report['imagePath']}")
        for iv in report.get("writeIntervals", []):
            print(f"  Write: {iv['start']}..{iv['end']} ({iv['size']} bytes)")
        for issue in report.get("issues", []):
            print(f"  [{issue['code']}] {issue['message']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
