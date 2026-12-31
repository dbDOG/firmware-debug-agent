#!/usr/bin/env python3
"""Read-only station preflight check for firmware-debug-gdb and workflow tools."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__" or ".agents" in SCRIPT_DIR.parts:
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from firmware_debug_paths import (  # noqa: E402
    canonicalize_windows_path,
    check_confined_path,
    configure_utf8_stdio,
    detect_target_profiles,
    discover_station_path,
    get_data_layout,
    infer_workspace_dir,
    is_placeholder_value,
    load_json_file,
    resolve_firmware_debug_home,
    resolve_project_config_arg,
)
from validate_configs import validate_project_config, validate_station_config  # noqa: E402

GDB_CANDIDATES: tuple[str, ...] = ("arm-none-eabi-gdb", "gdb-multiarch")


def default_port_listening_check(host: str, port: int, timeout: float = 0.2) -> bool:
    """Return True if a TCP server appears to be listening on host:port without altering processes."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _inspect_tool_path(configured: str | None, fallbacks: tuple[str, ...] = ()) -> dict[str, Any]:
    if is_placeholder_value(configured):
        discovered = next((shutil.which(cmd) for cmd in fallbacks if shutil.which(cmd)), None)
        return {
            "configured": configured,
            "status": "PLACEHOLDER_CONFIG",
            "exists": False,
            "pathFallback": discovered,
        }

    path_obj = Path(str(configured)).expanduser()
    exists = path_obj.exists()
    return {
        "configured": str(configured),
        "resolved": path_obj.resolve(strict=False).as_posix(),
        "status": "OK" if exists else "MISSING_TOOL",
        "exists": exists,
        "pathFallback": None if exists else next(
            (shutil.which(cmd) for cmd in fallbacks if shutil.which(cmd)), None
        ),
    }


JLINK_EXECUTABLES: tuple[str, ...] = (
    "JLink.exe",
    "JLinkExe",
    "JLinkGDBServerCL.exe",
    "JLinkGDBServerCLExe",
)


def _find_segger_versioned_dirs(base_dir: Path) -> list[str]:
    """Detect versioned SEGGER JLink directories (e.g. JLink_V900, JLink_V9.10b) containing tools."""
    parent = base_dir if base_dir.is_dir() else base_dir.parent
    if not parent.is_dir():
        return []
    matches = []
    for child in sorted(parent.iterdir()):
        if (
            child.is_dir()
            and child.name.startswith("JLink")
            and any((child / exe).is_file() for exe in JLINK_EXECUTABLES)
        ):
            matches.append(child.as_posix())
    return matches


