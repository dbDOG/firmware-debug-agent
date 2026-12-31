#!/usr/bin/env python3
"""Controlled Keil UV4 command-line build helper without hardware flash/debug side effects."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__" or ".agents" in SCRIPT_DIR.parts:
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_symbols import inspect_elf32, sha256_file  # noqa: E402
from discover_project import select_keil_project_and_target  # noqa: E402
from firmware_debug_paths import (  # noqa: E402
    canonicalize_windows_path,
    check_confined_path,
    configure_utf8_stdio,
    decode_process_output,
    detect_target_profiles,
    discover_station_path,
    get_data_layout,
    is_placeholder_value,
    is_within_root,
    load_json_file,
    path_key,
    resolve_firmware_debug_home,
)

ACTION_FLAGS: dict[str, str] = {
    "build": "-b",
    "rebuild": "-r",
    "clean": "-c",
}

ERRORLEVEL_MAP: dict[int, tuple[str, str]] = {
    0: ("ok", "No errors or warnings"),
    1: ("ok", "Warnings present"),
    2: ("error", "Compilation or link errors"),
    3: ("error", "Fatal error (license/project failure)"),
    11: ("error", "Cannot open project file"),
    12: ("error", "Device database missing"),
    13: ("error", "Write error"),
    15: ("error", "UV4 access error"),
    20: ("unknown", "Unknown UV4 exit code"),
}

SUMMARY_LINE_RE = re.compile(r"(\d+)\s+Error\(s\)\s*,\s*(\d+)\s+Warning\(s\)", re.IGNORECASE)
SIZE_LINE_RE = re.compile(
    r"Program Size:\s+Code=(\d+)\s+RO-data=(\d+)\s+RW-data=(\d+)\s+ZI-data=(\d+)",
    re.IGNORECASE,
)
DIAGNOSTIC_RE = re.compile(
    r"(\berror\b|\bfatal\b|\bwarning\b|\*\*\*\s*error|Error:\s+L\d+|TOOLS\.INI)",
    re.IGNORECASE,
)
ERROR_KEYWORD_RE = re.compile(
    r"(\berror\b|\bfatal\b|\*\*\*\s*error|Error:\s+L\d+|TOOLS\.INI)", re.IGNORECASE
)
NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _hidden_popen_kwargs() -> dict[str, Any]:
    if sys.platform != "win32":
        return {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return {"creationflags": flags, "startupinfo": startup}


def resolve_uv4_executable(
    explicit_uv4: str | None = None,
    station_ref: str | None = None,
    data_home: str | None = None,
    workspace: str | Path | None = None,
) -> tuple[Path | None, str]:
    """Resolve Keil UV4 executable from explicit arg, station config, or PATH."""
    if explicit_uv4 and not is_placeholder_value(explicit_uv4):
        cand = Path(explicit_uv4).expanduser().resolve(strict=False)
        return (cand if cand.is_file() else None), f"explicit:{cand.as_posix()}"

    try:
        station_path, _ = discover_station_path(station_ref, data_home, workspace_dir=workspace)
    except (FileNotFoundError, ValueError):
        station_path = None

    if station_path and station_path.is_file():
        cfg = load_json_file(station_path)
        if isinstance(cfg, dict):
            configured = cfg.get("tools", {}).get("keilPath")
            if configured and not is_placeholder_value(str(configured)):
                cand = Path(str(configured)).expanduser().resolve(strict=False)
                return (cand if cand.is_file() else None), f"station:{cand.as_posix()}"

    for cmd in ("UV4.exe", "UV4"):
        found = shutil.which(cmd)
        if found:
            return Path(found).resolve(strict=False), f"path:{cmd}"

    return None, "not-found"


def decode_keil_log(raw: bytes) -> str:
    """Decode Keil UV4 log bytes supporting UTF-8, UTF-16 BOMs, GBK/CP936, and replacement fallback."""
    return decode_process_output(raw)


def parse_keil_build_log(log_text: str) -> dict[str, Any]:
    """Extract error/warning counts, ROM/RAM footprint, and key diagnostic lines from UV4 log."""
    lines = [line.rstrip() for line in log_text.splitlines()]
    error_count: int | None = None
    warning_count: int | None = None
    for line in lines:
        match = SUMMARY_LINE_RE.search(line)
        if match:
            error_count = int(match.group(1))
            warning_count = int(match.group(2))

    flash_bytes: int | None = None
    ram_bytes: int | None = None
    for line in lines:
        match = SIZE_LINE_RE.search(line)
        if match:
            code, ro, rw, zi = (int(match.group(i)) for i in range(1, 5))
            flash_bytes = code + ro + rw
            ram_bytes = rw + zi

    diagnostics = [line.strip() for line in lines if DIAGNOSTIC_RE.search(line)][:30]
    has_error_kw = any(ERROR_KEYWORD_RE.search(line) for line in lines)
    return {
        "summaryFound": error_count is not None,
        "errorCount": error_count,
        "warningCount": warning_count,
        "flashBytes": flash_bytes,
        "ramBytes": ram_bytes,
        "hasErrorKeyword": has_error_kw,
        "diagnostics": diagnostics,
    }


def _snapshot_artifacts(artifacts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    snap: dict[str, dict[str, Any]] = {}
    for ext, entry in artifacts.items():
        path = Path(entry["absPath"])
        if path.is_file():
            st = path.stat()
            snap[ext] = {
                "exists": True,
                "sizeBytes": st.st_size,
                "mtimeNs": st.st_mtime_ns,
                "sha256": sha256_file(path),
            }
        else:
            snap[ext] = {"exists": False, "sizeBytes": None, "mtimeNs": None, "sha256": None}
    return snap


def _collect_post_build_artifacts(
    target_meta: dict[str, Any], pre_snap: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for ext, entry in target_meta["artifacts"].items():
        path = Path(entry["absPath"])
        pre = pre_snap.get(ext, {})
        exists = path.is_file()
        item: dict[str, Any] = {
            "path": entry["path"],
            "absPath": path.as_posix(),
            "exists": exists,
            "updatedDuringBuild": False,
        }
        if exists:
            st = path.stat()
            digest = sha256_file(path)
            updated = (
                not pre.get("exists")
                or st.st_mtime_ns != pre.get("mtimeNs")
                or digest != pre.get("sha256")
            )
            item.update(
                {
                    "sizeBytes": st.st_size,
                    "mtimeNs": st.st_mtime_ns,
                    "mtimeIso": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                    "sha256": digest,
                    "updatedDuringBuild": updated,
                }
            )
            if ext in ("axf", "elf"):
                item["elf"] = inspect_elf32(path)
        results[ext] = item

    sym = results["elf"] if results["elf"]["exists"] else results["axf"]
    if results["hex"]["exists"] or target_meta.get("createHexFile"):
        flash_art = results["hex"]
    elif results["bin"]["exists"]:
        flash_art = results["bin"]
    else:
        flash_art = sym
    return {"byExtension": results, "symbolArtifact": sym, "flashArtifact": flash_art}


def _resolve_rel_to_workspace(workspace: Path, raw_path: str) -> Path:
    path_obj = Path(raw_path.strip().replace("\\", "/")).expanduser()
    cand = path_obj if path_obj.is_absolute() else (workspace / path_obj)
    return canonicalize_windows_path(cand)


def _read_keil_project_config(
    project_config_path: Path, workspace: Path
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    cfg_chk = check_confined_path(
        project_config_path,
        [workspace],
        workspace_root=workspace,
        reject_reparse_in_workspace=True,
        deny_agent_write=True,
    )
    if not cfg_chk["ok"]:
        return None, {
            "status": cfg_chk["code"],
            "error": cfg_chk["error"],
            "flashPerformed": False,
        }
    resolved_cfg = Path(cfg_chk["canonicalPath"])
    if not resolved_cfg.is_file():
        return None, {
            "status": "PROJECT_CONFIG_MISMATCH",
            "error": f"project config not found: {resolved_cfg.as_posix()}",
            "flashPerformed": False,
        }
    cfg = load_json_file(resolved_cfg)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("build"), dict):
        return None, {
            "status": "PROJECT_CONFIG_MISMATCH",
            "error": "project config must be a JSON object with a 'build' section",
            "flashPerformed": False,
        }
    build = cfg["build"]
    system = str(build.get("system", "")).strip().lower()
    if system != "keil":
        return None, {
            "status": "PROJECT_CONFIG_MISMATCH",
            "error": f"PROJECT_CONFIG_MISMATCH: build.system is {system!r}, expected 'keil'",
            "flashPerformed": False,
        }
    return cfg, None


def _check_config_matches_selection(
    full_cfg: dict[str, Any],
    project_config_path: Path,
    workspace: Path,
    selected_project_abs: Path,
    selected_project_rel: str,
    selected_target: dict[str, Any],
) -> str | None:
    build_cfg = full_cfg.get("build", {})
    target_cfg = full_cfg.get("target", {}) if isinstance(full_cfg.get("target"), dict) else {}
    binding_cfg = full_cfg.get("binding", {}) if isinstance(full_cfg.get("binding"), dict) else {}

    if binding_cfg.get("workspaceRoot") and not is_placeholder_value(str(binding_cfg.get("workspaceRoot"))):
        if path_key(str(binding_cfg["workspaceRoot"])) != path_key(workspace):
            return (
                f"PROJECT_CONFIG_MISMATCH: binding.workspaceRoot={binding_cfg['workspaceRoot']!r} "
                f"!= {workspace.as_posix()!r}"
            )
    if binding_cfg.get("projectConfigPath"):
        if path_key(_resolve_rel_to_workspace(workspace, str(binding_cfg["projectConfigPath"]))) != path_key(
            project_config_path
        ):
            return (
                f"PROJECT_CONFIG_MISMATCH: binding.projectConfigPath={binding_cfg['projectConfigPath']!r} "
                f"!= {project_config_path.as_posix()!r}"
            )

    cfg_proj = str(build_cfg.get("projectFile", "")).strip()
    if cfg_proj and path_key(_resolve_rel_to_workspace(workspace, cfg_proj)) != path_key(selected_project_abs):
        return (
            f"PROJECT_CONFIG_MISMATCH: project.json projectFile={cfg_proj!r} "
            f"!= {selected_project_rel!r}"
        )
    selected_target_name = str(selected_target.get("name") or "")
    cfg_target = str(build_cfg.get("targetName", "")).strip()
    if cfg_target and cfg_target != selected_target_name:
        return (
            f"PROJECT_CONFIG_MISMATCH: project.json targetName={cfg_target!r} "
            f"!= {selected_target_name!r}"
        )
    cfg_dev = str(target_cfg.get("device") or "").strip()
    xml_dev = str(selected_target.get("device") or "").strip()
    if cfg_dev and xml_dev and not is_placeholder_value(cfg_dev) and cfg_dev != xml_dev:
        return f"PROJECT_CONFIG_MISMATCH: project.json target.device={cfg_dev!r} != Keil Device={xml_dev!r}"
    return None


def _terminate_owned_child(proc: subprocess.Popen[bytes]) -> tuple[bool, str]:
    """Terminate only the timed-out UV4 child process tree spawned by this helper."""
    if proc.poll() is not None:
        return True, "already-exited"
    try:
        if sys.platform == "win32":
            tk = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                text=False,
                timeout=3.0,
                check=False,
                **_hidden_popen_kwargs(),
            )
            proc.wait(timeout=2.0)
            still_alive = proc.poll() is None
            if still_alive or tk.returncode != 0:
                detail = decode_process_output(tk.stderr or tk.stdout or b"").strip()
                suffix = f" ({detail})" if detail else ""
                return False, f"taskkill rc={tk.returncode}{suffix}"
            return True, "taskkill-tree"
        proc.terminate()
        proc.wait(timeout=3.0)
        return proc.poll() is not None, "sigterm"
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
            proc.wait(timeout=2.0)
            return proc.poll() is not None, "sigkill"
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"kill-failed:{exc}"


def _default_log_path(
    project_abs: Path, target_name: str, mode: str, explicit_data_home: str | None, workspace: Path | None = None
) -> Path:
    data_home, _ = resolve_firmware_debug_home(explicit_data_home, workspace_dir=workspace)
    layout = get_data_layout(data_home, create=False)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_proj = NON_ALNUM_RE.sub("-", project_abs.stem).strip("-") or "keil"
    safe_tgt = NON_ALNUM_RE.sub("-", target_name).strip("-") or "target"
    return canonicalize_windows_path(layout["logs"] / f"keil-{safe_proj}-{safe_tgt}-{mode}-{stamp}.log")


def run_keil_build(
    *,
    workspace: Path,
    mode: str = "build",
    project_ref: str | None = None,
    target_ref: str | None = None,
    explicit_uv4: str | None = None,
    station_ref: str | None = None,
    explicit_data_home: str | None = None,
    project_config_path: Path | None = None,
    log_file: Path | None = None,
    timeout_sec: float = 300.0,
    clean_first: bool = False,
    kill_on_timeout: bool = True,
    allow_user_programs: bool = False,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Discover project/target, enforce path & user-program gates, and execute or preview Keil UV4 build."""
    if mode not in ACTION_FLAGS:
        return 1, {"status": "ERROR", "error": f"Unsupported mode {mode!r}; flash is forbidden here"}
    if timeout_sec <= 0:
        return 1, {"status": "ERROR", "error": f"timeout must be > 0 seconds, got {timeout_sec!r}"}

    try:
        ws_resolved = canonicalize_windows_path(workspace)
    except ValueError as exc:
        return 1, {"status": "INVALID_WORKSPACE", "error": str(exc), "flashPerformed": False}

    profiles = detect_target_profiles(ws_resolved) if ws_resolved.is_dir() else []
    if profiles and project_config_path is None and not project_ref:
        return 1, {
            "status": "AMBIGUOUS_TARGET_PROFILE",
            "workspace": ws_resolved.as_posix(),
            "targetProfiles": [p.relative_to(ws_resolved).as_posix() for p in profiles],
            "legacyFallbackDisabled": True,
            "flashPerformed": False,
            "error": (
                f"Found {len(profiles)} target profiles under debug/targets/; pass --project-config explicitly "
                "before building"
            ),
        }

    full_cfg: dict[str, Any] | None = None
    build_cfg: dict[str, Any] | None = None
    if project_config_path is not None:
        full_cfg, cfg_err = _read_keil_project_config(project_config_path, ws_resolved)
        if cfg_err is not None:
            return 1, cfg_err
        assert full_cfg is not None
        build_cfg = full_cfg["build"]
        cfg_proj = str(build_cfg.get("projectFile", "")).strip() or None
        cfg_tgt = str(build_cfg.get("targetName", "")).strip() or None
        try:
            if project_ref and cfg_proj and path_key(_resolve_rel_to_workspace(ws_resolved, project_ref)) != path_key(
                _resolve_rel_to_workspace(ws_resolved, cfg_proj)
            ):
                return 1, {
                    "status": "PROJECT_CONFIG_MISMATCH",
                    "error": f"PROJECT_CONFIG_MISMATCH: project.json projectFile={cfg_proj!r} != {project_ref!r}",
                    "flashPerformed": False,
                }
        except ValueError as exc:
            return 1, {"status": "INVALID_PATH", "error": str(exc), "flashPerformed": False}
        if target_ref and cfg_tgt and target_ref != cfg_tgt:
            return 1, {
                "status": "PROJECT_CONFIG_MISMATCH",
                "error": f"PROJECT_CONFIG_MISMATCH: project.json targetName={cfg_tgt!r} != {target_ref!r}",
                "flashPerformed": False,
            }
        project_ref = project_ref or cfg_proj
        target_ref = target_ref or cfg_tgt

    discovery = select_keil_project_and_target(
        ws_resolved, project_ref=project_ref, target_ref=target_ref, compute_hash=False
    )
    if discovery["status"] != "READY":
        return 1, {
            "status": discovery["status"],
            "workspace": ws_resolved.as_posix(),
            "error": discovery.get("error"),
            "projects": discovery.get("projects"),
            "flashPerformed": False,
        }

    sel_proj = discovery["selectedProject"]
    sel_tgt = discovery["selectedTarget"]
    project_abs = Path(sel_proj["projectFileAbs"])

    if full_cfg is not None and project_config_path is not None:
        mismatch = _check_config_matches_selection(
            full_cfg,
            canonicalize_windows_path(project_config_path),
            ws_resolved,
            project_abs,
            sel_proj["projectFile"],
            sel_tgt,
        )
        if mismatch:
            return 1, {
                "status": "PROJECT_CONFIG_MISMATCH",
                "projectFile": sel_proj["projectFile"],
                "targetName": sel_tgt["name"],
                "error": mismatch,
                "flashPerformed": False,
            }

    user_progs = sel_tgt.get("userPrograms") or {}
    if user_progs.get("hasEnabledUserPrograms") and not allow_user_programs:
        return 1, {
            "status": "KEIL_USER_PROG_BLOCKED",
            "workspace": ws_resolved.as_posix(),
            "projectFile": sel_proj["projectFile"],
            "targetName": sel_tgt["name"],
            "enabledUserPrograms": user_progs.get("enabledEntries", []),
            "flashPerformed": False,
            "hardwareTouched": False,
            "error": (
                "Keil project enables BeforeCompile/BeforeMake/AfterMake user program commands; "
                "blocked by default for workspace safety (pass --allow-user-prog only after manual script audit, "
                "noting user programs still run with full OS user privileges)"
            ),
        }

    data_home, _ = resolve_firmware_debug_home(explicit_data_home, workspace_dir=ws_resolved)
    logs_root = canonicalize_windows_path(get_data_layout(data_home, create=False)["logs"])
    resolved_log = (
        log_file.expanduser()
        if log_file is not None
        else _default_log_path(project_abs, sel_tgt["name"], mode, explicit_data_home, workspace=ws_resolved)
    )
    log_chk = check_confined_path(
        resolved_log,
        [ws_resolved, logs_root],
        reject_reparse_in_workspace=False,
        deny_agent_write=True,
    )
    if not log_chk["ok"]:
        return 1, {
            "status": log_chk["code"],
            "workspace": ws_resolved.as_posix(),
            "logFile": str(resolved_log),
            "flashPerformed": False,
            "error": f"Log file rejected by boundary guard: {log_chk['error']}",
        }
    if is_within_root(resolved_log, ws_resolved):
        ws_log_chk = check_confined_path(
            resolved_log, [ws_resolved], workspace_root=ws_resolved, reject_reparse_in_workspace=True, deny_agent_write=True
        )
        if not ws_log_chk["ok"]:
            return 1, {"status": ws_log_chk["code"], "error": ws_log_chk["error"], "flashPerformed": False}
    resolved_log = Path(log_chk["canonicalPath"])

    uv4_path, uv4_source = resolve_uv4_executable(
        explicit_uv4, station_ref, explicit_data_home, workspace=ws_resolved
    )

    flag = "-cr" if (mode == "rebuild" and clean_first) else ACTION_FLAGS[mode]
    uv4_token = str(uv4_path) if uv4_path is not None else "UV4.exe"
    cmd = [uv4_token, flag, str(project_abs), "-j0", "-o", str(resolved_log), "-t", sel_tgt["name"]]

    base_report: dict[str, Any] = {
        "mode": mode,
        "workspace": discovery["workspace"],
        "projectFile": sel_proj["projectFile"],
        "projectFileAbs": sel_proj["projectFileAbs"],
        "targetName": sel_tgt["name"],
        "device": sel_tgt.get("device"),
        "compiler": sel_tgt.get("compiler"),
        "uv4": {"executable": uv4_path.as_posix() if uv4_path else None, "source": uv4_source},
        "logFile": resolved_log.as_posix(),
        "command": cmd,
        "timeoutSeconds": timeout_sec,
        "executed": False,
        "flashPerformed": False,
        "hardwareTouched": False,
        "userPrograms": user_progs,
        "userProgramExternalResourceRisk": bool(
            allow_user_programs and user_progs.get("hasEnabledUserPrograms")
        ),
    }

    if dry_run:
        if uv4_path is None:
            return 2, {
                **base_report,
                "status": "MISSING_UV4",
                "error": "Keil UV4 executable is missing; configure --uv4, station tools.keilPath, or PATH",
            }
        return 0, {
            **base_report,
            "status": "DRY_RUN",
            "expectedOutputs": {
                "symbolFile": sel_tgt["symbolArtifact"]["path"],
                "flashArtifact": sel_tgt["flashArtifact"]["path"],
            },
        }

    if uv4_path is None:
        return 2, {
            **base_report,
            "status": "MISSING_UV4",
            "error": "Keil UV4 executable not found; refusing to guess system paths",
        }

    resolved_log.parent.mkdir(parents=True, exist_ok=True)
    pre_snap = _snapshot_artifacts(sel_tgt["artifacts"])
    started_monotonic = time.monotonic()

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(project_abs.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_hidden_popen_kwargs(),
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740:
            return 2, {
                **base_report,
                "status": "UV4_ELEVATION_REQUIRED",
                "elevationRequired": True,
                "winerror": 740,
                "error": (
                    "Failed to start UV4: Windows elevation is required (WinError 740, e.g. RUNASADMIN). "
                    "Do NOT alter Windows registry compatibility flags; invoke from an elevated environment "
                    "when allowed or verify artifacts separately."
                ),
            }
        return 2, {**base_report, "status": "MISSING_UV4", "error": f"Failed to start UV4: {exc}"}

    try:
        stdout_b, stderr_b = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        observed_alive = proc.poll() is None
        if observed_alive and kill_on_timeout:
            terminated, term_detail = _terminate_owned_child(proc)
        else:
            terminated, term_detail = (not observed_alive), ("not-killed-by-policy" if observed_alive else "exited")
        still_running = proc.poll() is None
        all_stopped = (not still_running) and terminated
        partial_parsed = (
            parse_keil_build_log(decode_keil_log(resolved_log.read_bytes()))
            if resolved_log.is_file()
            else None
        )
        return 3, {
            **base_report,
            "executed": True,
            "status": "UNKNOWN",
            "buildOutcome": "unknown",
            "elapsedSeconds": round(time.monotonic() - started_monotonic, 3),
            "childPid": proc.pid,
            "processObservedAliveAtTimeout": observed_alive,
            "terminatedOnTimeout": terminated,
            "terminationDetail": term_detail,
            "processStillRunning": still_running,
            "allBuildActivityConfirmedStopped": all_stopped,
            "log": partial_parsed,
            "forbiddenNextActions": ["blind-retry", "switch-build-backend", "flash"],
            "error": (
                f"UV4 timed out after {timeout_sec}s; build state is UNKNOWN — "
                "do NOT blindly rebuild or switch build backend"
            ),
        }

    elapsed = round(time.monotonic() - started_monotonic, 3)
    exit_cat, exit_desc = ERRORLEVEL_MAP.get(proc.returncode, ("error", f"UV4 exit code {proc.returncode}"))
    stdout_text = decode_keil_log(stdout_b or b"")
    stderr_text = decode_keil_log(stderr_b or b"")
    log_exists = resolved_log.is_file()
    log_text = decode_keil_log(resolved_log.read_bytes()) if log_exists else ""
    parsed_log = parse_keil_build_log(log_text) if log_exists else {
        "summaryFound": False,
        "errorCount": None,
        "warningCount": None,
        "flashBytes": None,
        "ramBytes": None,
        "hasErrorKeyword": False,
        "diagnostics": [],
    }
    post_artifacts = _collect_post_build_artifacts(sel_tgt, pre_snap)

    report: dict[str, Any] = {
        **base_report,
        "executed": True,
        "elapsedSeconds": elapsed,
        "exitCode": proc.returncode,
        "exitCategory": exit_cat,
        "exitDescription": exit_desc,
        "logExists": log_exists,
        "log": parsed_log,
        "stdoutTail": stdout_text.strip()[-500:] if stdout_text.strip() else "",
        "stderrTail": stderr_text.strip()[-500:] if stderr_text.strip() else "",
        "artifacts": post_artifacts,
    }

    log_has_errors = (
        (parsed_log["errorCount"] is not None and parsed_log["errorCount"] > 0)
        or (parsed_log["errorCount"] is None and parsed_log["hasErrorKeyword"])
    )
    if exit_cat == "error" or log_has_errors:
        report["status"] = "BUILD_FAILED"
        report["buildOutcome"] = "failed"
        report["error"] = (
            parsed_log["diagnostics"][0]
            if parsed_log["diagnostics"]
            else f"Keil build failed ({exit_desc}, exit={proc.returncode})"
        )
        return 1, report

    if proc.returncode == 20 or (not log_exists) or (
        mode in ("build", "rebuild") and not parsed_log["summaryFound"]
    ):
        report["status"] = "UNKNOWN"
        report["buildOutcome"] = "unknown"
        report["forbiddenNextActions"] = ["blind-retry", "switch-build-backend", "flash"]
        report["error"] = (
            "UV4 exited without a verifiable build summary log or returned exit code 20; "
            "build outcome is UNKNOWN"
        )
        return 3, report

    if mode == "clean":
        report["status"] = "CLEANED"
        report["buildOutcome"] = "cleaned"
        return 0, report

    sym = post_artifacts["symbolArtifact"]
    flash_art = post_artifacts["flashArtifact"]
    if not sym["exists"] and not flash_art["exists"]:
        report["status"] = "ARTIFACT_MISSING"
        report["buildOutcome"] = "failed"
        report["error"] = (
            f"UV4 exited {proc.returncode} with no logged errors, but expected build artifacts "
            f"({sym['path']}) are missing on disk"
        )
        return 1, report

    any_updated = any(
        entry.get("updatedDuringBuild") for entry in post_artifacts["byExtension"].values()
    )
    if mode == "rebuild" and not any_updated:
        report["status"] = "STALE_ARTIFACT"
        report["buildOutcome"] = "failed"
        report["error"] = "Rebuild exited cleanly, yet existing output artifacts were not updated"
        return 1, report

    sym_updated = bool(sym.get("updatedDuringBuild", False))
    flash_updated = bool(flash_art.get("updatedDuringBuild", False))
    same_artifact = Path(sym["absPath"]) == Path(flash_art["absPath"])
    same_build_verified = sym_updated if same_artifact else (sym_updated and flash_updated)

    report["status"] = "OK"
    report["buildOutcome"] = "succeeded"
    report["incrementalUpToDate"] = mode == "build" and not any_updated
    report["provenance"] = {
        "buildEngine": "local-uv4-cli",
        "projectFile": sel_proj["projectFile"],
        "targetName": sel_tgt["name"],
        "symbolFile": sym["path"] if sym["exists"] else None,
        "symbolSha256": sym.get("sha256"),
        "symbolUpdated": sym_updated,
        "hasDwarfSections": (sym.get("elf") or {}).get("hasDwarfSections"),
        "flashArtifact": flash_art["path"] if flash_art["exists"] else None,
        "flashArtifactSha256": flash_art.get("sha256"),
        "flashArtifactUpdated": flash_updated,
        "sameBuildVerified": same_build_verified,
        "flashPerformed": False,
    }
    return 0, report


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Build/rebuild/clean Keil projects explicitly with log, SHA256, and UNKNOWN tracking (no flashing)."
    )
    parser.add_argument("--workspace", default=".", help="Target firmware repository root.")
    parser.add_argument(
        "--project",
        help="Explicit Keil project file (.uvprojx/.uvproj) to build (NOT a debug/targets/*.json file; use --project-config for target config JSON).",
    )
    parser.add_argument("--target", help="Explicit Keil Target name.")
    parser.add_argument(
        "--mode",
        choices=("build", "rebuild", "clean"),
        default="build",
        help="Keil operation mode (flash is intentionally unsupported).",
    )
    parser.add_argument("--clean-first", action="store_true", help="Use UV4 -cr when --mode rebuild.")
    parser.add_argument("--uv4", help="Explicit UV4.exe path.")
    parser.add_argument("--station", help="Station JSON or stationId under FIRMWARE_DEBUG_HOME.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument(
        "--project-config",
        help="Optional debug/project.json path to verify build.system and build.targetName match.",
    )
    parser.add_argument("--log-file", help="Explicit Keil build log path.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Build timeout in seconds (default: 300).",
    )
    parser.add_argument(
        "--kill-on-timeout",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Attempt to terminate owned UV4 child tree on timeout (use --no-kill-on-timeout to keep observing running build).",
    )
    parser.add_argument(
        "--allow-user-prog",
        action="store_true",
        help="Explicitly allow Keil BeforeCompile/BeforeMake/AfterMake user programs after manual audit.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print resolved command without invoking UV4.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    args = parser.parse_args(argv)

    if args.project and args.project.strip().lower().endswith(".json"):
        err_payload = {
            "status": "INVALID_KEIL_PROJECT_ARG",
            "code": "INVALID_KEIL_PROJECT_ARG",
            "error": (
                f"--project in keil_build.py expects a Keil .uvprojx/.uvproj file, got JSON {args.project!r}; "
                "pass target debug config JSON files via --project-config instead."
            ),
        }
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(err_payload["error"], file=sys.stderr)
        return 2

    code, report = run_keil_build(
        workspace=Path(args.workspace).expanduser(),
        mode=args.mode,
        project_ref=args.project,
        target_ref=args.target,
        explicit_uv4=args.uv4,
        station_ref=args.station,
        explicit_data_home=args.data_home,
        project_config_path=Path(args.project_config).expanduser() if args.project_config else None,
        log_file=Path(args.log_file).expanduser() if args.log_file else None,
        timeout_sec=args.timeout,
        clean_first=args.clean_first,
        kill_on_timeout=args.kill_on_timeout,
        allow_user_programs=args.allow_user_prog,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Keil {args.mode} status: {report['status']}")
        if "projectFile" in report:
            print(f"  Project: {report['projectFile']} | Target: {report.get('targetName')}")
        if "command" in report:
            print(f"  Command: {' '.join(report['command'])}")
        if report.get("provenance"):
            prov = report["provenance"]
            print(f"  Symbol: {prov['symbolFile']} (sha256={prov['symbolSha256']})")
            print(f"  Flash artifact: {prov['flashArtifact']} (sha256={prov['flashArtifactSha256']})")
        if report.get("error"):
            print(f"  error: {report['error']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
