#!/usr/bin/env python3
"""Offline schema and safety validator for project, station, and session configs."""

from __future__ import annotations

import argparse
import json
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
    infer_workspace_dir,
    is_placeholder_value,
    load_json_file,
    resolve_project_config_arg,
    resolve_session_path,
    resolve_station_path,
)

VALID_INTENTS = frozenset({"probe-test", "preserve-attach", "launch"})
VALID_EXIT_POLICIES = frozenset({"leave-halted", "restore", "resume-with-approval"})
VALID_SELECTIONS = frozenset({"auto-if-single", "serial-number", "explicit"})
VALID_PROVIDERS = frozenset({"jlink", "openocd", "probe-rs", "custom"})
VALID_IMAGE_ROLES = frozenset({"app", "bootloader", "test"})


def _is_valid_sha256(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    cleaned = value.strip().lower()
    return len(cleaned) == 64 and all(ch in "0123456789abcdef" for ch in cleaned)


def _check_project_rel_path(raw: Any, label: str, errors: list[str]) -> None:
    text = str(raw or "").strip()
    if not text or is_placeholder_value(text):
        return
    if text.startswith(("\\\\", "//")):
        errors.append(f"{label} must not be a UNC/network path: {text!r}")
        return
    normalized = text.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p and p != "."]
    # Relative project paths must stay within workspace root unless explicitly absolute
    if not Path(normalized).is_absolute() and ":" not in normalized:
        depth = 0
        for part in parts:
            if part == "..":
                depth -= 1
                if depth < 0:
                    errors.append(f"{label} traverses above workspace root via '..': {text!r}")
                    return
            else:
                depth += 1


def _parse_int(value: Any, label: str, errors: list[str]) -> int | None:
    if isinstance(value, bool):
        errors.append(f"{label} must be a hex/int value, not boolean")
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = int(value.strip(), 0)
        except ValueError:
            errors.append(f"{label} has invalid integer/hex value: {value!r}")
            return None
    else:
        errors.append(f"{label} is missing or empty")
        return None
    if parsed < 0:
        errors.append(f"{label} must be non-negative: {parsed}")
        return None
    return parsed


def _parse_range_list(
    ranges: Any, label: str, errors: list[str], allow_empty: bool
) -> list[tuple[str, int, int]]:
    if not isinstance(ranges, list):
        errors.append(f"{label} must be a list")
        return []
    if not ranges and not allow_empty:
        errors.append(f"{label} must not be empty when flash safety bounds are enforced")
        return []
    parsed: list[tuple[str, int, int]] = []
    for idx, entry in enumerate(ranges):
        item_label = f"{label}[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{item_label} must be an object")
            continue
        name = str(entry.get("name", f"range-{idx}"))
        start = _parse_int(entry.get("start"), f"{item_label}.start", errors)
        size = _parse_int(entry.get("size"), f"{item_label}.size", errors)
        if start is not None and size is not None:
            if size == 0:
                errors.append(f"{item_label}.size must be > 0")
            else:
                parsed.append((name, start, start + size))
    return parsed