def inspect_station(
    station_ref: str | None = None,
    project_path: str | None = None,
    explicit_data_home: str | None = None,
    intent: str = "preserve-attach",
    port_checker: Callable[[str, int], bool] = default_port_listening_check,
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Perform read-only station, tool path, and local GDB Server port preflight checks."""
    ws_dir = infer_workspace_dir(workspace, project_path)
    data_home, home_source = resolve_firmware_debug_home(explicit_data_home, workspace_dir=ws_dir)
    layout = get_data_layout(data_home, create=False)
    try:
        station_path, station_source = discover_station_path(
            station_ref, explicit_data_home, workspace_dir=ws_dir
        )
    except ValueError as exc:
        return {
            "dataHome": {"path": data_home.as_posix(), "source": home_source},
            "dataSubdirsExist": {k: v.exists() for k, v in layout.items() if k != "root"},
            "station": None,
            "project": None,
            "tools": {},
            "ports": {},
            "notes": [],
            "blockingReasons": [str(exc)],
            "status": "AMBIGUOUS_STATION",
        }
    except FileNotFoundError as exc:
        return {
            "dataHome": {"path": data_home.as_posix(), "source": home_source},
            "dataSubdirsExist": {k: v.exists() for k, v in layout.items() if k != "root"},
            "station": None,
            "project": None,
            "tools": {},
            "ports": {},
            "notes": [],
            "blockingReasons": [str(exc)],
            "status": "MISSING_STATION_CONFIG",
        }

    findings: dict[str, Any] = {
        "dataHome": {"path": data_home.as_posix(), "source": home_source},
        "dataSubdirsExist": {k: v.exists() for k, v in layout.items() if k != "root"},
        "station": {"path": station_path.as_posix(), "source": station_source},
        "project": None,
        "tools": {},
        "ports": {},
        "notes": [],
        "blockingReasons": [],
        "status": "READY",
    }

    if not station_path.is_file():
        findings["blockingReasons"].append(f"station config not found: {station_path.as_posix()}")
        findings["status"] = "MISSING_STATION_CONFIG"
        return findings

    station_cfg = load_json_file(station_path)
    station_validation = validate_station_config(station_cfg)
    findings["station"]["validation"] = station_validation
    if station_validation["errors"]:
        findings["blockingReasons"].extend(station_validation["errors"])

    if project_path:
        try:
            proj_resolved = canonicalize_windows_path(project_path)
        except ValueError as exc:
            findings["project"] = {"path": str(project_path), "errors": [str(exc)]}
            findings["blockingReasons"].append(str(exc))
            proj_resolved = None
        if proj_resolved is not None and not proj_resolved.is_file():
            findings["project"] = {"path": proj_resolved.as_posix(), "errors": ["project file missing"]}
            findings["blockingReasons"].append(f"project config not found: {proj_resolved.as_posix()}")
        elif proj_resolved is not None:
            ws_hint = (
                proj_resolved.parent.parent.parent
                if proj_resolved.parent.name == "targets" and proj_resolved.parent.parent.name == "debug"
                else (proj_resolved.parent.parent if proj_resolved.parent.name == "debug" else proj_resolved.parent)
            )
            p_chk = check_confined_path(
                project_path, [ws_hint], workspace_root=ws_hint, reject_reparse_in_workspace=True
            )
            if not p_chk["ok"]:
                findings["project"] = {"path": str(project_path), "errors": [p_chk["error"]]}
                findings["blockingReasons"].append(str(p_chk["error"]))
            else:
                proj_cfg = load_json_file(proj_resolved)
                proj_validation = validate_project_config(proj_cfg)
                findings["project"] = {"path": proj_resolved.as_posix(), "validation": proj_validation}
                if proj_validation["errors"]:
                    findings["blockingReasons"].extend(proj_validation["errors"])
    elif intent in ("preserve-attach", "launch"):
        profiles = detect_target_profiles(ws_dir or Path.cwd())
        if profiles:
            rel_profiles = [p.as_posix() for p in profiles]
            findings["blockingReasons"].append(
                f"AMBIGUOUS_TARGET_PROFILE: pass --project explicitly among {rel_profiles}"
            )

    tools = station_cfg.get("tools", {}) if isinstance(station_cfg, dict) else {}
    gdb_info = _inspect_tool_path(tools.get("gdbPath"), fallbacks=GDB_CANDIDATES)
    keil_info = _inspect_tool_path(tools.get("keilPath"))
    jlink_info = _inspect_tool_path(tools.get("jlinkInstallDir"))

    if jlink_info["status"] == "OK":
        jdir = Path(jlink_info["resolved"])
        exe_exists = any((jdir / name).is_file() for name in JLINK_EXECUTABLES)
        jlink_info["executableFound"] = exe_exists
        if not exe_exists:
            versioned = _find_segger_versioned_dirs(jdir)
            if versioned:
                jlink_info["versionedCandidates"] = versioned
                findings["notes"].append(
                    "jlinkInstallDir lacks JLink executable directly; select exact versioned JLink_V* directory"
                )

    findings["tools"] = {"gdb": gdb_info, "keil": keil_info, "jlink": jlink_info}

    # GNU GDB is mandatory for safe Preserve Attach in firmware-debug-gdb (ensures useGdb()==true).
    if intent in ("preserve-attach", "launch") and gdb_info["status"] != "OK":
        findings["blockingReasons"].append(
            f"GNU GDB unavailable ({gdb_info['status']}); safe source-level '{intent}' blocked"
        )

    gdb_srv = station_cfg.get("gdbServer", {}) if isinstance(station_cfg, dict) else {}
    host = str(gdb_srv.get("host", "localhost"))
    occupied_ports: list[str] = []
    for port_key, default_port in (("port", 2331), ("rttTelnetPort", 19021), ("swoPort", 2332)):
        port_val = gdb_srv.get(port_key, default_port)
        if isinstance(port_val, int) and 1 <= port_val <= 65535:
            listening = port_checker(host, port_val)
            findings["ports"][port_key] = {"host": host, "port": port_val, "listening": listening}
            if listening and port_key == "port":
                occupied_ports.append(f"{host}:{port_val}")

    if occupied_ports:
        findings["notes"].append(
            f"GDB Server port already listening ({', '.join(occupied_ports)}); inspect probe ownership before connecting or killing"
        )

    probe = station_cfg.get("probe", {}) if isinstance(station_cfg, dict) else {}
    preflight = station_cfg.get("preflight", {}) if isinstance(station_cfg, dict) else {}
    if probe.get("selection") == "auto-if-single":
        findings["notes"].append(
            "probe.selection is 'auto-if-single': runtime check_setup/list_devices must block if >1 probes are connected"
        )
    if not preflight.get("requireOfficialProbe", False):
        findings["notes"].append(
            "non-official/clones without readable SN allowed if single distinguishable probe and progressive capability checks pass"
        )

    if any(t["status"] == "PLACEHOLDER_CONFIG" for t in (gdb_info, jlink_info)):
        findings["status"] = "PLACEHOLDER_CONFIG"
    elif gdb_info["status"] != "OK" and intent in ("preserve-attach", "launch"):
        findings["status"] = "MISSING_GDB"
    elif occupied_ports:
        findings["status"] = "PORT_OCCUPIED"
    elif findings["blockingReasons"]:
        findings["status"] = "BLOCKED"

    return findings


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Run read-only station preflight checks without altering hardware or processes."
    )
    parser.add_argument(
        "--station",
        help="Station JSON path or stationId (defaults to FIRMWARE_DEBUG_STATION or unique station).",
    )
    parser.add_argument("--project", help="Optional target debug config JSON path to validate alongside station.")
    parser.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    parser.add_argument("--workspace", help="Optional target workspace root for local-env and target profile discovery.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument(
        "--intent",
        choices=("probe-test", "preserve-attach", "launch"),
        default="preserve-attach",
        help="Intended debug mode for readiness checks.",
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

    report = inspect_station(
        station_ref=args.station,
        project_path=project_arg,
        explicit_data_home=args.data_home,
        intent=args.intent,
        workspace=args.workspace,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Station preflight status: {report['status']}")
        print(f"  FIRMWARE_DEBUG_HOME ({report['dataHome']['source']}): {report['dataHome']['path']}")
        for name, info in report.get("tools", {}).items():
            print(f"  tool.{name}: {info['status']} ({info.get('configured')})")
        for reason in report.get("blockingReasons", []):
            print(f"  BLOCK: {reason}")
        for note in report.get("notes", []):
            print(f"  note: {note}")

    if report["status"] in ("READY", "PORT_OCCUPIED"):
        return 0
    if report["status"] == "MISSING_GDB":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
