#!/usr/bin/env python3
"""Read-only firmware project discovery and safe debug/project.json draft generator."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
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
    is_reparse_point,
    load_json_file,
    path_key,
)

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".firmware-debug",
        ".agents",
    }
)
KEIL_PROJECT_SUFFIXES: tuple[str, ...] = (".uvprojx", ".uvproj")
CPUTYPE_RE = re.compile(r'CPUTYPE\s*\(\s*"([^"]+)"\s*\)', re.IGNORECASE)
NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9._-]+")
USER_PROG_PHASES: tuple[str, ...] = ("BeforeCompile", "BeforeMake", "AfterMake")


def _to_workspace_rel(path: Path, workspace: Path) -> str:
    try:
        canon_p = canonicalize_windows_path(path)
        canon_ws = canonicalize_windows_path(workspace)
        return canon_p.relative_to(canon_ws).as_posix()
    except ValueError:
        return path.resolve(strict=False).as_posix()


def _resolve_xml_rel_dir(base_dir: Path, raw_dir: str, workspace: Path | None = None) -> tuple[Path, str | None]:
    cleaned = raw_dir.strip()
    if cleaned.startswith(("\\\\", "//")):
        return base_dir.resolve(strict=False), f"UNC_PATH_REJECTED: OutputDirectory uses UNC/network path {cleaned!r}"
    if not cleaned:
        cand = base_dir
    else:
        win_probe = PureWindowsPath(cleaned)
        if win_probe.drive or cleaned.startswith("/"):
            cand = Path(cleaned)
        else:
            cand = base_dir / cleaned.replace("\\", "/")
    try:
        resolved = canonicalize_windows_path(cand)
    except ValueError as exc:
        return base_dir.resolve(strict=False), str(exc)

    if workspace is not None:
        chk = check_confined_path(
            cand,
            [workspace],
            workspace_root=workspace,
            reject_reparse_in_workspace=True,
            deny_agent_write=True,
        )
        if not chk["ok"]:
            return resolved, str(chk["error"])
    return resolved, None


def _extract_user_programs(target_el: ET.Element) -> dict[str, Any]:
    """Extract BeforeCompile, BeforeMake, and AfterMake custom command settings from Keil XML."""
    common = target_el.find("TargetOption/TargetCommonOption")
    phases: dict[str, Any] = {}
    enabled_entries: list[dict[str, str]] = []
    if common is not None:
        for phase in USER_PROG_PHASES:
            node = common.find(phase)
            if node is None:
                continue
            run1 = node.findtext("RunUserProg1", default="0").strip() == "1"
            run2 = node.findtext("RunUserProg2", default="0").strip() == "1"
            cmd1 = node.findtext("UserProg1Name", default="").strip()
            cmd2 = node.findtext("UserProg2Name", default="").strip()
            phases[phase] = {
                "run1": run1,
                "cmd1": cmd1,
                "run2": run2,
                "cmd2": cmd2,
            }
            if run1:
                enabled_entries.append({"phase": phase, "slot": "RunUserProg1", "command": cmd1})
            if run2:
                enabled_entries.append({"phase": phase, "slot": "RunUserProg2", "command": cmd2})
    return {
        "hasEnabledUserPrograms": bool(enabled_entries),
        "enabledEntries": enabled_entries,
        "phases": phases,
    }


def _infer_architecture(cpu_text: str, device_name: str) -> str:
    match = CPUTYPE_RE.search(cpu_text or "")
    if match:
        return match.group(1).strip().lower()
    lowered = f"{cpu_text} {device_name}".lower()
    for arch in ("cortex-m33", "cortex-m7", "cortex-m4", "cortex-m3", "cortex-m0+", "cortex-m0"):
        if arch in lowered:
            return arch
    return "UNKNOWN_CONFIRM_REQUIRED"


def _describe_artifact(path: Path, workspace: Path | None, compute_hash: bool = True) -> dict[str, Any]:
    exists = path.is_file()
    info: dict[str, Any] = {
        "path": _to_workspace_rel(path, workspace) if workspace else path.as_posix(),
        "absPath": path.as_posix(),
        "exists": exists,
    }
    if exists:
        stat = path.stat()
        info["sizeBytes"] = stat.st_size
        info["mtimeNs"] = stat.st_mtime_ns
        info["mtimeIso"] = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        if compute_hash:
            info["sha256"] = sha256_file(path)
    return info


def discover_keil_projects(workspace: Path) -> dict[str, list[Path]]:
    """Scan workspace for Keil project (.uvprojx/.uvproj) and workspace (.uvmpw) files, ignoring reparse dirs."""
    projects: list[Path] = []
    uvmpw_files: list[Path] = []
    skipped_reparse: list[Path] = []
    root = canonicalize_windows_path(workspace)
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS:
                continue
            cand_dir = cur / d
            if is_reparse_point(cand_dir):
                skipped_reparse.append(cand_dir)
                continue
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            lowered = name.lower()
            cand_file = cur / name
            if is_reparse_point(cand_file):
                continue
            if lowered.endswith(KEIL_PROJECT_SUFFIXES):
                projects.append(canonicalize_windows_path(cand_file))
            elif lowered.endswith(".uvmpw"):
                uvmpw_files.append(canonicalize_windows_path(cand_file))
    return {"projects": projects, "workspaces": uvmpw_files, "skippedReparseDirs": skipped_reparse}


def discover_other_build_systems(workspace: Path) -> dict[str, list[str]]:
    """Read-only hint scan for non-Keil CMake/EIDE projects without invoking builds or following reparse dirs."""
    cmake_dirs: list[str] = []
    eide_dirs: list[str] = []
    root = canonicalize_windows_path(workspace)
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not is_reparse_point(cur / d))
        if "CMakeLists.txt" in filenames:
            has_presets = "CMakePresets.json" in filenames or "CMakeUserPresets.json" in filenames
            cmake_subdir = cur / "cmake"
            has_cross = cmake_subdir.is_dir() and any(cmake_subdir.glob("*.cmake"))
            if has_presets or has_cross:
                cmake_dirs.append(_to_workspace_rel(cur, root))
        if cur.name == ".eide" and "eide.yml" in filenames:
            eide_dirs.append(_to_workspace_rel(cur.parent, root))
    return {"cmake": sorted(cmake_dirs), "eide": sorted(eide_dirs)}


def parse_keil_project(
    project_path: Path, workspace: Path | None = None, *, compute_hash: bool = True
) -> dict[str, Any]:
    """Parse Keil .uvprojx/.uvproj XML to extract targets, devices, and expected artifacts."""
    resolved = project_path.resolve(strict=False)
    if not resolved.is_file():
        raise FileNotFoundError(f"Keil project file not found: {resolved.as_posix()}")
    if resolved.suffix.lower() not in KEIL_PROJECT_SUFFIXES:
        raise ValueError(f"Unsupported Keil project extension: {resolved.suffix}")

    text = resolved.read_text(encoding="utf-8-sig")
    root = ET.fromstring(text)
    targets: list[dict[str, Any]] = []
    for target_el in root.iter("Target"):
        name_el = target_el.find("TargetName")
        name = (name_el.text or "").strip() if name_el is not None else ""
        if not name:
            continue
        common = target_el.find("TargetOption/TargetCommonOption")
        raw_out_dir = common.findtext("OutputDirectory", default="") if common is not None else ""
        raw_out_name = (common.findtext("OutputName", default="") if common is not None else "").strip()
        device = (common.findtext("Device", default="") if common is not None else "").strip()
        vendor = (common.findtext("Vendor", default="") if common is not None else "").strip()
        cpu = (common.findtext("Cpu", default="") if common is not None else "").strip()
        create_hex = (
            common.findtext("CreateHexFile", default="0").strip() == "1"
            if common is not None
            else False
        )
        uac6_el = target_el.find("uAC6")
        use_ac6 = (uac6_el.text or "").strip() == "1" if uac6_el is not None else False

        out_dir, out_dir_violation = _resolve_xml_rel_dir(resolved.parent, raw_out_dir, workspace=workspace)
        out_name = raw_out_name or resolved.stem
        expected_paths = {
            "axf": out_dir / f"{out_name}.axf",
            "elf": out_dir / f"{out_name}.elf",
            "hex": out_dir / f"{out_name}.hex",
            "bin": out_dir / f"{out_name}.bin",
        }
        artifacts = {
            ext: _describe_artifact(path, workspace, compute_hash=False if out_dir_violation else compute_hash)
            for ext, path in expected_paths.items()
        }
        symbol_info = artifacts["elf"] if artifacts["elf"]["exists"] else artifacts["axf"]
        if artifacts["hex"]["exists"] or create_hex:
            flash_info = artifacts["hex"]
        elif artifacts["bin"]["exists"]:
            flash_info = artifacts["bin"]
        else:
            flash_info = symbol_info

        targets.append(
            {
                "name": name,
                "device": device or None,
                "vendor": vendor or None,
                "architecture": _infer_architecture(cpu, device),
                "compiler": "armclang-ac6" if use_ac6 else "armcc-ac5",
                "createHexFile": create_hex,
                "outputDirectory": _to_workspace_rel(out_dir, workspace) if workspace else out_dir.as_posix(),
                "outputDirectoryAbs": out_dir.as_posix(),
                "outputDirectoryViolation": out_dir_violation,
                "outputName": out_name,
                "userPrograms": _extract_user_programs(target_el),
                "symbolArtifact": symbol_info,
                "flashArtifact": flash_info,
                "artifacts": artifacts,
            }
        )

    return {
        "projectFile": _to_workspace_rel(resolved, workspace) if workspace else resolved.as_posix(),
        "projectFileAbs": resolved.as_posix(),
        "format": resolved.suffix.lower().lstrip("."),
        "targets": targets,
    }


def select_keil_project_and_target(
    workspace: Path,
    project_ref: str | None = None,
    target_ref: str | None = None,
    *,
    project_config_ref: str | None = None,
    compute_hash: bool = True,
) -> dict[str, Any]:
    """Discover Keil projects and targets while strictly enforcing workspace confinement and refusing ambiguity."""
    try:
        ws = canonicalize_windows_path(workspace)
    except ValueError as exc:
        return {"status": "INVALID_WORKSPACE", "workspace": str(workspace), "error": str(exc)}
    if not ws.is_dir():
        return {
            "status": "INVALID_WORKSPACE",
            "workspace": ws.as_posix(),
            "error": f"Workspace directory does not exist: {ws.as_posix()}",
        }

    profiles = detect_target_profiles(ws)
    if profiles and not project_config_ref and not project_ref:
        return {
            "status": "AMBIGUOUS_TARGET_PROFILE",
            "workspace": ws.as_posix(),
            "targetProfiles": [_to_workspace_rel(p, ws) for p in profiles],
            "legacyFallbackDisabled": True,
            "error": (
                f"Found {len(profiles)} target profiles under debug/targets/; pass --project-config explicitly "
                "instead of falling back to debug/project.json"
            ),
        }

    if project_config_ref:
        raw_cfg = Path(project_config_ref).expanduser()
        cfg_cand = raw_cfg if raw_cfg.is_absolute() else (ws / raw_cfg)
        cfg_chk = check_confined_path(cfg_cand, [ws], workspace_root=ws, reject_reparse_in_workspace=True)
        if not cfg_chk["ok"]:
            return {"status": cfg_chk["code"], "workspace": ws.as_posix(), "error": cfg_chk["error"]}
        cfg_path = Path(cfg_chk["canonicalPath"])
        if not cfg_path.is_file():
            return {"status": "MISSING_PROJECT_CONFIG", "workspace": ws.as_posix(), "error": f"Missing config: {cfg_path.as_posix()}"}
        loaded_cfg = load_json_file(cfg_path)
        if not isinstance(loaded_cfg, dict) or not isinstance(loaded_cfg.get("build"), dict):
            return {"status": "PROJECT_CONFIG_MISMATCH", "workspace": ws.as_posix(), "error": "Invalid project config JSON"}
        cfg_build = loaded_cfg["build"]
        project_ref = project_ref or str(cfg_build.get("projectFile") or "").strip() or None
        target_ref = target_ref or str(cfg_build.get("targetName") or "").strip() or None

    scan = discover_keil_projects(ws)
    other_systems = discover_other_build_systems(ws)

    if project_ref:
        raw = Path(project_ref).expanduser()
        cand_in = raw if raw.is_absolute() else (ws / raw)
        chk = check_confined_path(cand_in, [ws], workspace_root=ws, reject_reparse_in_workspace=True)
        if not chk["ok"]:
            return {
                "status": chk["code"],
                "workspace": ws.as_posix(),
                "error": chk["error"],
                "otherBuildSystemsDetected": other_systems,
            }
        cand = Path(chk["canonicalPath"])
        if not cand.is_file():
            return {
                "status": "MISSING_PROJECT",
                "workspace": ws.as_posix(),
                "error": f"Specified Keil project file does not exist: {cand.as_posix()}",
                "otherBuildSystemsDetected": other_systems,
            }
        project_paths = [cand]
    else:
        project_paths = scan["projects"]

    if not project_paths:
        return {
            "status": "NO_PROJECT_FOUND",
            "workspace": ws.as_posix(),
            "error": "No Keil .uvprojx/.uvproj project found in workspace",
            "workspacesFound": [_to_workspace_rel(p, ws) for p in scan["workspaces"]],
            "otherBuildSystemsDetected": other_systems,
        }

    parsed_projects = [
        parse_keil_project(p, ws, compute_hash=compute_hash) for p in project_paths
    ]
    base_payload: dict[str, Any] = {
        "workspace": ws.as_posix(),
        "projects": parsed_projects,
        "workspacesFound": [_to_workspace_rel(p, ws) for p in scan["workspaces"]],
        "otherBuildSystemsDetected": other_systems,
        "targetProfiles": [_to_workspace_rel(p, ws) for p in profiles],
    }

    if len(parsed_projects) > 1:
        return {
            **base_payload,
            "status": "AMBIGUOUS_PROJECT",
            "error": (
                f"Found {len(parsed_projects)} Keil projects; pass --project explicitly "
                "instead of auto-selecting"
            ),
        }

    selected_project = parsed_projects[0]
    targets = selected_project["targets"]
    if not targets:
        return {
            **base_payload,
            "status": "NO_TARGETS",
            "selectedProject": selected_project,
            "error": f"No <TargetName> entries found in {selected_project['projectFile']}",
        }

    if target_ref:
        matches = [t for t in targets if t["name"] == target_ref]
        if not matches:
            return {
                **base_payload,
                "status": "TARGET_NOT_FOUND",
                "selectedProject": selected_project,
                "error": (
                    f"Target {target_ref!r} not found in {selected_project['projectFile']}; "
                    f"available targets: {[t['name'] for t in targets]}"
                ),
            }
        selected_target = matches[0]
    elif len(targets) > 1:
        return {
            **base_payload,
            "status": "AMBIGUOUS_TARGET",
            "selectedProject": selected_project,
            "error": (
                f"Found {len(targets)} targets in {selected_project['projectFile']}; "
                "pass --target explicitly instead of guessing"
            ),
        }
    else:
        selected_target = targets[0]

    if selected_target.get("outputDirectoryViolation"):
        return {
            **base_payload,
            "status": "PATH_OUTSIDE_BOUNDARY",
            "selectedProject": selected_project,
            "selectedTarget": selected_target,
            "error": selected_target["outputDirectoryViolation"],
        }

    return {
        **base_payload,
        "status": "READY",
        "selectedProject": selected_project,
        "selectedTarget": selected_target,
    }


def build_project_draft(workspace: Path, discovery: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Create a reviewable debug/project.json draft without inventing unverified Flash bounds."""
    proj = discovery["selectedProject"]
    tgt = discovery["selectedTarget"]
    proj_id = NON_ALNUM_RE.sub("-", workspace.resolve(strict=False).name or "firmware-app").strip("-")
    device = tgt.get("device") or "YOUR_MCU_DEVICE"
    confirmation_notes = [
        "Confirm target.device matches the J-Link device catalog and physical MCU part number.",
        "Fill flash.allowedRanges and flash.protectedRanges from the linker/scatter file before enabling flash writes.",
        "Confirm flash.owner ('serial-agent-keil' or 'jlink-mcp') and debug.haltSafetyPolicy for this hardware.",
    ]
    draft = {
        "schemaVersion": 2,
        "projectId": proj_id or "firmware-app",
        "target": {
            "device": device,
            "architecture": tgt["architecture"],
            "svdPath": f"docs/svd/{device}.svd",
        },
        "build": {
            "system": "keil",
            "projectFile": proj["projectFile"],
            "targetName": tgt["name"],
            "imageRole": "app",
            "symbolFile": tgt["symbolArtifact"]["path"],
        },
        "flash": {
            "owner": "serial-agent-keil",
            "allowedRanges": [],
            "protectedRanges": [],
            "requireVerify": True,
        },
        "evidence": {
            "channels": ["uart", "rtt", "gdb"],
            "prefer": ["uart", "rtt"],
        },
        "debug": {
            "defaultIntent": "preserve-attach",
            "allowAutoReset": False,
            "haltSafetyPolicy": "confirm-before-halt",
            "exitPolicy": "leave-halted",
            "entrySymbol": "main",
        },
    }
    return draft, confirmation_notes


