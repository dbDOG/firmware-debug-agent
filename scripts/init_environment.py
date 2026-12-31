#!/usr/bin/env python3
"""Idempotent first-run environment initializer and read-only readiness checker."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__" or ".agents" in SCRIPT_DIR.parts:
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_station import GDB_CANDIDATES, JLINK_EXECUTABLES, _find_segger_versioned_dirs  # noqa: E402
from firmware_debug_paths import (  # noqa: E402
    AGENT_ROOT,
    DATA_SUBDIRS,
    canonicalize_windows_path,
    check_confined_path,
    configure_utf8_stdio,
    get_data_layout,
    infer_workspace_dir,
    inspect_reparse_chain,
    is_placeholder_value,
    is_reparse_point,
    is_within_root,
    lexical_abs_path,
    load_json_file,
    load_local_env_config,
    resolve_firmware_debug_home,
    validate_safe_identifier,
)
from validate_configs import validate_station_config  # noqa: E402

GDB_PLACEHOLDER = "<ARM_GNU_TOOLCHAIN_DIR>/bin/arm-none-eabi-gdb.exe"
JLINK_PLACEHOLDER = "<SEGGER_JLINK_DIR>"
KEIL_PLACEHOLDER = "<KEIL_INSTALL_DIR>/UV4/UV4.exe"
DEFAULT_STATION_ID = "local-default"


def _unique_existing_paths(candidates: list[Path]) -> list[Path]:
    seen: set[str] = set()
    unique: list[Path] = []
    for raw in candidates:
        try:
            canon = canonicalize_windows_path(raw)
        except ValueError:
            continue
        key = os.path.normcase(os.path.normpath(str(canon)))
        if key not in seen and canon.exists():
            seen.add(key)
            unique.append(canon)
    return unique


def _read_windows_registry_value(hive: Any, subkey: str, value_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(hive, subkey) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return str(val).strip() if val else None
    except OSError:
        return None


def _discover_gdb(
    *,
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    search_roots: list[Path],
) -> dict[str, Any]:
    candidates: list[tuple[Path, str]] = []
    for env_key in ("ARM_GNU_TOOLCHAIN_DIR", "GCC_ARM_PATH", "ARM_TOOLCHAIN_PATH"):
        raw = str(env.get(env_key) or "").strip()
        if not raw:
            continue
        base = Path(raw).expanduser()
        for exe in ("bin/arm-none-eabi-gdb.exe", "bin/arm-none-eabi-gdb", "arm-none-eabi-gdb.exe", "arm-none-eabi-gdb"):
            cand = base / exe
            if cand.is_file():
                candidates.append((cand, f"env:{env_key}"))

    cmd_names = ("arm-none-eabi-gdb.exe", "arm-none-eabi-gdb", "gdb-multiarch.exe", "gdb-multiarch")
    for cmd in cmd_names:
        found = which_fn(cmd)
        if found:
            candidates.append((Path(found), f"path:{cmd}"))

    patterns = (
        "Arm GNU Toolchain arm-none-eabi/*/bin/arm-none-eabi-gdb.exe",
        "GNU Arm Embedded Toolchain/*/bin/arm-none-eabi-gdb.exe",
        "GNU Tools ARM Embedded/*/bin/arm-none-eabi-gdb.exe",
        "xpack-arm-none-eabi-gcc*/bin/arm-none-eabi-gdb.exe",
        "arm-gnu-toolchain*/bin/arm-none-eabi-gdb",
        "arm*/bin/arm-none-eabi-gdb*",
    )
    for root in search_roots:
        if not root.is_dir():
            continue
        for pat in patterns:
            try:
                for match in sorted(root.glob(pat)):
                    if match.is_file():
                        candidates.append((match, f"standard-dir:{root.as_posix()}"))
            except OSError:
                continue

    unique = _unique_existing_paths([c[0] for c in candidates])
    if len(unique) == 1:
        chosen = unique[0]
        src = next((s for p, s in candidates if canonicalize_windows_path(p) == chosen), "auto")
        return {
            "status": "FOUND",
            "path": chosen.as_posix(),
            "source": src,
            "candidates": [chosen.as_posix()],
            "configuredValue": chosen.as_posix(),
        }
    if len(unique) > 1:
        return {
            "status": "AMBIGUOUS",
            "path": None,
            "source": "multiple",
            "candidates": [p.as_posix() for p in unique],
            "configuredValue": GDB_PLACEHOLDER,
        }
    return {
        "status": "MISSING",
        "path": None,
        "source": "not-found",
        "candidates": [],
        "configuredValue": GDB_PLACEHOLDER,
    }


def _discover_jlink(
    *,
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    search_roots: list[Path],
    registry_reader: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    candidates: list[tuple[Path, str]] = []
    env_dir = str(env.get("JLINK_DIR") or "").strip()
    if env_dir:
        cand = Path(env_dir).expanduser()
        if cand.is_dir() and any((cand / exe).is_file() for exe in JLINK_EXECUTABLES):
            candidates.append((cand, "env:JLINK_DIR"))

    for exe in JLINK_EXECUTABLES:
        found = which_fn(exe)
        if found:
            candidates.append((Path(found).parent, f"path:{exe}"))

    for root in search_roots:
        for segger_dir in (root / "SEGGER", root):
            if not segger_dir.is_dir():
                continue
            for matched in _find_segger_versioned_dirs(segger_dir):
                candidates.append((Path(matched), f"standard-dir:{segger_dir.as_posix()}"))

    if registry_reader is not None:
        for raw_dir in registry_reader("jlink"):
            p = Path(raw_dir).expanduser()
            if p.is_dir() and any((p / exe).is_file() for exe in JLINK_EXECUTABLES):
                candidates.append((p, "registry"))
    elif sys.platform == "win32":
        import winreg

        for hive, label in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
            val = _read_windows_registry_value(hive, "SOFTWARE\\SEGGER\\J-Link", "InstallPath")
            if val:
                p = Path(val).expanduser()
                if p.is_dir() and any((p / exe).is_file() for exe in JLINK_EXECUTABLES):
                    candidates.append((p, f"registry:{label}"))

    unique = _unique_existing_paths([c[0] for c in candidates])
    if len(unique) == 1:
        chosen = unique[0]
        src = next((s for p, s in candidates if canonicalize_windows_path(p) == chosen), "auto")
        return {
            "status": "FOUND",
            "path": chosen.as_posix(),
            "source": src,
            "candidates": [chosen.as_posix()],
            "configuredValue": chosen.as_posix(),
        }
    if len(unique) > 1:
        return {
            "status": "AMBIGUOUS",
            "path": None,
            "source": "multiple",
            "candidates": [p.as_posix() for p in unique],
            "configuredValue": JLINK_PLACEHOLDER,
        }
    return {
        "status": "MISSING",
        "path": None,
        "source": "not-found",
        "candidates": [],
        "configuredValue": JLINK_PLACEHOLDER,
    }


def _discover_keil(
    *,
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    search_roots: list[Path],
    registry_reader: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    candidates: list[tuple[Path, str]] = []
    for env_key in ("KEIL_PATH", "KEIL_UV4"):
        raw = str(env.get(env_key) or "").strip()
        if not raw:
            continue
        p = Path(raw).expanduser()
        if p.is_file():
            candidates.append((p, f"env:{env_key}"))
        elif (p / "UV4" / "UV4.exe").is_file():
            candidates.append((p / "UV4" / "UV4.exe", f"env:{env_key}"))

    for exe in ("UV4.exe", "UV4"):
        found = which_fn(exe)
        if found:
            candidates.append((Path(found), f"path:{exe}"))

    for root in search_roots:
        for rel in ("Keil_v5/UV4/UV4.exe", "Keil/UV4/UV4.exe", "UV4/UV4.exe"):
            cand = root / rel
            if cand.is_file():
                candidates.append((cand, f"standard-dir:{root.as_posix()}"))

    if registry_reader is not None:
        for raw_path in registry_reader("keil"):
            p = Path(raw_path).expanduser()
            for uv4 in (p, p / "UV4" / "UV4.exe", p.parent / "UV4" / "UV4.exe"):
                if uv4.is_file():
                    candidates.append((uv4, "registry"))
                    break
    elif sys.platform == "win32":
        import winreg

        for sub in ("SOFTWARE\\WOW6432Node\\Keil\\Products\\MDK", "SOFTWARE\\Keil\\Products\\MDK"):
            val = _read_windows_registry_value(winreg.HKEY_LOCAL_MACHINE, sub, "Path")
            if val:
                p = Path(val).expanduser()
                for uv4 in (p / "UV4" / "UV4.exe", p.parent / "UV4" / "UV4.exe"):
                    if uv4.is_file():
                        candidates.append((uv4, "registry:HKLM"))
                        break

    unique = _unique_existing_paths([c[0] for c in candidates])
    if len(unique) == 1:
        chosen = unique[0]
        src = next((s for p, s in candidates if canonicalize_windows_path(p) == chosen), "auto")
        return {
            "status": "FOUND",
            "path": chosen.as_posix(),
            "source": src,
            "candidates": [chosen.as_posix()],
            "configuredValue": chosen.as_posix(),
        }
    if len(unique) > 1:
        return {
            "status": "AMBIGUOUS",
            "path": None,
            "source": "multiple",
            "candidates": [p.as_posix() for p in unique],
            "configuredValue": KEIL_PLACEHOLDER,
        }
    return {
        "status": "MISSING",
        "path": None,
        "source": "not-found",
        "candidates": [],
        "configuredValue": KEIL_PLACEHOLDER,
    }


def _default_search_roots(env: Mapping[str, str]) -> list[Path]:
    roots: list[Path] = []
    for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        val = str(env.get(key) or "").strip()
        if val:
            roots.append(Path(val))
    if sys.platform != "win32":
        roots.extend([Path("/usr"), Path("/usr/local"), Path("/opt")])
    return roots


def discover_host_tools(
    *,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    search_roots: list[Path] | None = None,
    registry_reader: Callable[[str], list[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Auto-discover host Python, ARM GNU GDB, SEGGER J-Link, and Keil without guessing private paths."""
    env_map = os.environ if env is None else env
    roots = _default_search_roots(env_map) if search_roots is None else search_roots

    py_exe = Path(sys.executable).resolve(strict=False)
    py_info = {
        "status": "FOUND" if py_exe.is_file() else "MISSING",
        "path": py_exe.as_posix(),
        "version": platform.python_version(),
        "source": "sys.executable",
        "candidates": [py_exe.as_posix()] if py_exe.is_file() else [],
    }
    return {
        "python": py_info,
        "gdb": _discover_gdb(env=env_map, which_fn=which_fn, search_roots=roots),
        "jlink": _discover_jlink(env=env_map, which_fn=which_fn, search_roots=roots, registry_reader=registry_reader),
        "keil": _discover_keil(env=env_map, which_fn=which_fn, search_roots=roots, registry_reader=registry_reader),
    }