def _ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def validate_project_config(data: Any) -> dict[str, list[str]]:
    """Validate project debug configuration schema and Flash safety boundaries."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return {"errors": ["project config must be a JSON object"], "warnings": []}

    if data.get("schemaVersion") != 2:
        errors.append(f"schemaVersion must be 2, got {data.get('schemaVersion')!r}")
    if not str(data.get("projectId", "")).strip():
        errors.append("projectId must be a non-empty string")

    target = data.get("target")
    if not isinstance(target, dict):
        errors.append("target must be an object")
    else:
        if not str(target.get("device", "")).strip():
            errors.append("target.device must be non-empty")
        elif is_placeholder_value(str(target.get("device"))):
            warnings.append("target.device is still a template placeholder")
        if not str(target.get("architecture", "")).strip():
            errors.append("target.architecture must be non-empty")
        if "hardwareRevision" in target and target["hardwareRevision"] is not None:
            if not str(target["hardwareRevision"]).strip():
                errors.append("target.hardwareRevision must be non-empty when provided")
        if "svdPath" in target and target["svdPath"] is not None:
            _check_project_rel_path(target["svdPath"], "target.svdPath", errors)

    build = data.get("build")
    if not isinstance(build, dict):
        errors.append("build must be an object")
    else:
        for key in ("system", "symbolFile"):
            if not str(build.get(key, "")).strip():
                errors.append(f"build.{key} must be non-empty")
        for path_key_name in ("projectFile", "symbolFile", "flashArtifact"):
            if path_key_name in build and build[path_key_name] is not None:
                _check_project_rel_path(build[path_key_name], f"build.{path_key_name}", errors)
        image_role = build.get("imageRole")
        if image_role is not None and str(image_role).strip() not in VALID_IMAGE_ROLES:
            errors.append(
                f"build.imageRole must be one of {sorted(VALID_IMAGE_ROLES)}, got {image_role!r}"
            )
        for sha_key in ("expectedSymbolSha256", "expectedFlashArtifactSha256"):
            if sha_key in build and build[sha_key] is not None and not _is_valid_sha256(build[sha_key]):
                errors.append(f"build.{sha_key} must be null or 64-char hex SHA-256")
        if "artifactChecks" in build and build["artifactChecks"] is not None:
            ac = build["artifactChecks"]
            if not isinstance(ac, dict):
                errors.append("build.artifactChecks must be an object when provided")
            else:
                for list_key in ("requiredMarkers", "forbiddenMarkers"):
                    if list_key in ac and (
                        not isinstance(ac[list_key], list)
                        or any(not isinstance(item, str) or not item for item in ac[list_key])
                    ):
                        errors.append(f"build.artifactChecks.{list_key} must be a list of non-empty strings")

    flash = data.get("flash")
    if not isinstance(flash, dict):
        errors.append("flash must be an object")
    else:
        if not str(flash.get("owner", "")).strip():
            errors.append("flash.owner must be non-empty")
        if not isinstance(flash.get("requireVerify"), bool):
            errors.append("flash.requireVerify must be a boolean")
        if "defaultFlashAllowed" in flash and not isinstance(flash["defaultFlashAllowed"], bool):
            errors.append("flash.defaultFlashAllowed must be a boolean when provided")
        if (
            isinstance(build, dict)
            and str(build.get("imageRole", "")).strip() == "bootloader"
            and flash.get("defaultFlashAllowed") is True
        ):
            errors.append(
                "bootloader profiles must keep flash.defaultFlashAllowed=false to prevent accidental updates"
            )
        allowed = _parse_range_list(
            flash.get("allowedRanges"), "flash.allowedRanges", errors, allow_empty=False
        )
        protected = _parse_range_list(
            flash.get("protectedRanges", []), "flash.protectedRanges", errors, allow_empty=True
        )
        for a_name, a_start, a_end in allowed:
            for p_name, p_start, p_end in protected:
                if _ranges_overlap(a_start, a_end, p_start, p_end):
                    errors.append(
                        f"flash.allowedRanges ({a_name}) overlaps protectedRanges ({p_name})"
                    )

    binding = data.get("binding")
    if binding is not None:
        if not isinstance(binding, dict):
            errors.append("binding must be an object when provided")
        else:
            if isinstance(target, dict) and binding.get("device") and binding.get("device") != target.get("device"):
                errors.append("binding.device does not match target.device")
            if (
                isinstance(target, dict)
                and binding.get("hardwareRevision")
                and target.get("hardwareRevision")
                and binding.get("hardwareRevision") != target.get("hardwareRevision")
            ):
                errors.append("binding.hardwareRevision does not match target.hardwareRevision")
            if (
                isinstance(build, dict)
                and binding.get("targetName")
                and build.get("targetName")
                and binding.get("targetName") != build.get("targetName")
            ):
                errors.append("binding.targetName does not match build.targetName")
            if (
                isinstance(build, dict)
                and binding.get("keilProjectFile")
                and build.get("projectFile")
                and str(binding.get("keilProjectFile")).replace("\\", "/")
                != str(build.get("projectFile")).replace("\\", "/")
            ):
                errors.append("binding.keilProjectFile does not match build.projectFile")

    evidence = data.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("evidence must be an object")
    else:
        channels = evidence.get("channels")
        if not isinstance(channels, list) or not channels:
            errors.append("evidence.channels must be a non-empty list")

    debug = data.get("debug")
    if not isinstance(debug, dict):
        errors.append("debug must be an object")
    else:
        intent = debug.get("defaultIntent")
        if intent not in VALID_INTENTS:
            errors.append(
                f"debug.defaultIntent must be one of {sorted(VALID_INTENTS)}, got {intent!r}"
            )
        if not isinstance(debug.get("allowAutoReset"), bool):
            errors.append("debug.allowAutoReset must be a boolean")
        exit_policy = debug.get("exitPolicy")
        if exit_policy is not None and exit_policy not in VALID_EXIT_POLICIES:
            errors.append(
                f"debug.exitPolicy must be one of {sorted(VALID_EXIT_POLICIES)}, got {exit_policy!r}"
            )
        if not str(debug.get("haltSafetyPolicy", "")).strip():
            errors.append("debug.haltSafetyPolicy must be non-empty")

    return {"errors": errors, "warnings": warnings}


def validate_station_config(data: Any) -> dict[str, list[str]]:
    """Validate station configuration schema without enforcing official probe or serial."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return {"errors": ["station config must be a JSON object"], "warnings": []}

    if data.get("schemaVersion") != 2:
        errors.append(f"schemaVersion must be 2, got {data.get('schemaVersion')!r}")
    if not str(data.get("stationId", "")).strip():
        errors.append("stationId must be a non-empty string")

    probe = data.get("probe")
    if not isinstance(probe, dict):
        errors.append("probe must be an object")
    else:
        provider = probe.get("provider")
        if provider not in VALID_PROVIDERS:
            errors.append(
                f"probe.provider must be one of {sorted(VALID_PROVIDERS)}, got {provider!r}"
            )
        if not str(probe.get("interface", "")).strip():
            errors.append("probe.interface must be non-empty")
        speed = probe.get("speedKHz")
        if not isinstance(speed, int) or isinstance(speed, bool) or speed <= 0:
            errors.append(f"probe.speedKHz must be a positive integer, got {speed!r}")
        selection = probe.get("selection")
        if selection not in VALID_SELECTIONS:
            errors.append(
                f"probe.selection must be one of {sorted(VALID_SELECTIONS)}, got {selection!r}"
            )
        if selection == "serial-number" and not str(probe.get("serialNumber") or "").strip():
            errors.append("probe.serialNumber is required when probe.selection is 'serial-number'")

    uart = data.get("uart")
    if not isinstance(uart, dict):
        errors.append("uart must be an object")
    elif is_placeholder_value(uart.get("port")):
        warnings.append("uart.port is unset or placeholder (expected before bench binding)")

    tools = data.get("tools")
    if not isinstance(tools, dict):
        errors.append("tools must be an object")
    else:
        for tool_key in ("keilPath", "jlinkInstallDir", "gdbPath"):
            val = tools.get(tool_key)
            if val is not None and is_placeholder_value(str(val)):
                warnings.append(f"tools.{tool_key} uses a placeholder path")

    gdb_server = data.get("gdbServer")
    if gdb_server is not None:
        if not isinstance(gdb_server, dict):
            errors.append("gdbServer must be an object when provided")
        else:
            for port_key in ("port", "rttTelnetPort", "swoPort"):
                if port_key in gdb_server and gdb_server[port_key] is not None:
                    port = gdb_server[port_key]
                    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
                        errors.append(f"gdbServer.{port_key} must be an int in 1..65535, got {port!r}")

    preflight = data.get("preflight")
    if not isinstance(preflight, dict):
        errors.append("preflight must be an object")
    else:
        for flag in ("requireOfficialProbe", "requireSerialNumber", "allowUnknownHardwareVersion"):
            if not isinstance(preflight.get(flag), bool):
                errors.append(f"preflight.{flag} must be a boolean")

    return {"errors": errors, "warnings": warnings}


