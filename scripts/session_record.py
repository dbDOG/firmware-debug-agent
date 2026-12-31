#!/usr/bin/env python3
"""Cross-process locked, atomic session evidence tracker and pre-flash safety gate."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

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
    get_data_layout,
    infer_project_workspace_root,
    infer_workspace_dir,
    is_placeholder_value,
    load_json_file,
    path_key,
    resolve_firmware_debug_home,
    resolve_project_config_arg,
    resolve_session_path,
    validate_safe_identifier,
)
from validate_configs import VALID_EXIT_POLICIES, VALID_INTENTS, validate_session_record  # noqa: E402

VALID_OUTCOMES = frozenset({"SUCCESS", "FAILED", "UNKNOWN", "BLOCKED", "IN_PROGRESS", "INITIALIZED"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_session_id(project_id: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    clean = "".join(c if c.isalnum() or c in "-_" else "-" for c in project_id).strip("-") or "fw"
    return f"{stamp}-{clean}-{secrets.token_hex(3)}"


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


@contextmanager
def _session_file_lock(session_path: Path, timeout_sec: float = 10.0) -> Iterator[None]:
    """Acquire an OS-level cross-process exclusive lock alongside session_path."""
    session_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = session_path.with_suffix(session_path.suffix + ".lock")
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_sec
            locked = False
            while True:
                try:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for session lock: {lock_path.as_posix()}")
                    time.sleep(0.015)
            try:
                yield
            finally:
                if locked:
                    try:
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically via same-directory temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(10):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                time.sleep(0.025)
    finally:
        tmp_path.unlink(missing_ok=True)


def _safe_resolve_session(
    session_ref: str,
    explicit_data_home: str | None,
    workspace_dir: Path | None = None,
) -> tuple[Path | None, dict[str, Any] | None]:
    try:
        path, _ = resolve_session_path(session_ref, explicit_data_home, workspace_dir=workspace_dir)
        return path, None
    except ValueError as exc:
        code = str(exc).split(":", 1)[0] if ":" in str(exc) else "PATH_TRAVERSAL_REJECTED"
        return None, {"status": "BLOCKED", "code": code, "error": str(exc)}


def _resolve_workspace_artifact(workspace: Path | None, raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    cleaned = str(raw_path).strip().replace("\\", "/")
    p = Path(cleaned).expanduser()
    try:
        if workspace is None:
            return canonicalize_windows_path(p)
        ws = canonicalize_windows_path(workspace)
        cand = p if p.is_absolute() else (ws / p)
        chk = check_confined_path(cand, [ws], workspace_root=ws, reject_reparse_in_workspace=True)
        return Path(chk["canonicalPath"]) if chk["ok"] else None
    except ValueError:
        return None


def _verify_session_target_binding(
    record: dict[str, Any],
    *,
    workspace: Path | None = None,
    project_config_path: Path | None = None,
    project_file: str | None = None,
    target_name: str | None = None,
    device: str | None = None,
    hardware_revision: str | None = None,
) -> list[str]:
    reasons: list[str] = []
    binding = record.get("targetBinding") if isinstance(record.get("targetBinding"), dict) else {}
    rec_ws = binding.get("workspaceRoot") or record.get("workspace")
    rec_cfg = binding.get("projectConfigPath") or record.get("projectConfigPath")

    if workspace is not None and rec_ws:
        try:
            if path_key(workspace) != path_key(rec_ws):
                reasons.append(f"Workspace mismatch: session bound to {rec_ws!r}, got {workspace.as_posix()!r}")
        except ValueError as exc:
            reasons.append(str(exc))

    if project_config_path is not None:
        if not rec_cfg:
            reasons.append("Session was created without projectConfigPath binding; refusing cross-profile reuse")
        else:
            try:
                if path_key(project_config_path) != path_key(rec_cfg):
                    reasons.append(
                        f"Project profile mismatch: session bound to {rec_cfg!r}, got {project_config_path.as_posix()!r}"
                    )
            except ValueError as exc:
                reasons.append(str(exc))

    if rec_cfg and binding.get("projectConfigSha256"):
        cfg_p = Path(rec_cfg)
        if not cfg_p.is_file():
            reasons.append(f"Bound project profile missing on disk: {rec_cfg}")
        elif sha256_file(cfg_p) != binding["projectConfigSha256"]:
            reasons.append("Bound project profile modified since session creation (PROJECT_CONFIG_DRIFT)")

    exp_proj_file = binding.get("keilProjectFile") or (record.get("build") or {}).get("projectFile")
    if project_file and exp_proj_file:
        if str(project_file).replace("\\", "/") != str(exp_proj_file).replace("\\", "/"):
            reasons.append(f"Keil projectFile mismatch: session={exp_proj_file!r}, got={project_file!r}")

    exp_tgt = binding.get("targetName") or (record.get("build") or {}).get("targetName")
    if target_name and exp_tgt and target_name != exp_tgt:
        reasons.append(f"TargetName mismatch: session={exp_tgt!r}, got={target_name!r}")

    exp_dev = binding.get("device") or (record.get("boardBinding") or {}).get("device")
    if device and exp_dev and device != exp_dev:
        reasons.append(f"Device mismatch: session={exp_dev!r}, got={device!r}")

    exp_hw = binding.get("hardwareRevision")
    if hardware_revision and exp_hw and hardware_revision != exp_hw:
        reasons.append(f"hardwareRevision mismatch: session={exp_hw!r}, got={hardware_revision!r}")

    return reasons


def _append_history(session: dict[str, Any], event_type: str, outcome: str, details: dict[str, Any]) -> None:
    history = session.setdefault("history", [])
    if isinstance(history, list):
        history.append(
            {
                "timestamp": _now_iso(),
                "event": event_type,
                "outcome": outcome,
                **details,
            }
        )


def _detect_unrecovered_state(session: dict[str, Any]) -> list[str]:
    """Identify UNKNOWN lock, crashed/incomplete pending operations, or live timed-out processes."""
    reasons: list[str] = []
    ops = session.get("operations", {})
    pending = ops.get("pendingOperation")
    if isinstance(pending, dict):
        reasons.append(
            f"Incomplete interrupted operation pending recovery: {pending.get('opType')} "
            f"(startedAt={pending.get('startedAt')}, opId={pending.get('opId')})"
        )
    if ops.get("unknownLock"):
        reasons.append(f"Session has active UNKNOWN lock: {ops.get('unknownReason') or ops.get('status')}")
    if str(ops.get("status", "")).upper() in ("UNKNOWN", "IN_PROGRESS"):
        msg = f"operations.status is {ops.get('status')!r}"
        if not reasons:
            reasons.append(msg)
    for pid_key in ("activeChildPid",):
        pid_val = pending.get("pid") if isinstance(pending, dict) else None
        if isinstance(pid_val, int) and pid_val > 0 and _is_pid_running(pid_val):
            reasons.append(f"Recorded child PID {pid_val} is still running")
    if isinstance(ops.get("buildProcessMayStillBeRunning"), bool) and ops["buildProcessMayStillBeRunning"]:
        reasons.append("Build child process was not confirmed stopped after timeout")
    return reasons


def create_session(
    *,
    project_config_path: Path | None = None,
    station_id: str = "unknown-station",
    session_id: str | None = None,
    gdb_intent: str = "preserve-attach",
    flash_owner: str | None = None,
    explicit_data_home: str | None = None,
    workspace: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Create a new locked session evidence file under FIRMWARE_DEBUG_HOME/sessions with strong target binding."""
    if gdb_intent not in VALID_INTENTS:
        return 1, {"status": "BLOCKED", "error": f"Invalid gdb_intent {gdb_intent!r}"}

    if session_id is not None:
        try:
            validate_safe_identifier(session_id, label="sessionId")
        except ValueError as exc:
            code = str(exc).split(":", 1)[0] if ":" in str(exc) else "PATH_TRAVERSAL_REJECTED"
            return 1, {"status": "BLOCKED", "code": code, "error": str(exc)}

    data_home, _ = resolve_firmware_debug_home(explicit_data_home, workspace_dir=workspace)
    get_data_layout(data_home, create=True)

    ws_canon: Path | None = None
    if workspace is not None:
        try:
            ws_canon = canonicalize_windows_path(workspace)
        except ValueError as exc:
            return 1, {"status": "BLOCKED", "error": str(exc)}
        profiles = detect_target_profiles(ws_canon)
        if profiles and project_config_path is None:
            return 1, {
                "status": "BLOCKED",
                "code": "AMBIGUOUS_TARGET_PROFILE",
                "targetProfiles": [p.relative_to(ws_canon).as_posix() for p in profiles],
                "error": "Multiple target profiles exist under debug/targets/; pass --project explicitly",
            }

    proj_cfg: dict[str, Any] = {}
    project_id = "unconfigured-project"
    target_name = None
    symbol_file = None
    probe_provider = "jlink"
    device = None
    hardware_revision = None
    image_role = None
    default_flash_allowed: bool | None = None
    cfg_canon: Path | None = None
    cfg_sha256: str | None = None

    if project_config_path is not None:
        try:
            cfg_canon = canonicalize_windows_path(project_config_path)
        except ValueError as exc:
            return 1, {"status": "BLOCKED", "error": str(exc)}
        if not cfg_canon.is_file():
            return 1, {"status": "BLOCKED", "error": f"project config not found: {cfg_canon.as_posix()}"}
        loaded = load_json_file(cfg_canon)
        if not isinstance(loaded, dict):
            return 1, {"status": "BLOCKED", "error": "project.json must be a JSON object"}
        proj_cfg = loaded
        if ws_canon is None:
            ws_canon = infer_project_workspace_root(cfg_canon, proj_cfg, None)
        cfg_chk = check_confined_path(
            project_config_path,
            [ws_canon],
            workspace_root=ws_canon,
            reject_reparse_in_workspace=True,
            deny_agent_write=True,
        )
        if not cfg_chk["ok"]:
            return 1, {"status": "BLOCKED", "code": cfg_chk["code"], "error": cfg_chk["error"]}
        binding_sec = proj_cfg.get("binding") if isinstance(proj_cfg.get("binding"), dict) else {}
        if binding_sec.get("workspaceRoot") and path_key(str(binding_sec["workspaceRoot"])) != path_key(ws_canon):
            return 1, {
                "status": "BLOCKED",
                "code": "WORKSPACE_BINDING_MISMATCH",
                "error": f"Config bound to {binding_sec['workspaceRoot']!r}, got {ws_canon.as_posix()!r}",
            }
        cfg_sha256 = sha256_file(cfg_canon)
        project_id = str(proj_cfg.get("projectId") or project_id)
        build_sec = proj_cfg.get("build") if isinstance(proj_cfg.get("build"), dict) else {}
        target_name = build_sec.get("targetName")
        symbol_file = build_sec.get("symbolFile")
        image_role = build_sec.get("imageRole")
        target_sec = proj_cfg.get("target") if isinstance(proj_cfg.get("target"), dict) else {}
        device = target_sec.get("device")
        hardware_revision = target_sec.get("hardwareRevision") or binding_sec.get("hardwareRevision")
        flash_sec = proj_cfg.get("flash") if isinstance(proj_cfg.get("flash"), dict) else {}
        default_flash_allowed = flash_sec.get("defaultFlashAllowed")
        if flash_owner is None:
            flash_owner = flash_sec.get("owner")

    sid = session_id or _new_session_id(project_id)
    session_path, err = _safe_resolve_session(
        sid, explicit_data_home, workspace_dir=ws_canon or infer_workspace_dir(workspace, project_config_path)
    )
    if err is not None:
        return 1, err
    assert session_path is not None

    with _session_file_lock(session_path):
        if session_path.exists():
            return 1, {
                "status": "BLOCKED",
                "sessionId": sid,
                "sessionPath": session_path.as_posix(),
                "error": f"Session already exists: {session_path.as_posix()}",
            }
        record: dict[str, Any] = {
            "schemaVersion": 2,
            "sessionId": sid,
            "projectId": project_id,
            "stationId": station_id,
            "dataHome": data_home.as_posix(),
            "workspace": ws_canon.as_posix() if ws_canon else None,
            "projectConfigPath": cfg_canon.as_posix() if cfg_canon else None,
            "targetBinding": {
                "workspaceRoot": ws_canon.as_posix() if ws_canon else None,
                "projectConfigPath": cfg_canon.as_posix() if cfg_canon else None,
                "projectConfigSha256": cfg_sha256,
                "keilProjectFile": (proj_cfg.get("build") or {}).get("projectFile")
                if isinstance(proj_cfg, dict)
                else None,
                "targetName": target_name,
                "device": device,
                "hardwareRevision": hardware_revision,
                "imageRole": image_role,
                "defaultFlashAllowed": default_flash_allowed,
            },
            "stage": "INIT",
            "createdAt": _now_iso(),
            "updatedAt": _now_iso(),
            "boardBinding": {
                "device": device,
                "probe": {"provider": probe_provider, "serialNumber": None, "identityMethod": "unverified"},
                "uartIdentity": {"port": None, "verified": False},
                "confirmedForWrite": False,
            },
            "build": {
                "buildEngine": None,
                "buildOutcome": "INITIALIZED",
                "projectFile": (proj_cfg.get("build") or {}).get("projectFile") if isinstance(proj_cfg, dict) else None,
                "targetName": target_name,
                "symbolFile": symbol_file,
                "symbolSha256": None,
                "flashArtifact": None,
                "flashArtifactSha256": None,
                "sameBuildVerified": False,
                "buildPid": None,
            },
            "flashImageCheck": None,
            "operations": {
                "flashOwner": flash_owner,
                "flashVerification": "not-performed",
                "gdbIntent": gdb_intent,
                "probeOwner": "none",
                "gdbConnected": False,
                "breakpointsCreated": [],
                "status": "INITIALIZED",
                "unknownLock": False,
                "unknownReason": None,
                "buildProcessMayStillBeRunning": False,
                "pendingOperation": None,
            },
            "final": {
                "closed": False,
                "mcuState": "unknown",
                "exitPolicyApplied": None,
                "probeReleased": False,
                "breakpointsCleared": False,
                "regression": "not-run",
            },
            "history": [],
        }
        _append_history(record, "session-created", "INITIALIZED", {"stationId": station_id})
        validation = validate_session_record(record)
        if validation["errors"]:
            return 1, {"status": "BLOCKED", "error": f"Internal schema error: {validation['errors']}"}
        _atomic_write_json(session_path, record)

    return 0, {"status": "SUCCESS", "sessionPath": session_path.as_posix(), "session": record}