def _build_station_draft(station_id: str, tools: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "stationId": station_id,
        "probe": {
            "provider": "jlink",
            "interface": "SWD",
            "speedKHz": 4000,
            "selection": "auto-if-single",
            "serialNumber": None,
        },
        "uart": {
            "port": "COM_UNSET",
            "baudRate": 115200,
            "usbIdentity": {
                "vid": None,
                "pid": None,
                "serial": None,
                "pnpDeviceId": None,
            },
        },
        "tools": {
            "keilPath": tools["keil"]["configuredValue"],
            "jlinkInstallDir": tools["jlink"]["configuredValue"],
            "gdbPath": tools["gdb"]["configuredValue"],
        },
        "gdbServer": {
            "host": "localhost",
            "port": 2331,
            "rttTelnetPort": 19021,
            "swoPort": 2332,
        },
        "preflight": {
            "requireOfficialProbe": False,
            "requireSerialNumber": False,
            "allowUnknownHardwareVersion": True,
        },
    }


def _inspect_existing_sessions(sessions_dir: Path) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "totalFiles": 0,
        "unknownSessions": [],
        "incompleteSessions": [],
        "unreadableFiles": [],
    }
    if not sessions_dir.is_dir():
        return summary

    for spath in sorted(sessions_dir.glob("*.json")):
        summary["totalFiles"] += 1
        if not spath.is_file():
            continue
        try:
            loaded = load_json_file(spath)
        except (OSError, ValueError):
            summary["unreadableFiles"].append(spath.name)
            continue
        if not isinstance(loaded, dict):
            summary["unreadableFiles"].append(spath.name)
            continue
        ops = loaded.get("operations") if isinstance(loaded.get("operations"), dict) else {}
        final = loaded.get("final") if isinstance(loaded.get("final"), dict) else {}
        sid = str(loaded.get("sessionId") or spath.stem)
        is_unknown = (
            ops.get("status") == "UNKNOWN"
            or bool(ops.get("unknownLock"))
            or bool(ops.get("buildProcessMayStillBeRunning"))
        )
        is_incomplete = not bool(final.get("closed"))
        if is_unknown:
            summary["unknownSessions"].append(
                {
                    "sessionId": sid,
                    "file": spath.name,
                    "reason": ops.get("unknownReason") or "UNKNOWN state requires manual recovery inspection",
                }
            )
        elif is_incomplete:
            summary["incompleteSessions"].append(
                {
                    "sessionId": sid,
                    "file": spath.name,
                    "status": ops.get("status"),
                }
            )
    return summary


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-init-", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _resolve_target_data_home(
    explicit_data_home: str | None,
    *,
    env: Mapping[str, str],
    home_dir: Path | None,
    workspace_dir: Path | None,
) -> tuple[Path | None, str, dict[str, Any] | None]:
    if explicit_data_home is not None:
        raw_exp = str(explicit_data_home).strip()
        if is_placeholder_value(raw_exp):
            return (
                None,
                "explicit",
                {
                    "code": "INVALID_DATA_HOME",
                    "error": f"Explicit --data-home is empty or placeholder: {explicit_data_home!r}",
                    "recoveryHint": "Pass a concrete writable directory path via --data-home.",
                },
            )

    raw_home, source = resolve_firmware_debug_home(
        explicit_data_home, env=env, home_dir=home_dir, workspace_dir=workspace_dir
    )
    if source == "env" and is_placeholder_value(env.get("FIRMWARE_DEBUG_HOME")):
        return (
            None,
            source,
            {
                "code": "INVALID_DATA_HOME",
                "error": f"FIRMWARE_DEBUG_HOME contains a placeholder value: {env.get('FIRMWARE_DEBUG_HOME')!r}",
                "recoveryHint": "Set FIRMWARE_DEBUG_HOME to a concrete path or pass --data-home explicitly.",
            },
        )

    pre_resolve: str | Path = raw_home
    if source == "explicit" and explicit_data_home is not None:
        pre_resolve = Path(str(explicit_data_home).strip()).expanduser()
    elif source == "env":
        pre_resolve = Path(str(env.get("FIRMWARE_DEBUG_HOME", "")).strip()).expanduser()
    elif source == "local-env":
        local_cfg, local_path = load_local_env_config(workspace_dir)
        raw_local = str((local_cfg or {}).get("firmwareDebugHome") or "").strip()
        if raw_local:
            cand = Path(raw_local).expanduser()
            if not cand.is_absolute() and local_path is not None:
                cand = local_path.parent.parent / cand
            pre_resolve = cand
    elif source == "default":
        base_home = Path.home() if home_dir is None else Path(home_dir).expanduser()
        pre_resolve = base_home / ".firmware-debug"

    try:
        lex = lexical_abs_path(pre_resolve)
        canon = canonicalize_windows_path(pre_resolve)
    except ValueError as exc:
        code = str(exc).split(":", 1)[0] if ":" in str(exc) else "INVALID_DATA_HOME"
        return (
            None,
            source,
            {
                "code": code,
                "error": str(exc),
                "recoveryHint": "Choose a local absolute non-UNC path without '..' traversal segments.",
            },
        )

    rep_root = inspect_reparse_chain(lex)
    if os.path.lexists(lex) and is_reparse_point(lex):
        return (
            canon,
            source,
            {
                "code": "REPARSE_DATA_HOME_BLOCKED",
                "error": f"Target dataHome is a symlink/NTFS Junction: {lex.as_posix()}",
                "recoveryHint": "Point --data-home or FIRMWARE_DEBUG_HOME to an ordinary directory, not a link.",
            },
        )
    if rep_root["hasReparsePoint"]:
        return (
            canon,
            source,
            {
                "code": "REPARSE_DATA_HOME_BLOCKED",
                "error": f"Target dataHome traverses symlink/Junction {rep_root['reparseNodes']}: {lex.as_posix()}",
                "recoveryHint": "Choose a direct ordinary directory path without reparse-point segments.",
            },
        )

    if is_within_root(canon, AGENT_ROOT):
        return (
            canon,
            source,
            {
                "code": "AGENT_REPO_WRITE_BLOCKED",
                "error": f"Refusing to place FIRMWARE_DEBUG_HOME inside Skill/tool directory: {canon.as_posix()}",
                "recoveryHint": "Select a dedicated runtime directory outside Skill or tool repositories.",
            },
        )

    if os.path.lexists(canon) and not canon.is_dir():
        return (
            canon,
            source,
            {
                "code": "DATA_HOME_PATH_CONFLICT",
                "error": f"Target dataHome exists as a non-directory file: {canon.as_posix()}",
                "recoveryHint": "Remove or rename the conflicting file, or choose a different --data-home.",
            },
        )

    return canon, source, None