def write_project_draft(draft: dict[str, Any], output_path: Path, *, workspace: Path | None = None) -> Path:
    """Write draft JSON inside confined workspace only when destination does not already exist."""
    if workspace is not None:
        ws = canonicalize_windows_path(workspace)
        chk = check_confined_path(
            output_path,
            [ws],
            workspace_root=ws,
            reject_reparse_in_workspace=True,
            deny_agent_write=True,
        )
        if not chk["ok"]:
            raise ValueError(f"{chk['code']}: {chk['error']}")
        resolved = Path(chk["canonicalPath"])
    else:
        resolved = canonicalize_windows_path(output_path)
    if resolved.exists():
        raise FileExistsError(f"Refusing to overwrite existing project config: {resolved.as_posix()}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return resolved


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Read-only firmware project discovery and safe debug/project.json draft generator."
    )
    parser.add_argument("--workspace", default=".", help="Target firmware repository root.")
    parser.add_argument(
        "--project",
        help="Explicit Keil project file (.uvprojx/.uvproj) to inspect (NOT a debug/targets/*.json file; use --project-config for target config JSON).",
    )
    parser.add_argument(
        "--project-config",
        help="Explicit target debug config JSON (e.g. debug/targets/<profile>.json) to select.",
    )
    parser.add_argument("--target", help="Explicit Keil Target name.")
    parser.add_argument(
        "--write-draft",
        action="store_true",
        help="Write a reviewable draft file without overwriting an existing config.",
    )
    parser.add_argument(
        "--draft-out",
        help="Draft output path (default: <workspace>/debug/project.json).",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    args = parser.parse_args(argv)

    if args.project and args.project.strip().lower().endswith(".json"):
        err_payload = {
            "status": "INVALID_KEIL_PROJECT_ARG",
            "code": "INVALID_KEIL_PROJECT_ARG",
            "error": (
                f"--project in discover_project.py expects a Keil .uvprojx/.uvproj file, got JSON {args.project!r}; "
                "pass target debug config JSON files via --project-config instead."
            ),
        }
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(err_payload["error"], file=sys.stderr)
        return 2

    workspace = Path(args.workspace).expanduser().resolve(strict=False)
    report = select_keil_project_and_target(
        workspace,
        project_ref=args.project,
        target_ref=args.target,
        project_config_ref=args.project_config,
    )

    if report["status"] == "READY":
        draft, notes = build_project_draft(workspace, report)
        report["projectDraft"] = draft
        report["confirmationRequired"] = notes
        if args.write_draft:
            target_path = (
                Path(args.draft_out).expanduser()
                if args.draft_out
                else workspace / "debug" / "project.json"
            )
            try:
                written = write_project_draft(draft, target_path, workspace=workspace)
                report["draftWritten"] = {"written": True, "path": written.as_posix()}
            except ValueError as exc:
                report["status"] = str(exc).split(":", 1)[0] if ":" in str(exc) else "PATH_OUTSIDE_BOUNDARY"
                report["error"] = str(exc)
                report["draftWritten"] = {"written": False, "path": str(target_path)}
            except FileExistsError as exc:
                report["status"] = "DRAFT_EXISTS"
                report["error"] = str(exc)
                report["draftWritten"] = {
                    "written": False,
                    "path": target_path.resolve(strict=False).as_posix(),
                }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Discovery status: {report['status']} ({report.get('workspace')})")
        if "selectedProject" in report:
            proj = report["selectedProject"]
            print(f"  Project: {proj['projectFile']} (targets={[t['name'] for t in proj['targets']]})")
        if "selectedTarget" in report:
            tgt = report["selectedTarget"]
            print(
                f"  Target: {tgt['name']} | device={tgt['device']} | "
                f"symbol={tgt['symbolArtifact']['path']} (exists={tgt['symbolArtifact']['exists']})"
            )
        if "draftWritten" in report:
            dw = report["draftWritten"]
            print(f"  Draft: written={dw['written']} -> {dw['path']}")
        if "error" in report:
            print(f"  error: {report['error']}", file=sys.stderr)

    return 0 if report["status"] == "READY" else 1


if __name__ == "__main__":
    sys.exit(main())