def show_session(session_ref: str, explicit_data_home: str | None = None) -> tuple[int, dict[str, Any]]:
    """Inspect a session and automatically report recovery warnings for crashed/UNKNOWN states."""
    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "sessionPath": session_path.as_posix(), "error": "Session not found"}
    with _session_file_lock(session_path):
        record = load_json_file(session_path)
    if not isinstance(record, dict):
        return 1, {"status": "CORRUPT_SESSION", "sessionPath": session_path.as_posix(), "error": "Invalid JSON"}

    unrecovered = _detect_unrecovered_state(record)
    status = "UNKNOWN" if unrecovered else "SUCCESS"
    return (3 if unrecovered else 0), {
        "status": status,
        "sessionPath": session_path.as_posix(),
        "recoveryRequired": bool(unrecovered),
        "unrecoveredReasons": unrecovered,
        "session": record,
    }


def record_build_result(
    session_ref: str,
    build_payload: dict[str, Any],
    *,
    workspace: Path | None = None,
    project_config_path: Path | None = None,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Ingest keil_build.py output (or normalized build dict) with target-binding, SHA256 & UNKNOWN tracking."""
    session_path, err = _safe_resolve_session(
        session_ref, explicit_data_home, workspace_dir=infer_workspace_dir(workspace, project_config_path)
    )
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        unrecovered = _detect_unrecovered_state(record)
        if unrecovered:
            return 3, {
                "status": "BLOCKED",
                "error": f"Session is locked and requires recovery before new build: {unrecovered}",
                "session": record,
            }

        prov_check = build_payload.get("provenance") if isinstance(build_payload.get("provenance"), dict) else {}
        bind_reasons = _verify_session_target_binding(
            record,
            workspace=workspace,
            project_config_path=project_config_path,
            project_file=prov_check.get("projectFile") or build_payload.get("projectFile"),
            target_name=prov_check.get("targetName") or build_payload.get("targetName"),
            device=build_payload.get("device"),
        )
        if bind_reasons:
            return 1, {
                "status": "BLOCKED",
                "code": "TARGET_BINDING_MISMATCH",
                "error": "; ".join(bind_reasons),
                "reasons": bind_reasons,
            }

        raw_status = str(build_payload.get("status", "")).upper()
        ws = workspace or (Path(record["workspace"]) if record.get("workspace") else None)

        if raw_status == "UNKNOWN" or str(build_payload.get("buildOutcome", "")).lower() == "unknown":
            still_running = bool(build_payload.get("processStillRunning"))
            all_stopped = build_payload.get("allBuildActivityConfirmedStopped")
            may_run = still_running or (all_stopped is False)
            reason = str(build_payload.get("error") or "Build entered UNKNOWN outcome (timeout or missing log)")
            record["build"]["buildOutcome"] = "unknown"
            record["build"]["sameBuildVerified"] = False
            record["operations"]["status"] = "UNKNOWN"
            record["operations"]["unknownLock"] = True
            record["operations"]["unknownReason"] = reason
            record["operations"]["buildProcessMayStillBeRunning"] = may_run
            record["operations"]["pendingOperation"] = {
                "opType": "build",
                "opId": f"build-{_now_iso()}",
                "startedAt": _now_iso(),
                "pid": build_payload.get("childPid"),
                "reason": reason,
            }
            record["updatedAt"] = _now_iso()
            _append_history(
                record,
                "record-build",
                "UNKNOWN",
                {"buildProcessMayStillBeRunning": may_run, "childPid": build_payload.get("childPid")},
            )
            _atomic_write_json(session_path, record)
            return 3, {"status": "UNKNOWN", "sessionPath": session_path.as_posix(), "session": record}

        if raw_status in ("BUILD_FAILED", "ARTIFACT_MISSING", "STALE_ARTIFACT", "FAILED", "ERROR"):
            record["build"]["buildOutcome"] = "FAILED"
            record["build"]["sameBuildVerified"] = False
            record["operations"]["status"] = "FAILED"
            record["updatedAt"] = _now_iso()
            _append_history(record, "record-build", "FAILED", {"reason": build_payload.get("error")})
            _atomic_write_json(session_path, record)
            return 1, {"status": "FAILED", "sessionPath": session_path.as_posix(), "session": record}

        if raw_status != "OK":
            return 1, {
                "status": "BLOCKED",
                "error": f"Unsupported or non-executable build status {raw_status!r} for provenance recording",
            }

        prov = build_payload.get("provenance")
        if not isinstance(prov, dict):
            return 1, {"status": "BLOCKED", "error": "Build output missing 'provenance' block"}

        expected_target = record["build"].get("targetName")
        got_target = prov.get("targetName") or build_payload.get("targetName")
        if expected_target and got_target and expected_target != got_target:
            return 1, {
                "status": "BLOCKED",
                "error": f"Target mismatch: session expects {expected_target!r}, build produced {got_target!r}",
            }

        sym_rel = prov.get("symbolFile")
        sym_sha = prov.get("symbolSha256")
        flash_rel = prov.get("flashArtifact")
        flash_sha = prov.get("flashArtifactSha256")
        sym_path = _resolve_workspace_artifact(ws, sym_rel)
        flash_path = _resolve_workspace_artifact(ws, flash_rel)

        # Verify disk SHA256 matches reported build hashes right now
        if not sym_path or not sym_path.is_file() or not sym_sha or sha256_file(sym_path) != sym_sha:
            return 1, {
                "status": "BLOCKED",
                "error": "Symbol artifact missing on disk or SHA256 drifted from build provenance",
            }
        if not flash_path or not flash_path.is_file() or not flash_sha or sha256_file(flash_path) != flash_sha:
            return 1, {
                "status": "BLOCKED",
                "error": "Flash artifact missing on disk or SHA256 drifted from build provenance",
            }

        # Reject implicit same-build linkage based only on filename/mtime proximity
        sym_updated = bool(prov.get("symbolUpdated"))
        flash_updated = bool(prov.get("flashArtifactUpdated"))
        same_file = sym_path == flash_path
        if same_file:
            same_build_verified = sym_updated
        else:
            same_build_verified = sym_updated and flash_updated
        if "sameBuildVerified" in prov and prov["sameBuildVerified"] is False:
            same_build_verified = False

        engine_name = prov.get("buildEngine") or "external-unspecified"
        artifact_origin = "keil-build" if engine_name == "local-uv4-cli" else "external-build"
        record["stage"] = "BUILD"
        record["build"] = {
            "artifactOrigin": artifact_origin,
            "buildEngine": engine_name,
            "buildOutcome": "SUCCESS",
            "projectFile": prov.get("projectFile") or record["build"].get("projectFile"),
            "targetName": got_target or expected_target,
            "symbolFile": sym_rel,
            "symbolSha256": sym_sha,
            "flashArtifact": flash_rel,
            "flashArtifactSha256": flash_sha,
            "sameBuildVerified": same_build_verified,
            "incrementalUpToDate": bool(build_payload.get("incrementalUpToDate")),
        }
        # New build invalidates previous flashImageCheck until re-checked against new artifact
        record["flashImageCheck"] = None
        record["operations"]["status"] = "SUCCESS"
        record["updatedAt"] = _now_iso()
        _append_history(
            record,
            "record-build",
            "SUCCESS",
            {
                "buildEngine": record["build"]["buildEngine"],
                "targetName": record["build"]["targetName"],
                "sameBuildVerified": same_build_verified,
                "symbolSha256": sym_sha,
                "flashArtifactSha256": flash_sha,
            },
        )
        _atomic_write_json(session_path, record)

    return 0, {"status": "SUCCESS", "sessionPath": session_path.as_posix(), "session": record}


def record_prebuilt_artifacts(
    session_ref: str,
    *,
    elf_path: Path,
    flash_artifact_path: Path | None = None,
    base_address: str | int | None = None,
    build_source: str | None = None,
    workspace: Path | None = None,
    project_config_path: Path | None = None,
    allow_bootloader_flash: bool = False,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Register externally built ELF/AXF + BIN/HEX artifacts without faking a Keil build record."""
    session_path, err = _safe_resolve_session(
        session_ref,
        explicit_data_home,
        workspace_dir=infer_workspace_dir(workspace, project_config_path, elf_path),
    )
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    try:
        from check_flash_image import _parse_hex_or_int_addr, compare_loadable_images, verify_flash_image
    except ImportError as exc:
        return 1, {
            "status": "BLOCKED",
            "code": "MISSING_WORKFLOW_HELPER",
            "error": f"check_flash_image.py is required for prebuilt artifact registration: {exc}",
        }

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        unrecovered = _detect_unrecovered_state(record)
        if unrecovered:
            return 3, {
                "status": "BLOCKED",
                "error": f"Session is locked and requires recovery before registering artifacts: {unrecovered}",
                "unrecoveredReasons": unrecovered,
            }
        if record.get("final", {}).get("closed"):
            return 1, {"status": "BLOCKED", "error": "Session is already closed"}

        bind_reasons = _verify_session_target_binding(
            record, workspace=workspace, project_config_path=project_config_path
        )
        if bind_reasons:
            return 1, {
                "status": "BLOCKED",
                "code": "TARGET_BINDING_MISMATCH",
                "error": "; ".join(bind_reasons),
                "reasons": bind_reasons,
            }

        eff_cfg_raw = (
            str(project_config_path)
            if project_config_path is not None
            else ((record.get("targetBinding") or {}).get("projectConfigPath") or record.get("projectConfigPath"))
        )
        if not eff_cfg_raw:
            return 1, {
                "status": "BLOCKED",
                "code": "MISSING_PROJECT_CONFIG",
                "error": "Session lacks a bound project config; pass --project / --project-config explicitly.",
            }
        eff_cfg_path = canonicalize_windows_path(eff_cfg_raw)
        if not eff_cfg_path.is_file():
            return 1, {
                "status": "BLOCKED",
                "code": "MISSING_PROJECT_CONFIG",
                "error": f"Project config not found: {eff_cfg_path.as_posix()}",
            }

        ws_root = workspace or (Path(record["workspace"]) if record.get("workspace") else None)
        if ws_root is None:
            ws_root = eff_cfg_path.parent.parent if eff_cfg_path.parent.name == "debug" else eff_cfg_path.parent
        ws_root = canonicalize_windows_path(ws_root)

        elf_abs = canonicalize_windows_path(elf_path)
        flash_abs = canonicalize_windows_path(flash_artifact_path) if flash_artifact_path is not None else elf_abs
        if not elf_abs.is_file():
            return 1, {"status": "BLOCKED", "code": "MISSING_ELF", "error": f"ELF/AXF not found: {elf_abs.as_posix()}"}
        if not flash_abs.is_file():
            return 1, {"status": "BLOCKED", "code": "MISSING_FLASH_ARTIFACT", "error": f"Flash artifact not found: {flash_abs.as_posix()}"}

        for label, cand in (("elf", elf_abs), ("flashArtifact", flash_abs)):
            c_chk = check_confined_path(cand, [ws_root], workspace_root=ws_root, reject_reparse_in_workspace=True)
            if not c_chk["ok"]:
                return 1, {"status": "BLOCKED", "code": c_chk["code"], "error": f"{label}: {c_chk['error']}"}

        # Verify profile binding for ELF symbolFile as well as flash artifact
        proj_cfg = load_json_file(eff_cfg_path)
        build_cfg = proj_cfg.get("build", {}) if isinstance(proj_cfg, dict) else {}
        sym_cfg = str(build_cfg.get("symbolFile") or "").strip()
        if sym_cfg and not is_placeholder_value(sym_cfg):
            expected_sym_abs = canonicalize_windows_path(ws_root / sym_cfg)
            if path_key(elf_abs) != path_key(expected_sym_abs):
                return 1, {
                    "status": "BLOCKED",
                    "code": "ARTIFACT_PATH_MISMATCH",
                    "error": (
                        f"Provided --elf ({elf_abs.as_posix()}) does not match profile build.symbolFile "
                        f"({expected_sym_abs.as_posix()})"
                    ),
                }

        # 1. Run full offline image safety check on the flash artifact
        img_code, img_rep = verify_flash_image(
            flash_abs,
            eff_cfg_path,
            base_address=base_address,
            workspace=ws_root,
            allow_bootloader_flash=allow_bootloader_flash,
            explicit_data_home=explicit_data_home,
        )
        if img_code != 0 or img_rep.get("status") != "PASS":
            return (3 if img_code == 3 else 1), {
                "status": img_rep.get("status", "BLOCKED"),
                "code": (img_rep.get("issues") or [{}])[0].get("code", "IMAGE_CHECK_FAILED"),
                "error": "Flash image safety check failed for prebuilt artifact.",
                "flashImageCheck": img_rep,
            }

        # 2. Parse BIN base address if needed and verify real loadable byte consistency
        parsed_base: int | None = None
        if flash_abs.suffix.lower() == ".bin":
            raw_base = base_address
            if raw_base is None or str(raw_base).strip() == "":
                raw_base = ((proj_cfg.get("flash") or {}) if isinstance(proj_cfg, dict) else {}).get("binBaseAddress")
            parsed_base, _ = _parse_hex_or_int_addr(raw_base)

        consistency = compare_loadable_images(elf_abs, flash_abs, bin_base_address=parsed_base)
        if not consistency.get("consistent"):
            return 1, {
                "status": "BLOCKED",
                "code": consistency.get("code", "ELF_FLASH_CONTENT_MISMATCH"),
                "error": consistency.get("error", "ELF/AXF and Flash artifact loadable content mismatch."),
                "contentConsistency": consistency,
            }

        sym_sha = sha256_file(elf_abs)
        flash_sha = sha256_file(flash_abs)
        sym_rel = elf_abs.relative_to(ws_root).as_posix()
        flash_rel = flash_abs.relative_to(ws_root).as_posix()
        clean_source = build_source.strip() if isinstance(build_source, str) and build_source.strip() else None

        record["stage"] = "PREBUILT_REGISTERED"
        record["build"] = {
            "artifactOrigin": "external-prebuilt",
            "buildEngine": clean_source or "external-prebuilt",
            "buildSource": clean_source,
            "builtByAgent": False,
            "buildOutcome": "SUCCESS",
            "projectFile": build_cfg.get("projectFile"),
            "targetName": build_cfg.get("targetName"),
            "symbolFile": sym_rel,
            "symbolSha256": sym_sha,
            "flashArtifact": flash_rel,
            "flashArtifactSha256": flash_sha,
            "imageAddressRanges": [
                {"start": iv.get("start"), "end": iv.get("end"), "size": iv.get("size")}
                for iv in img_rep.get("writeIntervals", [])
            ],
            "contentConsistency": consistency,
            "sameBuildVerified": True,
            "registeredAt": _now_iso(),
        }
        record["flashImageCheck"] = {
            "status": "PASS",
            "passed": True,
            "imagePath": img_rep.get("imagePath"),
            "projectConfigPath": img_rep.get("projectConfigPath"),
            "hardwareRevision": img_rep.get("hardwareRevision"),
            "imageFormat": img_rep.get("imageFormat"),
            "imageSha256": flash_sha,
            "writeIntervals": img_rep.get("writeIntervals", []),
            "skippedChecks": img_rep.get("skippedChecks", []),
            "flashAuthorized": False,
            "hardwareTouched": False,
            "issues": [],
            "checkedAt": _now_iso(),
        }
        record["operations"]["status"] = "PREBUILT_REGISTERED"
        record["operations"]["flashPerformed"] = False
        record["operations"]["flashAuthorized"] = False
        record["operations"]["flashVerification"] = "not-flashed"
        record["operations"]["symbolTrustState"] = "UNTRUSTED"
        record["final"]["mcuState"] = "unknown"
        record["updatedAt"] = _now_iso()
        _append_history(
            record,
            "record-prebuilt",
            "SUCCESS",
            {
                "artifactOrigin": "external-prebuilt",
                "buildSource": clean_source,
                "symbolFile": sym_rel,
                "symbolSha256": sym_sha,
                "flashArtifact": flash_rel,
                "flashArtifactSha256": flash_sha,
                "consistencyEvidenceLevel": consistency.get("evidenceLevel"),
                "flashPerformed": False,
                "symbolTrustState": "UNTRUSTED",
            },
        )
        _atomic_write_json(session_path, record)

    return 0, {
        "status": "SUCCESS",
        "artifactOrigin": "external-prebuilt",
        "flashPerformed": False,
        "symbolTrustState": "UNTRUSTED",
        "contentConsistency": consistency,
        "skippedChecks": img_rep.get("skippedChecks", []),
        "sessionPath": session_path.as_posix(),
        "session": record,
    }


def record_image_check_result(
    session_ref: str,
    *,
    check_payload: dict[str, Any] | None = None,
    image_path: Path | None = None,
    project_config_path: Path | None = None,
    base_address: str | None = None,
    explicit_data_home: str | None = None,
    allow_bootloader_flash: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Persist check_flash_image.py result into session while enforcing target-binding and SHA256 match."""
    session_path, err = _safe_resolve_session(
        session_ref,
        explicit_data_home,
        workspace_dir=infer_workspace_dir(None, project_config_path, image_path),
    )
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        bind_reasons = _verify_session_target_binding(record, project_config_path=project_config_path)
        if bind_reasons:
            return 1, {
                "status": "BLOCKED",
                "code": "TARGET_BINDING_MISMATCH",
                "error": "; ".join(bind_reasons),
                "reasons": bind_reasons,
            }

        if check_payload is None:
            if image_path is None or project_config_path is None:
                return 1, {"status": "BLOCKED", "error": "Provide --check-json or both --image and --project"}
            try:
                from check_flash_image import verify_flash_image
            except ImportError as exc:
                return 1, {
                    "status": "BLOCKED",
                    "code": "MISSING_WORKFLOW_HELPER",
                    "error": f"check_flash_image.py is only bundled with firmware-debug-workflow (or pass --check-json): {exc}",
                }
            ws_bound = Path(record["workspace"]) if record.get("workspace") else None
            _, check_payload = verify_flash_image(
                image_path,
                project_config_path,
                base_address=base_address,
                workspace=ws_bound,
                allow_bootloader_flash=allow_bootloader_flash,
            )

        payload_cfg = check_payload.get("projectConfigPath")
        rec_cfg = (record.get("targetBinding") or {}).get("projectConfigPath") or record.get("projectConfigPath")
        if payload_cfg and rec_cfg and path_key(payload_cfg) != path_key(rec_cfg):
            return 1, {
                "status": "BLOCKED",
                "code": "TARGET_BINDING_MISMATCH",
                "error": f"Image check profile {payload_cfg!r} != session profile {rec_cfg!r}",
            }

        expected_flash_sha = record["build"].get("flashArtifactSha256")
        checked_sha = check_payload.get("imageSha256")
        issues = list(check_payload.get("issues", []))
        status = str(check_payload.get("status", "BLOCKED")).upper()
        if expected_flash_sha and checked_sha and expected_flash_sha.lower() != str(checked_sha).lower():
            status = "BLOCKED"
            issues.append(
                {
                    "code": "SESSION_SHA256_MISMATCH",
                    "message": (
                        f"Checked image SHA256 ({checked_sha}) != session build.flashArtifactSha256 "
                        f"({expected_flash_sha})"
                    ),
                }
            )

        record["flashImageCheck"] = {
            "status": status,
            "passed": status == "PASS" and not issues,
            "imagePath": check_payload.get("imagePath"),
            "projectConfigPath": payload_cfg,
            "hardwareRevision": check_payload.get("hardwareRevision"),
            "imageFormat": check_payload.get("imageFormat"),
            "imageSha256": checked_sha,
            "writeIntervals": check_payload.get("writeIntervals", []),
            "issues": issues,
            "checkedAt": _now_iso(),
        }
        record["updatedAt"] = _now_iso()
        _append_history(
            record,
            "record-image-check",
            "SUCCESS" if record["flashImageCheck"]["passed"] else status,
            {"imageSha256": checked_sha, "passed": record["flashImageCheck"]["passed"]},
        )
        _atomic_write_json(session_path, record)

    out_code = 0 if record["flashImageCheck"]["passed"] else (3 if status == "UNKNOWN" else 1)
    return out_code, {
        "status": "SUCCESS" if out_code == 0 else status,
        "sessionPath": session_path.as_posix(),
        "session": record,
    }


def begin_operation(
    session_ref: str,
    *,
    op_type: str,
    owner: str,
    pid: int | None = None,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Mark an in-flight operation atomically so crashes/power-loss leave a detectable trace."""
    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        unrecovered = _detect_unrecovered_state(record)
        if unrecovered:
            return 3, {
                "status": "BLOCKED",
                "error": f"Cannot start '{op_type}' while session requires recovery: {unrecovered}",
                "unrecoveredReasons": unrecovered,
            }

        op_id = f"{op_type}-{secrets.token_hex(4)}"
        pending = {
            "opId": op_id,
            "opType": op_type,
            "owner": owner,
            "pid": pid,
            "startedAt": _now_iso(),
        }
        record["operations"]["pendingOperation"] = pending
        record["operations"]["status"] = "IN_PROGRESS"
        record["updatedAt"] = _now_iso()
        _append_history(record, "begin-op", "IN_PROGRESS", pending)
        _atomic_write_json(session_path, record)

    return 0, {"status": "SUCCESS", "opId": op_id, "sessionPath": session_path.as_posix(), "session": record}


def finish_operation(
    session_ref: str,
    *,
    op_id: str,
    outcome: str,
    detail: str = "",
    mcu_state: str | None = None,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Complete a tracked in-flight operation; UNKNOWN outcome locks the session safely."""
    norm_outcome = outcome.strip().upper()
    if norm_outcome not in ("SUCCESS", "FAILED", "UNKNOWN", "BLOCKED"):
        return 1, {"status": "BLOCKED", "error": f"Invalid outcome {outcome!r}"}

    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        pending = record["operations"].get("pendingOperation")
        if not isinstance(pending, dict) or pending.get("opId") != op_id:
            return 1, {
                "status": "BLOCKED",
                "error": f"Pending operation mismatch (expected opId={pending.get('opId') if isinstance(pending, dict) else None!r}, got {op_id!r})",
            }

        record["operations"]["status"] = norm_outcome
        if norm_outcome == "UNKNOWN":
            record["operations"]["unknownLock"] = True
            record["operations"]["unknownReason"] = detail or f"Operation {pending.get('opType')} returned UNKNOWN"
            # Keep pendingOperation retained as unrecovered evidence for UNKNOWN
            pending["outcome"] = "UNKNOWN"
            record["final"]["mcuState"] = "unknown"
        else:
            record["operations"]["pendingOperation"] = None
            if mcu_state:
                record["final"]["mcuState"] = mcu_state
            if pending.get("opType") == "flash":
                record["operations"]["flashVerification"] = (
                    "verified" if norm_outcome == "SUCCESS" else f"failed:{norm_outcome.lower()}"
                )

        record["updatedAt"] = _now_iso()
        _append_history(record, "finish-op", norm_outcome, {"opId": op_id, "detail": detail})
        _atomic_write_json(session_path, record)

    return (3 if norm_outcome == "UNKNOWN" else 0), {
        "status": norm_outcome,
        "sessionPath": session_path.as_posix(),
        "session": record,
    }


def resolve_recovery(
    session_ref: str,
    *,
    evidence: str,
    confirm_process_stopped: bool,
    resolved_outcome: str = "FAILED",
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Explicitly resolve UNKNOWN/interrupted state only after process stop is verified."""
    norm = resolved_outcome.strip().upper()
    if norm not in ("SUCCESS", "FAILED", "BLOCKED"):
        return 1, {"status": "BLOCKED", "error": f"resolved outcome must be SUCCESS, FAILED, or BLOCKED, got {resolved_outcome!r}"}
    if not evidence.strip():
        return 1, {"status": "BLOCKED", "error": "Recovery requires non-empty --evidence summarizing passive checks"}
    if not confirm_process_stopped:
        return 3, {
            "status": "UNKNOWN",
            "error": "All child build/flash activity is NOT confirmed stopped; keeping UNKNOWN lock active",
        }

    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        pending = record["operations"].get("pendingOperation")
        if isinstance(pending, dict) and isinstance(pending.get("pid"), int):
            if _is_pid_running(pending["pid"]):
                return 3, {
                    "status": "UNKNOWN",
                    "error": f"Child PID {pending['pid']} is still running; refusing to unlock UNKNOWN state",
                }

        record["operations"]["unknownLock"] = False
        record["operations"]["unknownReason"] = None
        record["operations"]["buildProcessMayStillBeRunning"] = False
        record["operations"]["pendingOperation"] = None
        record["operations"]["status"] = norm
        record["updatedAt"] = _now_iso()
        _append_history(
            record,
            "resolve-recovery",
            norm,
            {"evidence": evidence.strip(), "confirmProcessStopped": True},
        )
        _atomic_write_json(session_path, record)

    return 0, {"status": "SUCCESS", "sessionPath": session_path.as_posix(), "session": record}


def check_preflight_flash(
    session_ref: str,
    *,
    requested_flash_owner: str,
    workspace: Path | None = None,
    project_config_path: Path | None = None,
    allow_bootloader_flash: bool = False,
    user_authorized: bool = False,
    require_user_authorization: bool = False,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Enforce target binding, bootloader auth, recovery lock, build SHA256, and flash image PASS."""
    session_path, err = _safe_resolve_session(
        session_ref, explicit_data_home, workspace_dir=infer_workspace_dir(workspace, project_config_path)
    )
    if err is not None:
        return 1, {"status": "BLOCKED", "allowedToFlash": False, "reasons": [err["error"]]}
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "BLOCKED", "allowedToFlash": False, "reasons": ["Session file not found"]}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
    if not isinstance(record, dict):
        return 1, {"status": "BLOCKED", "allowedToFlash": False, "reasons": ["Invalid session JSON"]}

    reasons: list[str] = []
    unrecovered = _detect_unrecovered_state(record)
    reasons.extend(unrecovered)

    reasons.extend(
        _verify_session_target_binding(
            record,
            workspace=workspace,
            project_config_path=project_config_path,
        )
    )

    ops = record.get("operations", {})
    if record.get("final", {}).get("closed"):
        reasons.append("Session is already closed")

    tb = record.get("targetBinding") if isinstance(record.get("targetBinding"), dict) else {}
    if (tb.get("imageRole") == "bootloader" or tb.get("defaultFlashAllowed") is False) and not allow_bootloader_flash:
        reasons.append(
            "BOOTLOADER_FLASH_DISABLED_BY_DEFAULT: bootloader updates require explicit authorization "
            "(--allow-bootloader-flash) in an isolated update workflow"
        )

    configured_owner = ops.get("flashOwner")
    if not configured_owner or configured_owner != requested_flash_owner:
        reasons.append(f"Flash owner mismatch: session={configured_owner!r}, requested={requested_flash_owner!r}")

    if ops.get("gdbConnected") or ops.get("probeOwner") not in (None, "", "none"):
        reasons.append(f"Probe handoff barrier: probe held by {ops.get('probeOwner')!r} (gdbConnected={ops.get('gdbConnected')})")

    build = record.get("build", {})
    if build.get("buildOutcome") != "SUCCESS":
        reasons.append(f"buildOutcome is {build.get('buildOutcome')!r}, expected 'SUCCESS'")
    if not build.get("sameBuildVerified"):
        reasons.append("sameBuildVerified is False; cannot prove ELF/AXF and flash image came from the same build")

    ws = workspace or (Path(record["workspace"]) if record.get("workspace") else None)
    sym_sha = build.get("symbolSha256")
    flash_sha = build.get("flashArtifactSha256")
    sym_path = _resolve_workspace_artifact(ws, build.get("symbolFile"))
    flash_path = _resolve_workspace_artifact(ws, build.get("flashArtifact"))
    if not sym_path or not sym_path.is_file() or not sym_sha or sha256_file(sym_path) != sym_sha:
        reasons.append("Disk symbolFile missing, escaped workspace, or SHA256 != build.symbolSha256")
    if not flash_path or not flash_path.is_file() or not flash_sha or sha256_file(flash_path) != flash_sha:
        reasons.append("Disk flashArtifact missing, escaped workspace, or SHA256 != build.flashArtifactSha256")

    img_check = record.get("flashImageCheck")
    if not isinstance(img_check, dict) or not img_check.get("passed"):
        reasons.append("flashImageCheck has not passed")
    elif flash_sha and img_check.get("imageSha256") != flash_sha:
        reasons.append("flashImageCheck.imageSha256 does not match build.flashArtifactSha256")

    if (build.get("artifactOrigin") == "external-prebuilt" or require_user_authorization) and not user_authorized:
        reasons.append(
            "FLASH_AUTHORIZATION_REQUIRED: explicit user flash authorization (--user-authorized) is required before flashing"
        )

    if reasons:
        code = 3 if unrecovered else 1
        return code, {
            "status": "UNKNOWN" if unrecovered else "BLOCKED",
            "allowedToFlash": False,
            "reasons": reasons,
            "note": "Offline gate blocks workflow callers only; hardware MCP calls remain external unless gated.",
        }

    return 0, {
        "status": "PASS",
        "allowedToFlash": True,
        "flashOwner": requested_flash_owner,
        "flashArtifact": build.get("flashArtifact"),
        "flashArtifactSha256": flash_sha,
        "symbolFile": build.get("symbolFile"),
        "symbolSha256": sym_sha,
        "note": "Offline preflight passed; requires explicit user flash authorization before calling MCP.",
    }


def check_preflight_gdb(
    session_ref: str,
    *,
    workspace: Path | None = None,
    project_config_path: Path | None = None,
    symbol_trust_state: str = "UNTRUSTED",
    raw_hardware_only: bool = False,
    allow_parity_probe: bool = False,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Enforce session target binding and symbol trust separation before GDB source-level debugging."""
    session_path, err = _safe_resolve_session(
        session_ref, explicit_data_home, workspace_dir=infer_workspace_dir(workspace, project_config_path)
    )
    if err is not None:
        return 1, {"status": "BLOCKED", "sourceMappingAllowed": False, "reasons": [err["error"]]}
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "BLOCKED", "sourceMappingAllowed": False, "reasons": ["Session file not found"]}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
    if not isinstance(record, dict):
        return 1, {"status": "BLOCKED", "sourceMappingAllowed": False, "reasons": ["Invalid session JSON"]}

    reasons: list[str] = []
    unrecovered = _detect_unrecovered_state(record)
    reasons.extend(unrecovered)
    reasons.extend(_verify_session_target_binding(record, workspace=workspace, project_config_path=project_config_path))
    if record.get("final", {}).get("closed"):
        reasons.append("Session is already closed")

    if reasons:
        code = 3 if unrecovered else 1
        return code, {
            "status": "UNKNOWN" if unrecovered else "BLOCKED",
            "sourceMappingAllowed": False,
            "scopedSourceInspectionAllowed": False,
            "rawHardwareInspectionAllowed": False,
            "reasons": reasons,
        }

    norm_trust = symbol_trust_state.strip().upper()
    attach_notice = (
        "Zero-reset attach still pauses the CPU and runs probe InitTarget() (which may mutate DEMCR); "
        "do not claim zero-side-effect attach and never auto-reflash on mismatch."
    )
    if norm_trust == "TRUSTED":
        return 0, {
            "status": "PASS",
            "symbolTrustState": "TRUSTED",
            "sourceMappingAllowed": True,
            "scopedSourceInspectionAllowed": True,
            "wholeFirmwareParityProven": True,
            "rawHardwareInspectionAllowed": True,
            "attachSideEffectNotice": attach_notice,
            "targetBinding": record.get("targetBinding"),
        }
    if norm_trust == "PARTIALLY_VERIFIED":
        return 0, {
            "status": "SCOPED_PARTIAL_TRUST",
            "symbolTrustState": "PARTIALLY_VERIFIED",
            "sourceMappingAllowed": False,
            "scopedSourceInspectionAllowed": True,
            "wholeFirmwareParityProven": False,
            "rawHardwareInspectionAllowed": True,
            "caveat": (
                "Local Flash machine-code sampling proves ONLY local match at verified addresses/functions, "
                "not whole-firmware equivalence; do not claim full-image parity without full readback/CRC32/SHA-256."
            ),
            "attachSideEffectNotice": attach_notice,
            "targetBinding": record.get("targetBinding"),
        }
    if allow_parity_probe:
        return 0, {
            "status": "LIMITED_PARITY_PROBE_ONLY",
            "symbolTrustState": "UNTRUSTED",
            "sourceMappingAllowed": False,
            "scopedSourceInspectionAllowed": False,
            "parityProbeAttachAllowed": True,
            "rawHardwareInspectionAllowed": True,
            "attachSideEffectNotice": attach_notice,
            "allowedActions": [
                "After explicit user attach/halt authorization, perform zero-reset, zero-flash attach",
                "Read VTOR and target Flash machine-code words read-only and compare against local ELF/AXF",
                "Re-run check_symbols.py with --board-parity-level partial-code-sample or full-image-verify before setting source breakpoints",
                "On any mismatch, STOP immediately; never auto-reflash",
            ],
            "targetBinding": record.get("targetBinding"),
        }
    if raw_hardware_only:
        return 0, {
            "status": "LIMITED_RAW_HARDWARE_ONLY",
            "symbolTrustState": "UNTRUSTED",
            "sourceMappingAllowed": False,
            "scopedSourceInspectionAllowed": False,
            "rawHardwareInspectionAllowed": True,
            "attachSideEffectNotice": attach_notice,
            "targetBinding": record.get("targetBinding"),
        }

    return 1, {
        "status": "BLOCKED",
        "code": "UNTRUSTED_SYMBOLS",
        "symbolTrustState": "UNTRUSTED",
        "sourceMappingAllowed": False,
        "scopedSourceInspectionAllowed": False,
        "rawHardwareInspectionAllowed": True,
        "reasons": [
            "AXF symbol trust is UNTRUSTED (stale build or unverified board firmware); "
            "source line/variable/breakpoint mapping is blocked (for pre-flashed boards, use --allow-parity-probe "
            "after explicit attach/halt authorization to read VTOR & Flash words read-only, or --raw-hardware-only for raw PC/regs/mem)"
        ],
    }


def update_session_fields(
    session_ref: str,
    *,
    stage: str | None = None,
    probe_owner: str | None = None,
    gdb_connected: bool | None = None,
    regression: str | None = None,
    mcu_state: str | None = None,
    add_breakpoint: str | None = None,
    remove_breakpoint: str | None = None,
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Atomically update controlled metadata fields on a session record."""
    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        if stage:
            record["stage"] = stage
        if probe_owner is not None:
            record["operations"]["probeOwner"] = probe_owner
        if gdb_connected is not None:
            record["operations"]["gdbConnected"] = gdb_connected
        if regression is not None:
            record["final"]["regression"] = regression
        if mcu_state is not None:
            record["final"]["mcuState"] = mcu_state
        bps = record["operations"].setdefault("breakpointsCreated", [])
        if add_breakpoint and add_breakpoint not in bps:
            bps.append(add_breakpoint)
        if remove_breakpoint and remove_breakpoint in bps:
            bps.remove(remove_breakpoint)
        record["updatedAt"] = _now_iso()
        _append_history(record, "update", str(record["operations"].get("status", "OK")), {"stage": record.get("stage")})
        _atomic_write_json(session_path, record)

    return 0, {"status": "SUCCESS", "sessionPath": session_path.as_posix(), "session": record}


def close_session(
    session_ref: str,
    *,
    exit_policy: str,
    mcu_state: str,
    probe_released: bool,
    breakpoints_cleared: bool,
    regression: str = "not-run",
    explicit_data_home: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Finalize session teardown evidence cleanly."""
    if exit_policy not in VALID_EXIT_POLICIES:
        return 1, {"status": "BLOCKED", "error": f"Invalid exitPolicy {exit_policy!r}"}

    session_path, err = _safe_resolve_session(session_ref, explicit_data_home)
    if err is not None:
        return 1, err
    assert session_path is not None
    if not session_path.is_file():
        return 1, {"status": "MISSING_SESSION", "error": f"Session not found: {session_path.as_posix()}"}

    with _session_file_lock(session_path):
        record = load_json_file(session_path)
        if not isinstance(record, dict):
            return 1, {"status": "CORRUPT_SESSION", "error": "Invalid session JSON"}

        unrecovered = _detect_unrecovered_state(record)
        record["stage"] = "DONE"
        record["updatedAt"] = _now_iso()
        record["final"] = {
            "closed": True,
            "mcuState": "unknown" if unrecovered else mcu_state,
            "exitPolicyApplied": exit_policy,
            "probeReleased": probe_released,
            "breakpointsCleared": breakpoints_cleared,
            "regression": regression,
        }
        _append_history(
            record,
            "close",
            "UNKNOWN" if unrecovered else "SUCCESS",
            {"exitPolicyApplied": exit_policy, "probeReleased": probe_released},
        )
        validation = validate_session_record(record)
        if validation["errors"]:
            return 1, {"status": "BLOCKED", "error": f"Session schema invalid on close: {validation['errors']}"}
        _atomic_write_json(session_path, record)

    return (3 if unrecovered else 0), {
        "status": "UNKNOWN" if unrecovered else "SUCCESS",
        "closedWithUnrecoveredState": bool(unrecovered),
        "sessionPath": session_path.as_posix(),
        "session": record,
    }


def _load_json_input(source: str) -> dict[str, Any]:
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("Input JSON must be an object")
    return obj


def _parse_bool(raw: str) -> bool:
    low = raw.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise argparse.ArgumentTypeError(f"Expected boolean string, got {raw!r}")


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Locked session evidence manager under FIRMWARE_DEBUG_HOME.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Create a new session record.")
    p_create.add_argument("--project", help="Path to target debug config JSON (e.g. debug/targets/<profile>.json or debug/project.json).")
    p_create.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_create.add_argument("--station", default="unknown-station", help="Station ID.")
    p_create.add_argument("--session-id", help="Explicit session ID.")
    p_create.add_argument("--intent", choices=sorted(VALID_INTENTS), default="preserve-attach")
    p_create.add_argument("--flash-owner", help="Override flashOwner.")
    p_create.add_argument("--workspace", help="Target project workspace root.")

    p_show = sub.add_parser("show", help="Show session record and recovery status.")
    p_show.add_argument("--session", required=True, help="Session ID or JSON path.")

    p_build = sub.add_parser("record-build", help="Record keil_build.py provenance into session.")
    p_build.add_argument("--session", required=True)
    p_build.add_argument("--build-json", required=True, help="Path to keil_build --json output or '-' for stdin.")
    p_build.add_argument("--project", help="Optional target profile JSON to assert binding.")
    p_build.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_build.add_argument("--workspace", help="Workspace override.")

    p_preb = sub.add_parser("record-prebuilt", help="Register externally built ELF/AXF + BIN/HEX without requiring Keil.")
    p_preb.add_argument("--session", required=True)
    p_preb.add_argument("--elf", required=True, help="Path to existing .elf/.axf with symbols.")
    p_preb.add_argument("--flash-artifact", help="Optional .hex/.bin/.elf/.axf image (defaults to --elf).")
    p_preb.add_argument("--base-address", help="Explicit hex/int base address when registering a raw .bin image.")
    p_preb.add_argument("--build-source", help="Optional external build source label (e.g., gcc-cmake, external-ide).")
    p_preb.add_argument("--project", help="Target profile JSON to bind and verify.")
    p_preb.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_preb.add_argument("--workspace", help="Workspace root override.")
    p_preb.add_argument("--allow-bootloader-flash", action="store_true")

    p_img = sub.add_parser("record-image-check", help="Record check_flash_image.py result into session.")
    p_img.add_argument("--session", required=True)
    p_img.add_argument("--check-json", help="Path to check_flash_image --json output or '-'.")
    p_img.add_argument("--image", help="Image path (used when --check-json omitted).")
    p_img.add_argument("--project", help="Project config JSON path (used when --check-json omitted).")
    p_img.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_img.add_argument("--base-address", help="Base address for BIN when running inline check.")
    p_img.add_argument("--allow-bootloader-flash", action="store_true")

    p_begin = sub.add_parser("begin-op", help="Mark an in-flight operation for crash recovery.")
    p_begin.add_argument("--session", required=True)
    p_begin.add_argument("--op-type", required=True)
    p_begin.add_argument("--owner", required=True)
    p_begin.add_argument("--pid", type=int)

    p_fin = sub.add_parser("finish-op", help="Complete an in-flight operation.")
    p_fin.add_argument("--session", required=True)
    p_fin.add_argument("--op-id", required=True)
    p_fin.add_argument("--outcome", required=True, choices=("SUCCESS", "FAILED", "UNKNOWN", "BLOCKED"))
    p_fin.add_argument("--detail", default="")
    p_fin.add_argument("--mcu-state")

    p_rec = sub.add_parser("resolve-recovery", help="Unlock UNKNOWN/interrupted state after verifying stop.")
    p_rec.add_argument("--session", required=True)
    p_rec.add_argument("--evidence", required=True)
    p_rec.add_argument("--confirm-process-stopped", type=_parse_bool, required=True)
    p_rec.add_argument("--outcome", default="FAILED", choices=("SUCCESS", "FAILED", "BLOCKED"))

    p_pre = sub.add_parser("preflight-flash", help="Evaluate session safety gates before calling MCP flash.")
    p_pre.add_argument("--session", required=True)
    p_pre.add_argument("--flash-owner", required=True)
    p_pre.add_argument("--workspace", help="Optional active workspace root to assert binding.")
    p_pre.add_argument("--project", help="Optional target profile JSON to assert binding.")
    p_pre.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_pre.add_argument("--allow-bootloader-flash", action="store_true")
    p_pre.add_argument("--user-authorized", action="store_true", help="Confirm explicit user flash authorization.")
    p_pre.add_argument("--require-user-auth", action="store_true", help="Require --user-authorized even for non-prebuilt records.")

    p_gdb = sub.add_parser("preflight-gdb", help="Evaluate session binding and symbol trust before GDB debugging.")
    p_gdb.add_argument("--session", required=True)
    p_gdb.add_argument("--workspace", help="Optional active workspace root to assert binding.")
    p_gdb.add_argument("--project", help="Optional target profile JSON to assert binding.")
    p_gdb.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    p_gdb.add_argument(
        "--symbol-trust",
        default="UNTRUSTED",
        help="Evaluated check_symbols symbolTrustState (TRUSTED, PARTIALLY_VERIFIED, or UNTRUSTED).",
    )
    p_gdb.add_argument(
        "--raw-hardware-only",
        action="store_true",
        help="Allow raw register/memory inspection without trusting AXF source mapping.",
    )
    p_gdb.add_argument(
        "--allow-parity-probe",
        action="store_true",
        help=(
            "Allow authorized zero-reset, zero-flash attach ONLY to read VTOR and target Flash machine-code "
            "words for pre-flashed symbol parity verification before enabling source breakpoints."
        ),
    )

    p_upd = sub.add_parser("update", help="Update controlled session fields atomically.")
    p_upd.add_argument("--session", required=True)
    p_upd.add_argument("--stage")
    p_upd.add_argument("--probe-owner")
    p_upd.add_argument("--gdb-connected", type=_parse_bool)
    p_upd.add_argument("--regression")
    p_upd.add_argument("--mcu-state")
    p_upd.add_argument("--add-breakpoint")
    p_upd.add_argument("--remove-breakpoint")

    p_close = sub.add_parser("close", help="Finalize session teardown record.")
    p_close.add_argument("--session", required=True)
    p_close.add_argument("--exit-policy", required=True, choices=sorted(VALID_EXIT_POLICIES))
    p_close.add_argument("--mcu-state", required=True)
    p_close.add_argument("--probe-released", type=_parse_bool, required=True)
    p_close.add_argument("--breakpoints-cleared", type=_parse_bool, required=True)
    p_close.add_argument("--regression", default="not-run")

    args = parser.parse_args(argv)
    resolved_project_arg: str | None = None
    if hasattr(args, "project") or hasattr(args, "project_config"):
        try:
            resolved_project_arg = resolve_project_config_arg(
                getattr(args, "project", None),
                getattr(args, "project_config", None),
            )
        except ValueError as exc:
            err_payload = {"status": "ARGUMENT_CONFLICT", "code": "PROJECT_ARG_CONFLICT", "error": str(exc)}
            if args.json:
                print(json.dumps(err_payload, indent=2, ensure_ascii=False))
            else:
                print(str(exc), file=sys.stderr)
            return 2

    if args.command == "create":
        code, report = create_session(
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            station_id=args.station,
            session_id=args.session_id,
            gdb_intent=args.intent,
            flash_owner=args.flash_owner,
            explicit_data_home=args.data_home,
            workspace=Path(args.workspace).expanduser() if args.workspace else None,
        )
    elif args.command == "show":
        code, report = show_session(args.session, args.data_home)
    elif args.command == "record-build":
        code, report = record_build_result(
            args.session,
            _load_json_input(args.build_json),
            workspace=Path(args.workspace).expanduser() if args.workspace else None,
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            explicit_data_home=args.data_home,
        )
    elif args.command == "record-prebuilt":
        code, report = record_prebuilt_artifacts(
            args.session,
            elf_path=Path(args.elf).expanduser(),
            flash_artifact_path=Path(args.flash_artifact).expanduser() if args.flash_artifact else None,
            base_address=args.base_address,
            build_source=args.build_source,
            workspace=Path(args.workspace).expanduser() if args.workspace else None,
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            allow_bootloader_flash=args.allow_bootloader_flash,
            explicit_data_home=args.data_home,
        )
    elif args.command == "record-image-check":
        code, report = record_image_check_result(
            args.session,
            check_payload=_load_json_input(args.check_json) if args.check_json else None,
            image_path=Path(args.image).expanduser() if args.image else None,
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            base_address=args.base_address,
            explicit_data_home=args.data_home,
            allow_bootloader_flash=args.allow_bootloader_flash,
        )
    elif args.command == "begin-op":
        code, report = begin_operation(
            args.session, op_type=args.op_type, owner=args.owner, pid=args.pid, explicit_data_home=args.data_home
        )
    elif args.command == "finish-op":
        code, report = finish_operation(
            args.session,
            op_id=args.op_id,
            outcome=args.outcome,
            detail=args.detail,
            mcu_state=args.mcu_state,
            explicit_data_home=args.data_home,
        )
    elif args.command == "resolve-recovery":
        code, report = resolve_recovery(
            args.session,
            evidence=args.evidence,
            confirm_process_stopped=args.confirm_process_stopped,
            resolved_outcome=args.outcome,
            explicit_data_home=args.data_home,
        )
    elif args.command == "preflight-flash":
        code, report = check_preflight_flash(
            args.session,
            requested_flash_owner=args.flash_owner,
            workspace=Path(args.workspace).expanduser() if args.workspace else None,
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            allow_bootloader_flash=args.allow_bootloader_flash,
            user_authorized=args.user_authorized,
            require_user_authorization=args.require_user_auth,
            explicit_data_home=args.data_home,
        )
    elif args.command == "preflight-gdb":
        code, report = check_preflight_gdb(
            args.session,
            workspace=Path(args.workspace).expanduser() if args.workspace else None,
            project_config_path=Path(resolved_project_arg).expanduser() if resolved_project_arg else None,
            symbol_trust_state=args.symbol_trust,
            raw_hardware_only=args.raw_hardware_only,
            allow_parity_probe=args.allow_parity_probe,
            explicit_data_home=args.data_home,
        )
    elif args.command == "update":
        code, report = update_session_fields(
            args.session,
            stage=args.stage,
            probe_owner=args.probe_owner,
            gdb_connected=args.gdb_connected,
            regression=args.regression,
            mcu_state=args.mcu_state,
            add_breakpoint=args.add_breakpoint,
            remove_breakpoint=args.remove_breakpoint,
            explicit_data_home=args.data_home,
        )
    else:
        code, report = close_session(
            args.session,
            exit_policy=args.exit_policy,
            mcu_state=args.mcu_state,
            probe_released=args.probe_released,
            breakpoints_cleared=args.breakpoints_cleared,
            regression=args.regression,
            explicit_data_home=args.data_home,
        )

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Session {args.command}: {report.get('status')}")
        if "error" in report:
            print(f"  error: {report['error']}", file=sys.stderr)
        for reason in report.get("reasons", []) or report.get("unrecoveredReasons", []):
            print(f"  reason: {reason}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