def _resolve_requested_station_id(
    explicit_station: str | None,
    *,
    env: Mapping[str, str],
    workspace_dir: Path | None,
) -> tuple[str | None, str, dict[str, Any] | None]:
    if explicit_station is not None and explicit_station.strip():
        raw_id = explicit_station.strip()
        src = "explicit"
    elif str(env.get("FIRMWARE_DEBUG_STATION") or "").strip():
        raw_id = str(env["FIRMWARE_DEBUG_STATION"]).strip()
        src = "env:FIRMWARE_DEBUG_STATION"
    else:
        local_cfg, _ = load_local_env_config(workspace_dir)
        local_st = str((local_cfg or {}).get("defaultStation") or "").strip()
        if local_st and not is_placeholder_value(local_st):
            raw_id = local_st
            src = "local-env:defaultStation"
        else:
            raw_id = DEFAULT_STATION_ID
            src = "default"

    if any(sep in raw_id for sep in ("/", "\\")) or raw_id.lower().endswith(".json"):
        return (
            None,
            src,
            {
                "code": "INVALID_STATION_ID",
                "error": f"Station ID for init must be an identifier, not a path: {raw_id!r}",
                "recoveryHint": "Pass a station identifier like 'local-default' or 'bench-01'.",
            },
        )

    try:
        safe_id = validate_safe_identifier(raw_id, label="stationId")
    except ValueError as exc:
        return (
            None,
            src,
            {
                "code": "INVALID_STATION_ID",
                "error": str(exc),
                "recoveryHint": "Use an alphanumeric/Unicode identifier without traversal characters.",
            },
        )
    return safe_id, src, None