def validate_session_record(data: Any) -> dict[str, list[str]]:
    """Validate ephemeral session evidence record schema."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return {"errors": ["session record must be a JSON object"], "warnings": []}

    for req_str in ("sessionId", "projectId", "stationId"):
        if not str(data.get(req_str, "")).strip():
            errors.append(f"{req_str} must be a non-empty string")

    for req_obj in ("boardBinding", "build", "operations", "final"):
        if not isinstance(data.get(req_obj), dict):
            errors.append(f"{req_obj} must be an object")

    ops = data.get("operations")
    if isinstance(ops, dict):
        intent = ops.get("gdbIntent")
        if intent is not None and intent not in VALID_INTENTS:
            errors.append(f"operations.gdbIntent must be one of {sorted(VALID_INTENTS)}, got {intent!r}")
        if "breakpointsCreated" in ops and not isinstance(ops["breakpointsCreated"], list):
            errors.append("operations.breakpointsCreated must be a list")

    final = data.get("final")
    if isinstance(final, dict):
        policy = final.get("exitPolicyApplied")
        if policy is not None and policy not in VALID_EXIT_POLICIES:
            errors.append(
                f"final.exitPolicyApplied must be one of {sorted(VALID_EXIT_POLICIES)}, got {policy!r}"
            )
        if not isinstance(final.get("probeReleased"), bool):
            errors.append("final.probeReleased must be a boolean")

    return {"errors": errors, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Validate firmware-debug project, station, and session JSON files."
    )
    parser.add_argument("--project", help="Path to target debug config JSON (e.g. debug/targets/<profile>.json or debug/project.json).")
    parser.add_argument("--project-config", help="Alias for --project (target debug config JSON); conflicts with --project are rejected.")
    parser.add_argument("--station", help="Path to station.json or stationId under FIRMWARE_DEBUG_HOME.")
    parser.add_argument("--session", help="Path to session JSON or sessionId under FIRMWARE_DEBUG_HOME.")
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument("--json", action="store_true", help="Emit JSON result.")
    args = parser.parse_args(argv)

    try:
        project_arg = resolve_project_config_arg(args.project, args.project_config)
    except ValueError as exc:
        err_payload = {"valid": False, "status": "ARGUMENT_CONFLICT", "code": "PROJECT_ARG_CONFLICT", "error": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if not any((project_arg, args.station, args.session)):
        parser.error("at least one of --project/--project-config, --station, or --session is required")

    ws_dir = infer_workspace_dir(project_config_path=project_arg)
    targets: list[tuple[str, Path, Any]] = []
    pre_errors: dict[str, dict[str, Any]] = {}
    if project_arg:
        try:
            targets.append(("project", canonicalize_windows_path(project_arg), validate_project_config))
        except ValueError as exc:
            pre_errors["project"] = {"path": str(project_arg), "errors": [str(exc)], "warnings": []}
    if args.station:
        try:
            station_path, _ = resolve_station_path(args.station, args.data_home, workspace_dir=ws_dir)
            targets.append(("station", station_path, validate_station_config))
        except ValueError as exc:
            pre_errors["station"] = {"path": str(args.station), "errors": [str(exc)], "warnings": []}
    if args.session:
        raw_session = Path(args.session)
        try:
            if any(sep in args.session for sep in ("/", "\\")) or raw_session.exists():
                session_path = canonicalize_windows_path(raw_session)
            else:
                session_path, _ = resolve_session_path(args.session, args.data_home, workspace_dir=ws_dir)
            targets.append(("session", session_path, validate_session_record))
        except ValueError as exc:
            pre_errors["session"] = {"path": str(args.session), "errors": [str(exc)], "warnings": []}

    results: dict[str, Any] = dict(pre_errors)
    has_error = bool(pre_errors)
    for kind, path, validator in targets:
        if not path.is_file():
            results[kind] = {
                "path": path.as_posix(),
                "errors": [f"file not found: {path.as_posix()}"],
                "warnings": [],
            }
            has_error = True
            continue
        try:
            loaded = load_json_file(path)
        except Exception as exc:  # pragma: no cover - defensive parse report
            results[kind] = {
                "path": path.as_posix(),
                "errors": [f"invalid JSON: {exc}"],
                "warnings": [],
            }
            has_error = True
            continue
        report = validator(loaded)
        results[kind] = {"path": path.as_posix(), **report}
        if report["errors"]:
            has_error = True

    overall = {"valid": not has_error, "results": results}
    if args.json:
        print(json.dumps(overall, indent=2, ensure_ascii=False))
    else:
        for kind, entry in results.items():
            state = "ERROR" if entry["errors"] else "OK"
            print(f"[{state}] {kind}: {entry['path']}")
            for err in entry["errors"]:
                print(f"  error: {err}")
            for warn in entry["warnings"]:
                print(f"  warning: {warn}")

    return 1 if has_error else 0


if __name__ == "__main__":
    sys.exit(main())
