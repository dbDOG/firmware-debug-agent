#!/usr/bin/env python3
"""Offline ELF/AXF DWARF verification and optional GNU GDB line-table check."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__" or ".agents" in SCRIPT_DIR.parts:
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from firmware_debug_paths import (  # noqa: E402
    canonicalize_windows_path,
    check_confined_path,
    configure_utf8_stdio,
    decode_process_output,
    discover_station_path,
    infer_workspace_dir,
    is_placeholder_value,
    load_json_file,
    path_key,
    resolve_project_config_arg,
    resolve_session_path,
)

GDB_CANDIDATES: tuple[str, ...] = ("arm-none-eabi-gdb", "gdb-multiarch")
DWARF_SECTIONS: tuple[str, ...] = (".debug_info", ".debug_line", ".debug_abbrev")
VALID_BOARD_PARITY_LEVELS: tuple[str, ...] = (
    "none",
    "partial-code-sample",
    "full-image-verify",
    "trusted-flash-record",
)


def _infer_ws(proj_path: Path, proj_cfg: dict[str, Any], explicit_ws: Path | None) -> Path:
    if explicit_ws is not None:
        return canonicalize_windows_path(explicit_ws)
    binding = proj_cfg.get("binding") if isinstance(proj_cfg.get("binding"), dict) else {}
    raw_ws = str(binding.get("workspaceRoot") or "").strip()
    if raw_ws and not is_placeholder_value(raw_ws):
        return canonicalize_windows_path(raw_ws)
    if proj_path.parent.name == "targets" and proj_path.parent.parent.name == "debug":
        return proj_path.parent.parent.parent
    if proj_path.parent.name == "debug":
        return proj_path.parent.parent
    return proj_path.parent


def evaluate_symbol_trust(
    elf_path: Path,
    actual_sha256: str,
    elf_dwarf_valid: bool,
    *,
    project_config_path: Path | None = None,
    workspace: Path | None = None,
    session_ref: str | None = None,
    explicit_data_home: str | None = None,
    expected_source_commit: str | None = None,
    current_source_commit: str | None = None,
    board_firmware_confirmed: bool = False,
    board_parity_level: str | None = None,
    sampled_regions: str | None = None,
    board_identity: str | None = None,
) -> dict[str, Any]:
    """Separate ELF/DWARF format validity, build-source parity, and live board firmware parity."""
    reasons: list[str] = []
    if not elf_dwarf_valid:
        reasons.append("ELF/DWARF symbol and source line verification did not pass")

    matches_source_build = False
    profile_ok = True
    build_verified_evidence = False

    if project_config_path is not None:
        try:
            proj_resolved = canonicalize_windows_path(project_config_path)
            if not proj_resolved.is_file():
                profile_ok = False
                reasons.append(f"Profile config missing: {proj_resolved.as_posix()}")
            else:
                proj_cfg = load_json_file(proj_resolved)
                if not isinstance(proj_cfg, dict):
                    profile_ok = False
                    reasons.append("Profile config is not a JSON object")
                else:
                    ws_root = _infer_ws(proj_resolved, proj_cfg, workspace)
                    cfg_chk = check_confined_path(
                        project_config_path, [ws_root], workspace_root=ws_root, reject_reparse_in_workspace=True
                    )
                    elf_chk = check_confined_path(
                        elf_path, [ws_root], workspace_root=ws_root, reject_reparse_in_workspace=True
                    )
                    if not cfg_chk["ok"]:
                        profile_ok = False
                        reasons.append(f"Profile outside workspace boundary: {cfg_chk['error']}")
                    if not elf_chk["ok"]:
                        profile_ok = False
                        reasons.append(f"ELF outside workspace boundary: {elf_chk['error']}")

                    build_cfg = proj_cfg.get("build") if isinstance(proj_cfg.get("build"), dict) else {}
                    binding_cfg = proj_cfg.get("binding") if isinstance(proj_cfg.get("binding"), dict) else {}
                    raw_sym = str(build_cfg.get("symbolFile") or "").strip()
                    if raw_sym and not is_placeholder_value(raw_sym):
                        exp_sym = canonicalize_windows_path(
                            Path(raw_sym.replace("\\", "/"))
                            if Path(raw_sym.replace("\\", "/")).is_absolute()
                            else (ws_root / raw_sym.replace("\\", "/"))
                        )
                        if path_key(exp_sym) != path_key(elf_path):
                            profile_ok = False
                            reasons.append(
                                f"ELF path {elf_path.as_posix()} != profile build.symbolFile {exp_sym.as_posix()}"
                            )

                    if "expectedSymbolSha256" in build_cfg:
                        exp_sha = build_cfg.get("expectedSymbolSha256")
                        if not exp_sha:
                            reasons.append("Profile expectedSymbolSha256 is unset (unbuilt or unverified artifact)")
                        elif str(exp_sha).strip().lower() != actual_sha256.lower():
                            profile_ok = False
                            reasons.append(
                                f"Disk ELF SHA256 {actual_sha256} != profile expectedSymbolSha256 {exp_sha}"
                            )
                        else:
                            build_verified_evidence = True

                    freshness = str(
                        build_cfg.get("sourceFreshnessStatus")
                        or binding_cfg.get("sourceFreshnessStatus")
                        or ""
                    ).strip().upper()
                    if freshness in ("STALE_VS_HEAD", "UNVERIFIED", "STALE"):
                        reasons.append(
                            f"Profile marks existing disk artifact as {freshness} relative to current source HEAD"
                        )
                        build_verified_evidence = False
        except Exception as exc:
            profile_ok = False
            reasons.append(f"Failed to verify project profile binding: {exc}")

    if session_ref:
        try:
            sess_ws = infer_workspace_dir(workspace, project_config_path, elf_path)
            sess_path, _ = resolve_session_path(session_ref, explicit_data_home, workspace_dir=sess_ws)
            if not sess_path.is_file():
                reasons.append(f"Session record missing: {sess_path.as_posix()}")
            else:
                sess = load_json_file(sess_path)
                if isinstance(sess, dict):
                    s_build = sess.get("build") if isinstance(sess.get("build"), dict) else {}
                    s_sha = str(s_build.get("symbolSha256") or "").strip().lower()
                    if (
                        s_build.get("buildOutcome") == "SUCCESS"
                        and s_build.get("sameBuildVerified") is True
                        and s_sha == actual_sha256.lower()
                    ):
                        build_verified_evidence = True
                    else:
                        reasons.append("Session build provenance missing or SHA256 != disk ELF")
        except Exception as exc:
            reasons.append(f"Invalid session reference for trust verification: {exc}")

    if expected_source_commit and current_source_commit:
        if expected_source_commit.strip().lower() != current_source_commit.strip().lower():
            build_verified_evidence = False
            reasons.append(
                f"Artifact build commit {expected_source_commit} != current source HEAD {current_source_commit}"
            )
    elif expected_source_commit and not current_source_commit:
        build_verified_evidence = False
        reasons.append("Expected build commit provided without confirming current source HEAD")

    if not project_config_path and not session_ref:
        reasons.append("No verified session or bound project build provenance provided")

    matches_source_build = bool(profile_ok and build_verified_evidence)

    resolved_parity = (
        board_parity_level.strip().lower()
        if isinstance(board_parity_level, str) and board_parity_level.strip()
        else ("trusted-flash-record" if board_firmware_confirmed else "none")
    )
    if resolved_parity not in VALID_BOARD_PARITY_LEVELS:
        reasons.append(f"Unsupported board parity level: {resolved_parity!r}")
        resolved_parity = "none"

    whole_firmware_proven = resolved_parity in ("full-image-verify", "trusted-flash-record")
    local_sample_matched = resolved_parity == "partial-code-sample" or whole_firmware_proven
    matches_board = whole_firmware_proven

    if resolved_parity == "none":
        reasons.append(
            "Board running firmware parity unconfirmed (cannot assert AXF matches live MCU Flash; "
            "for pre-flashed boards, obtain attach/halt authorization, read VTOR + target Flash words "
            "without Reset/Flash, then re-evaluate with --board-parity-level partial-code-sample or full-image-verify)"
        )
    elif resolved_parity == "partial-code-sample":
        reasons.append(
            "Local machine-code sampling matched only the sampled regions "
            f"({sampled_regions or 'unspecified addresses'}); does NOT prove whole-firmware equivalence"
        )

    trusted = bool(elf_dwarf_valid and matches_source_build and whole_firmware_proven and profile_ok)
    partially_verified = bool(
        (not trusted)
        and elf_dwarf_valid
        and matches_source_build
        and resolved_parity == "partial-code-sample"
        and profile_ok
    )
    if trusted:
        trust_state = "TRUSTED"
    elif partially_verified:
        trust_state = "PARTIALLY_VERIFIED"
    else:
        trust_state = "UNTRUSTED"

    return {
        "symbolTrustState": trust_state,
        "sourceMappingAllowed": trusted,
        "scopedSourceInspectionAllowed": bool(trusted or partially_verified),
        "rawHardwareInspectionAllowed": True,
        "boardParityLevel": resolved_parity,
        "wholeFirmwareParityProven": whole_firmware_proven,
        "localCodeSampleMatched": local_sample_matched,
        "sampledRegions": sampled_regions,
        "boardIdentity": board_identity,
        "trustLayers": {
            "elfDwarfValid": bool(elf_dwarf_valid),
            "matchesCurrentSourceBuild": matches_source_build,
            "matchesBoardRunningFirmware": matches_board,
            "boardParityLevel": resolved_parity,
            "localCodeSampleMatched": local_sample_matched,
        },
        "symbolTrustReasons": [] if trusted else reasons,
    }


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a binary file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_elf32(path: Path) -> dict[str, Any]:
    """Parse minimal ELF32 headers and section names in pure Python without external tools."""
    data = path.read_bytes()
    if len(data) < 52 or data[:4] != b"\x7fELF":
        return {"validElf": False, "error": "missing ELF magic bytes"}

    ei_class = data[4]
    ei_data = data[5]
    if ei_class != 1:
        return {"validElf": False, "error": f"unsupported ELF class {ei_class} (expected ELF32=1)"}
    if ei_data not in (1, 2):
        return {"validElf": False, "error": f"invalid ELF endianness {ei_data}"}

    endian = "<" if ei_data == 1 else ">"
    e_type, e_machine, _e_version, e_entry, _e_phoff, e_shoff, _e_flags, _ehsize, _phent, _phnum, e_shentsize, e_shnum, e_shstrndx = struct.unpack(
        f"{endian}HHIIIIIHHHHHH", data[16:52]
    )

    sections: list[str] = []
    if e_shoff and e_shentsize >= 40 and e_shnum > 0 and e_shstrndx < e_shnum:
        shstr_off = e_shoff + e_shstrndx * e_shentsize
        if shstr_off + 40 <= len(data):
            _, _, _, _, strtab_offset, strtab_size, *_ = struct.unpack(
                f"{endian}IIIIIIIIII", data[shstr_off : shstr_off + 40]
            )
            strtab = data[strtab_offset : strtab_offset + strtab_size]
            for idx in range(e_shnum):
                off = e_shoff + idx * e_shentsize
                if off + 40 > len(data):
                    break
                sh_name = struct.unpack(f"{endian}I", data[off : off + 4])[0]
                if sh_name < len(strtab):
                    end = strtab.find(b"\x00", sh_name)
                    name = strtab[sh_name : end if end != -1 else len(strtab)].decode("ascii", errors="replace")
                    if name:
                        sections.append(name)

    dwarf_found = [sec for sec in DWARF_SECTIONS if sec in sections]
    return {
        "validElf": True,
        "endian": "little" if ei_data == 1 else "big",
        "eType": e_type,
        "eMachine": e_machine,
        "entryPoint": f"0x{e_entry:08x}",
        "entryPointThumbBit": bool(e_entry & 1),
        "sectionsCount": len(sections),
        "dwarfSectionsFound": dwarf_found,
        "hasDwarfSections": ".debug_info" in dwarf_found and ".debug_line" in dwarf_found,
    }


def resolve_gdb_executable(
    explicit_gdb: str | None = None,
    station_ref: str | None = None,
    data_home: str | None = None,
    workspace: str | Path | None = None,
) -> tuple[Path | None, str]:
    """Find GNU GDB executable from explicit arg, station/local-env config, or PATH without guessing fake paths."""
    if explicit_gdb and not is_placeholder_value(explicit_gdb):
        candidate = Path(explicit_gdb).expanduser().resolve(strict=False)
        return (candidate if candidate.exists() else None), f"explicit:{candidate.as_posix()}"

    station_path: Path | None = None
    try:
        station_path, _ = discover_station_path(station_ref, data_home, workspace_dir=workspace)
    except (FileNotFoundError, ValueError):
        station_path = None

    if station_path is not None and station_path.is_file():
        try:
            cfg = load_json_file(station_path)
        except (OSError, ValueError):
            cfg = None
        if isinstance(cfg, dict):
            configured = cfg.get("tools", {}).get("gdbPath")
            if configured and not is_placeholder_value(str(configured)):
                candidate = Path(str(configured)).expanduser().resolve(strict=False)
                return (candidate if candidate.exists() else None), f"station:{candidate.as_posix()}"

    for cmd in GDB_CANDIDATES:
        found = shutil.which(cmd)
        if found:
            return Path(found).resolve(strict=False), f"path:{cmd}"

    return None, "not-found"


def verify_symbols(
    elf_path: Path,
    symbol: str = "main",
    gdb_executable: Path | None = None,
    gdb_source: str = "not-found",
    *,
    project_config_path: Path | None = None,
    workspace: Path | None = None,
    session_ref: str | None = None,
    explicit_data_home: str | None = None,
    expected_source_commit: str | None = None,
    current_source_commit: str | None = None,
    board_firmware_confirmed: bool = False,
    board_parity_level: str | None = None,
    sampled_regions: str | None = None,
    board_identity: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Inspect ELF/AXF DWARF metadata, run GNU GDB symbol lookup, and evaluate 3-layer symbol trust."""
    try:
        elf_canon = canonicalize_windows_path(elf_path)
    except ValueError as exc:
        return 1, {
            "status": "INVALID_PATH",
            "elfPath": str(elf_path),
            "symbolTrustState": "UNTRUSTED",
            "sourceMappingAllowed": False,
            "rawHardwareInspectionAllowed": True,
            "trustLayers": {
                "elfDwarfValid": False,
                "matchesCurrentSourceBuild": False,
                "matchesBoardRunningFirmware": False,
            },
            "symbolTrustReasons": [str(exc)],
            "error": str(exc),
        }

    if not elf_canon.is_file():
        return 1, {
            "status": "MISSING_ELF",
            "elfPath": elf_canon.as_posix(),
            "symbolTrustState": "UNTRUSTED",
            "sourceMappingAllowed": False,
            "rawHardwareInspectionAllowed": True,
            "trustLayers": {
                "elfDwarfValid": False,
                "matchesCurrentSourceBuild": False,
                "matchesBoardRunningFirmware": False,
            },
            "symbolTrustReasons": [f"ELF/AXF file not found: {elf_canon.as_posix()}"],
            "error": f"ELF/AXF file not found: {elf_canon.as_posix()}",
        }

    elf_info = inspect_elf32(elf_canon)
    file_sha = sha256_file(elf_canon)
    report: dict[str, Any] = {
        "elfPath": elf_canon.as_posix(),
        "sizeBytes": elf_canon.stat().st_size,
        "sha256": file_sha,
        "symbolChecked": symbol,
        "elf": elf_info,
        "gdb": {"executable": gdb_executable.as_posix() if gdb_executable else None, "source": gdb_source},
    }

    trust_kwargs: dict[str, Any] = {
        "project_config_path": project_config_path,
        "workspace": workspace,
        "session_ref": session_ref,
        "explicit_data_home": explicit_data_home,
        "expected_source_commit": expected_source_commit,
        "current_source_commit": current_source_commit,
        "board_firmware_confirmed": board_firmware_confirmed,
        "board_parity_level": board_parity_level,
        "sampled_regions": sampled_regions,
        "board_identity": board_identity,
    }

    if not elf_info.get("validElf"):
        report["status"] = "INVALID_ELF"
        report["error"] = elf_info.get("error", "invalid ELF file")
        report.update(evaluate_symbol_trust(elf_path, file_sha, False, **trust_kwargs))
        return 1, report

    if gdb_executable is None:
        report["status"] = "MISSING_GDB"
        report["error"] = "GNU GDB (arm-none-eabi-gdb / gdb-multiarch) is not installed or configured"
        report.update(evaluate_symbol_trust(elf_path, file_sha, False, **trust_kwargs))
        return 2, report

    cmd = [
        str(gdb_executable),
        "-batch",
        "-nx",
        str(elf_canon),
        "-ex",
        f"info line {symbol}",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=False, timeout=15, check=False)
    except OSError as exc:
        report["status"] = "MISSING_GDB"
        report["error"] = f"failed to invoke GDB: {exc}"
        report.update(evaluate_symbol_trust(elf_path, file_sha, False, **trust_kwargs))
        return 2, report
    except subprocess.TimeoutExpired:
        report["status"] = "GDB_TIMEOUT"
        report["error"] = "GDB batch symbol check timed out after 15s"
        report.update(evaluate_symbol_trust(elf_path, file_sha, False, **trust_kwargs))
        return 1, report

    stdout_text = decode_process_output(proc.stdout or b"")
    stderr_text = decode_process_output(proc.stderr or b"")
    combined = f"{stdout_text}\n{stderr_text}".strip()
    report["gdb"]["exitCode"] = proc.returncode
    report["gdb"]["output"] = combined

    has_line_info = (
        "starts at address" in combined
        or (
            "No line number information" not in combined
            and "No symbol table" not in combined
            and "Line " in combined
        )
    )
    if proc.returncode == 0 and has_line_info and elf_info.get("hasDwarfSections"):
        report["status"] = "OK"
        report.update(evaluate_symbol_trust(elf_path, file_sha, True, **trust_kwargs))
        return 0, report

    report["status"] = "MISSING_DWARF"
    report["error"] = f"DWARF/source line info unavailable for symbol '{symbol}'"
    report.update(evaluate_symbol_trust(elf_path, file_sha, False, **trust_kwargs))
    return 1, report


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Verify ELF/AXF DWARF debug info and evaluate 3-layer symbol trust status."
    )
    parser.add_argument("--elf", required=True, help="Path to ELF or AXF symbol file.")
    parser.add_argument("--symbol", default="main", help="Symbol to verify line info for (default: main).")
    parser.add_argument("--gdb", help="Explicit GNU GDB executable path.")
    parser.add_argument("--station", help="Optional station JSON or stationId to read tools.gdbPath.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument("--project", help="Optional target debug config JSON for ownership and SHA256 verification.")
    parser.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    parser.add_argument("--workspace", help="Optional workspace root for confinement checking.")
    parser.add_argument("--session", help="Optional sessionId to verify build SHA256 provenance.")
    parser.add_argument("--expected-build-commit", help="Build commit recorded for this ELF artifact.")
    parser.add_argument("--current-source-commit", help="Current source HEAD commit to compare against build commit.")
    parser.add_argument(
        "--board-firmware-confirmed",
        action="store_true",
        help="Confirm physical board running firmware identity was verified against this build (equivalent to --board-parity-level trusted-flash-record).",
    )
    parser.add_argument(
        "--board-parity-level",
        choices=VALID_BOARD_PARITY_LEVELS,
        help=(
            "Explicit board-to-ELF parity evidence grade: 'none' (UNTRUSTED), "
            "'partial-code-sample' (PARTIALLY_VERIFIED: local sampled Flash words matched only, NOT whole-firmware equivalence), "
            "'full-image-verify' (TRUSTED: full Flash readback/CRC32/SHA-256 verified), or "
            "'trusted-flash-record' (TRUSTED: same-build verified flash provenance)."
        ),
    )
    parser.add_argument(
        "--sampled-regions",
        help="Optional description of VTOR/vector/function address ranges verified during partial-code-sample.",
    )
    parser.add_argument("--board-identity", help="Optional observed board runtime identity note (banner/version/VTOR).")
    parser.add_argument(
        "--require-trusted",
        action="store_true",
        help="Return non-zero exit code (4) if symbolTrustState is not TRUSTED.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)

    try:
        project_arg = resolve_project_config_arg(args.project, args.project_config)
    except ValueError as exc:
        err_payload = {"status": "ARGUMENT_CONFLICT", "code": "PROJECT_ARG_CONFLICT", "error": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if args.board_firmware_confirmed and args.board_parity_level in ("none", "partial-code-sample"):
        err_payload = {
            "status": "ARGUMENT_CONFLICT",
            "code": "PARITY_ARG_CONFLICT",
            "error": f"--board-firmware-confirmed conflicts with --board-parity-level {args.board_parity_level!r}.",
        }
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(err_payload["error"], file=sys.stderr)
        return 2

    inferred_ws = infer_workspace_dir(args.workspace, project_arg, args.elf)
    gdb_exe, gdb_source = resolve_gdb_executable(
        args.gdb,
        args.station,
        args.data_home,
        workspace=inferred_ws,
    )
    code, report = verify_symbols(
        elf_path=Path(args.elf).expanduser(),
        symbol=args.symbol,
        gdb_executable=gdb_exe,
        gdb_source=gdb_source,
        project_config_path=Path(project_arg).expanduser() if project_arg else None,
        workspace=Path(args.workspace).expanduser() if args.workspace else None,
        session_ref=args.session,
        explicit_data_home=args.data_home,
        expected_source_commit=args.expected_build_commit,
        current_source_commit=args.current_source_commit,
        board_firmware_confirmed=args.board_firmware_confirmed,
        board_parity_level=args.board_parity_level,
        sampled_regions=args.sampled_regions,
        board_identity=args.board_identity,
    )
    if args.require_trusted and code == 0 and report.get("symbolTrustState") != "TRUSTED":
        code = 4
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Symbol verification status: {report['status']} | trust={report.get('symbolTrustState')}")
        print(f"  ELF: {report['elfPath']}")
        if "sha256" in report:
            print(f"  SHA256: {report['sha256']}")
        if "elf" in report and report["elf"].get("validElf"):
            print(
                f"  DWARF sections: {report['elf']['dwarfSectionsFound']} "
                f"(entry={report['elf']['entryPoint']}, thumbBit={report['elf']['entryPointThumbBit']})"
            )
        if "trustLayers" in report:
            tl = report["trustLayers"]
            print(
                f"  Trust layers: dwarf={tl['elfDwarfValid']}, "
                f"build={tl['matchesCurrentSourceBuild']}, board={tl['matchesBoardRunningFirmware']}"
            )
        for reason in report.get("symbolTrustReasons", []):
            print(f"  trust-note: {reason}")
        if "error" in report:
            print(f"  error: {report['error']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