def _collect_missing_dependencies(
    host_tools: dict[str, dict[str, Any]],
    station_cfg: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    missing: list[dict[str, Any]] = []
    warnings: list[str] = []

    tools_sec = station_cfg.get("tools", {}) if isinstance(station_cfg, dict) else {}
    tool_checks = (
        ("gdb", "gdbPath", True, "Install ARM GNU Toolchain (arm-none-eabi-gdb) and set station tools.gdbPath or PATH"),
        ("jlink", "jlinkInstallDir", True, "Install SEGGER J-Link software and set station tools.jlinkInstallDir"),
        ("keil", "keilPath", False, "Optional: Keil MDK (µVision / UV4.exe) is needed only for Keil .uvprojx/.uvproj builds/flashes (MDK 5 uses UV4.exe; Keil 4 is not required)."),
    )
    for key, field, required_gdb_dbg, guidance in tool_checks:
        configured = tools_sec.get(field) if isinstance(tools_sec, dict) else None
        discovered = host_tools[key]
        if configured and not is_placeholder_value(str(configured)):
            resolved = Path(str(configured)).expanduser()
            if not resolved.exists():
                missing.append(
                    {
                        "dependency": key,
                        "stationField": f"tools.{field}",
                        "status": "MISSING_CONFIGURED_PATH",
                        "configured": str(configured),
                        "requiredFor": "gdb" if key != "keil" else "keil-build",
                        "guidance": guidance,
                    }
                )
        else:
            status = "AMBIGUOUS_HOST_CANDIDATES" if discovered["status"] == "AMBIGUOUS" else "UNCONFIGURED"
            entry: dict[str, Any] = {
                "dependency": key,
                "stationField": f"tools.{field}",
                "status": status,
                "candidates": discovered["candidates"],
                "requiredFor": "gdb" if required_gdb_dbg else "keil-build",
                "guidance": guidance,
            }
            if key == "keil":
                entry["requirementLevel"] = "optional"
                entry["optionalStatus"] = "OPTIONAL / NOT_INSTALLED"
            missing.append(entry)

    uart_sec = station_cfg.get("uart", {}) if isinstance(station_cfg, dict) else {}
    if isinstance(uart_sec, dict) and is_placeholder_value(uart_sec.get("port")):
        warnings.append("uart.port is COM_UNSET (configure before UART log capture)")
    if isinstance(station_cfg, dict):
        probe_sec = station_cfg.get("probe", {})
        if isinstance(probe_sec, dict) and probe_sec.get("serialNumber") is None:
            warnings.append("probe.serialNumber is null (auto-if-single mode: ensure only one probe on USB)")

    missing.append(
        {
            "dependency": "mcp-servers",
            "stationField": None,
            "status": "EXTERNAL_HOST_MANAGED",
            "requiredFor": "live-hardware",
            "guidance": "Register J-Link MCP (v0.8.0+) and Serial Agent MCP independently in your AI CLI host.",
        }
    )
    return missing, warnings


def run_init_environment(
    *,
    explicit_data_home: str | None = None,
    station_id: str | None = None,
    workspace: str | Path | None = None,
    dry_run: bool = False,
    check_only: bool = False,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    search_roots: list[Path] | None = None,
    registry_reader: Callable[[str], list[str]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Initialize or read-only check FIRMWARE_DEBUG_HOME without overwriting existing configs or migrating data."""
    if dry_run and check_only:
        return 1, {
            "status": "FAILED",
            "code": "INVALID_FLAGS",
            "error": "--dry-run and --check cannot be used together",
            "recoveryHint": "Use --dry-run to preview writes or --check for read-only readiness inspection.",
        }

    env_map = os.environ if env is None else env
    ws_dir = infer_workspace_dir(workspace) if workspace is not None else (infer_workspace_dir(None) if home_dir is None else None)
    mode = "check" if check_only else ("dry-run" if dry_run else "init")

    data_home, home_source, home_err = _resolve_target_data_home(
        explicit_data_home, env=env_map, home_dir=home_dir, workspace_dir=ws_dir
    )
    if home_err is not None or data_home is None:
        return 1, {
            "status": "FAILED",
            "mode": mode,
            "dataHome": {"path": data_home.as_posix() if data_home else explicit_data_home, "source": home_source},
            "allExistingHistoryPreserved": True,
            ** (home_err or {"code": "INVALID_DATA_HOME", "error": "Unable to resolve dataHome"}),
        }

    requested_id, station_src, id_err = _resolve_requested_station_id(
        station_id, env=env_map, workspace_dir=ws_dir
    )
    if id_err is not None or requested_id is None:
        return 1, {
            "status": "FAILED",
            "mode": mode,
            "dataHome": {"path": data_home.as_posix(), "source": home_source},
            "allExistingHistoryPreserved": True,
            ** (id_err or {"code": "INVALID_STATION_ID", "error": "Invalid stationId"}),
        }

    layout = get_data_layout(data_home, create=False)
    for sub_name in DATA_SUBDIRS:
        sub_path = layout[sub_name]
        if os.path.lexists(sub_path):
            if is_reparse_point(sub_path):
                return 1, {
                    "status": "FAILED",
                    "mode": mode,
                    "code": "REPARSE_SUBDIR_BLOCKED",
                    "dataHome": {"path": data_home.as_posix(), "source": home_source},
                    "error": f"Subdirectory {sub_path.as_posix()} is a symlink/Junction",
                    "recoveryHint": "Replace the link with a plain directory or choose another --data-home.",
                    "allExistingHistoryPreserved": True,
                }
            if not sub_path.is_dir():
                return 1, {
                    "status": "FAILED",
                    "mode": mode,
                    "code": "DATA_HOME_PATH_CONFLICT",
                    "dataHome": {"path": data_home.as_posix(), "source": home_source},
                    "error": f"Expected directory at {sub_path.as_posix()}, found non-directory file",
                    "recoveryHint": "Move or remove the conflicting file before re-running init.",
                    "allExistingHistoryPreserved": True,
                }

    host_tools = discover_host_tools(
        env=env_map,
        which_fn=which_fn,
        search_roots=search_roots,
        registry_reader=registry_reader,
    )
    existing_sessions = _inspect_existing_sessions(layout["sessions"])
    stations_dir = layout["stations"]
    existing_station_files = sorted(stations_dir.glob("*.json")) if stations_dir.is_dir() else []

    dir_actions: dict[str, str] = {}
    planned_creations: list[str] = []
    for sub_name in DATA_SUBDIRS:
        sp = layout[sub_name]
        if sp.is_dir():
            dir_actions[sub_name] = "REUSED"
        elif check_only:
            dir_actions[sub_name] = "MISSING"
        elif dry_run:
            dir_actions[sub_name] = "WOULD_CREATE"
            planned_creations.append(sp.as_posix())
        else:
            dir_actions[sub_name] = "CREATED"

    station_action = "NONE"
    station_path = stations_dir / f"{requested_id}.json"
    effective_station_cfg: dict[str, Any] | None = None
    station_validation: dict[str, list[str]] | None = None
    conflicts: list[dict[str, Any]] = []

    if len(existing_station_files) > 1:
        station_action = "CONFLICT_AMBIGUOUS_STATIONS"
        conflicts.append(
            {
                "code": "AMBIGUOUS_STATION",
                "files": [p.as_posix() for p in existing_station_files],
                "message": "Multiple station configs already exist; refusing to modify or guess.",
                "recoveryHint": "Keep a single active station JSON under stations/ or pass --station matching the intended profile.",
            }
        )
    elif len(existing_station_files) == 1:
        only_path = existing_station_files[0]
        loaded_station = load_json_file(only_path) if only_path.is_file() else None
        existing_id = str((loaded_station or {}).get("stationId") or only_path.stem) if isinstance(loaded_station, dict) else only_path.stem
        explicit_differs = (
            bool((station_id and station_id.strip()) or station_src in ("env:FIRMWARE_DEBUG_STATION", "local-env:defaultStation"))
            and requested_id != existing_id
            and requested_id != only_path.stem
        )
        if explicit_differs:
            station_path = only_path
            station_action = "CONFLICT_STATION_ID_MISMATCH"
            conflicts.append(
                {
                    "code": "STATION_CONFLICT",
                    "existingPath": only_path.as_posix(),
                    "existingStationId": existing_id,
                    "requestedStationId": requested_id,
                    "message": (
                        f"Existing station '{existing_id}' ({only_path.name}) conflicts with requested "
                        f"--station '{requested_id}'. Refusing overwrite or creating an ambiguous duplicate."
                    ),
                    "recoveryHint": f"Re-run with --station {existing_id} to reuse it, or use a separate --data-home.",
                }
            )
            if isinstance(loaded_station, dict):
                effective_station_cfg = loaded_station
                station_validation = validate_station_config(loaded_station)
        else:
            station_path = only_path
            station_action = "REUSED_EXISTING"
            if station_src == "default":
                station_src = "existing-station"
            if isinstance(loaded_station, dict):
                effective_station_cfg = loaded_station
                station_validation = validate_station_config(loaded_station)
                if station_validation["errors"]:
                    conflicts.append(
                        {
                            "code": "EXISTING_STATION_INVALID",
                            "existingPath": only_path.as_posix(),
                            "errors": station_validation["errors"],
                            "message": "Existing station JSON has schema errors; refusing silent rewrite.",
                            "recoveryHint": "Fix the validation errors manually in the existing station JSON.",
                        }
                    )
            else:
                conflicts.append(
                    {
                        "code": "EXISTING_STATION_CORRUPT",
                        "existingPath": only_path.as_posix(),
                        "message": "Existing station JSON is not a JSON object; refusing overwrite.",
                        "recoveryHint": "Inspect or repair the existing JSON file manually before re-checking.",
                    }
                )
    else:
        draft = _build_station_draft(requested_id, host_tools)
        station_validation = validate_station_config(draft)
        effective_station_cfg = draft
        if check_only:
            station_action = "MISSING_STATION_CONFIG"
        elif dry_run:
            station_action = "WOULD_CREATE"
            planned_creations.append(station_path.as_posix())
        else:
            station_action = "CREATED"

    if not dry_run and not check_only and not conflicts:
        try:
            get_data_layout(data_home, create=True)
            if station_action == "CREATED" and effective_station_cfg is not None:
                _atomic_write_json(station_path, effective_station_cfg)
        except OSError as exc:
            return 1, {
                "status": "FAILED",
                "mode": mode,
                "code": "DATA_HOME_WRITE_FAILED",
                "dataHome": {"path": data_home.as_posix(), "source": home_source},
                "error": f"Failed writing to {data_home.as_posix()}: {exc}",
                "recoveryHint": "Verify directory permissions/disk space; never falling back silently to another path.",
                "allExistingHistoryPreserved": True,
            }

    missing_deps, advisory_warnings = _collect_missing_dependencies(host_tools, effective_station_cfg)
    if existing_sessions["unknownSessions"]:
        advisory_warnings.append(
            f"Preserved {len(existing_sessions['unknownSessions'])} existing UNKNOWN session(s); inspect with session_record.py show/resolve-recovery before hardware operations."
        )
    if existing_sessions["incompleteSessions"]:
        advisory_warnings.append(
            f"Preserved {len(existing_sessions['incompleteSessions'])} incomplete/unclosed session(s)."
        )

    critical_missing = any(
        d["requiredFor"] == "gdb" and d["status"] != "EXTERNAL_HOST_MANAGED" for d in missing_deps
    )
    optional_keil_missing = any(d["dependency"] == "keil" for d in missing_deps)

    if conflicts:
        readiness = "CONFLICT"
        overall_status = "CONFLICT"
        exit_code = 1
    elif check_only and (
        not data_home.is_dir()
        or any(v == "MISSING" for v in dir_actions.values())
        or station_action == "MISSING_STATION_CONFIG"
    ):
        readiness = "NOT_INITIALIZED"
        overall_status = "NOT_INITIALIZED"
        exit_code = 1
    elif critical_missing:
        readiness = "PENDING_CONFIG"
        overall_status = "PENDING_CONFIG" if check_only else ("DRY_RUN_PENDING_CONFIG" if dry_run else "INITIALIZED_PENDING_CONFIG")
        exit_code = 1 if check_only else 0
    elif optional_keil_missing:
        readiness = "READY_WITHOUT_KEIL"
        overall_status = "READY_WITHOUT_KEIL" if check_only else ("DRY_RUN_READY_WITHOUT_KEIL" if dry_run else "INITIALIZED_READY_WITHOUT_KEIL")
        exit_code = 0
    else:
        readiness = "READY"
        overall_status = "READY" if check_only else ("DRY_RUN_READY" if dry_run else "INITIALIZED_READY")
        exit_code = 0

    return exit_code, {
        "schemaVersion": 1,
        "status": overall_status,
        "readinessStatus": readiness,
        "mode": mode,
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataHome": {"path": data_home.as_posix(), "source": home_source},
        "directories": {name: {"path": layout[name].as_posix(), "action": dir_actions[name]} for name in DATA_SUBDIRS},
        "station": {
            "path": station_path.as_posix(),
            "stationId": effective_station_cfg.get("stationId", requested_id) if effective_station_cfg else requested_id,
            "source": station_src,
            "action": station_action,
            "validation": station_validation,
            "previewDraft": effective_station_cfg if dry_run and station_action == "WOULD_CREATE" else None,
        },
        "plannedCreations": planned_creations,
        "discoveredTools": host_tools,
        "missingDependencies": missing_deps,
        "conflicts": conflicts,
        "existingSessions": existing_sessions,
        "warnings": advisory_warnings,
        "allExistingHistoryPreserved": True,
        "writesPerformed": not dry_run and not check_only and not conflicts,
    }


def _print_human_summary(report: dict[str, Any]) -> None:
    print(f"Environment init ({report.get('mode')}): {report['status']} [readiness={report.get('readinessStatus')}]")
    dh = report.get("dataHome") or {}
    print(f"  FIRMWARE_DEBUG_HOME ({dh.get('source')}): {dh.get('path')}")
    for name, info in (report.get("directories") or {}).items():
        print(f"  dir.{name}: {info['action']} ({info['path']})")
    st = report.get("station") or {}
    if st:
        print(f"  station ({st.get('stationId')}): {st.get('action')} ({st.get('path')})")
    for tool_name, info in (report.get("discoveredTools") or {}).items():
        print(f"  tool.{tool_name}: {info.get('status')} ({info.get('path') or info.get('configuredValue') or 'none'})")
    for dep in report.get("missingDependencies") or []:
        if dep.get("status") == "EXTERNAL_HOST_MANAGED":
            continue
        if dep.get("requirementLevel") == "optional" and dep.get("optionalStatus"):
            print(f"  {dep['optionalStatus']} [{dep['dependency']}]: {dep['guidance']}")
        else:
            print(f"  MISSING/UNCONFIGURED [{dep['dependency']}]: {dep['status']} -> {dep['guidance']}")
    for conflict in report.get("conflicts") or []:
        print(f"  CONFLICT [{conflict['code']}]: {conflict['message']} | hint: {conflict['recoveryHint']}")
    sess = report.get("existingSessions") or {}
    if sess.get("unknownSessions"):
        print(f"  WARNING: preserved {len(sess['unknownSessions'])} UNKNOWN session(s)")
    if report.get("error"):
        print(f"  ERROR [{report.get('code')}]: {report['error']}")
        if report.get("recoveryHint"):
            print(f"  HINT: {report['recoveryHint']}")


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Idempotent first-run initialization and read-only check for FIRMWARE_DEBUG_HOME."
    )
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME path.")
    parser.add_argument("--station", help="Explicit stationId for initial station draft (default: local-default).")
    parser.add_argument("--workspace", help="Optional firmware workspace root for local .agents env discovery.")
    parser.add_argument("--dry-run", action="store_true", help="Preview files/dirs to create without writing disk.")
    parser.add_argument("--check", action="store_true", help="Read-only environment readiness check (no writes).")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    args = parser.parse_args(argv)

    code, report = run_init_environment(
        explicit_data_home=args.data_home,
        station_id=args.station,
        workspace=args.workspace,
        dry_run=args.dry_run,
        check_only=args.check,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_human_summary(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
