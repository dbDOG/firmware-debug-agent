#!/usr/bin/env python3
"""Resolve FIRMWARE_DEBUG_HOME and workspace-independent data paths."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

AGENT_ROOT: Path = Path(__file__).resolve().parent.parent
DATA_SUBDIRS: tuple[str, ...] = ("stations", "sessions", "logs", "tmp")
LOCAL_ENV_REL_PATH: Path = Path(".agents") / "firmware-debug-env.json"
DISALLOWED_ID_CHARS: frozenset[str] = frozenset('/\\:*?"<>|\x00')
WIN_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def is_reparse_point(path: Path) -> bool:
    """Return True if path is a symlink, Windows NTFS Junction, or other reparse point."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if is_junc is not None and is_junc(path):
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attrs & reparse_flag)
    except OSError:
        return False


def _validate_raw_path_text(raw_path: str | Path) -> str:
    text = str(raw_path).strip()
    if not text:
        raise ValueError("INVALID_PATH: path must not be empty")
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise ValueError("INVALID_PATH: path contains control characters")
    # Reject UNC network paths and raw Win32 device namespace prefixes
    if text.startswith(("\\\\", "//")):
        raise ValueError(f"UNC_PATH_REJECTED: UNC/device path is not permitted: {text!r}")
    return text


def canonicalize_windows_path(raw_path: str | Path) -> Path:
    """Canonicalize path resolving existing NTFS Junctions/Symlinks, 8.3 short names, and '..' safely."""
    text = _validate_raw_path_text(raw_path)
    expanded = os.path.expanduser(text)
    abs_norm = Path(os.path.abspath(os.path.normpath(expanded)))
    existing = abs_norm
    tail_parts: list[str] = []
    while True:
        try:
            if os.path.lexists(existing):
                break
        except OSError:
            break
        parent = existing.parent
        if parent == existing:
            break
        tail_parts.append(existing.name)
        existing = parent

    real_base = Path(os.path.realpath(str(existing)))
    for part in reversed(tail_parts):
        real_base = real_base / part
    return Path(os.path.normpath(str(real_base)))


def lexical_abs_path(raw_path: str | Path) -> Path:
    """Normalize '.', '..', and slashes without resolving intermediate reparse points."""
    text = _validate_raw_path_text(raw_path)
    expanded = os.path.expanduser(text)
    return Path(os.path.abspath(os.path.normpath(expanded)))


def path_key(path: str | Path) -> str:
    """Return case-normalized canonical path string for Windows-safe comparison."""
    return os.path.normcase(os.path.normpath(str(canonicalize_windows_path(path))))


def lexical_path_key(path: str | Path) -> str:
    """Return case-normalized lexical path string without dereferencing reparse points."""
    return os.path.normcase(os.path.normpath(str(lexical_abs_path(path))))


def is_within_root(target: str | Path, root: str | Path, *, lexical: bool = False) -> bool:
    """Check containment using os.path.commonpath on case-normalized paths (never string prefix)."""
    try:
        key_fn = lexical_path_key if lexical else path_key
        t_key = key_fn(target)
        r_key = key_fn(root)
        return os.path.commonpath([t_key, r_key]) == r_key
    except ValueError:
        return False


def inspect_reparse_chain(raw_path: str | Path, *, stop_at: str | Path | None = None) -> dict[str, Any]:
    """Inspect existing path hierarchy (optionally within stop_at) for symlinks, Junctions, and hardlinks."""
    lex = lexical_abs_path(raw_path)
    stop_key = lexical_path_key(stop_at) if stop_at is not None else None
    nodes: list[str] = []
    cur = lex
    while True:
        cur_key = os.path.normcase(os.path.normpath(str(cur)))
        if os.path.lexists(cur) and is_reparse_point(cur):
            nodes.append(cur.as_posix())
        if stop_key is not None and cur_key == stop_key:
            break
        parent = cur.parent
        if parent == cur:
            break
        if stop_key is not None:
            try:
                if os.path.commonpath([cur_key, stop_key]) != stop_key:
                    break
            except ValueError:
                break
        cur = parent

    nlink = 1
    try:
        if os.path.lexists(lex) and lex.is_file():
            nlink = os.lstat(lex).st_nlink
    except OSError:
        nlink = 1

    return {
        "hasReparsePoint": bool(nodes),
        "reparseNodes": list(reversed(nodes)),
        "hasMultiHardlink": nlink > 1,
        "nlink": nlink,
    }


def _file_shares_inode_with_root(candidate: Path, target_root: Path) -> bool:
    """Return True if candidate is an existing file sharing (st_dev, st_ino) with any file under target_root."""
    try:
        if not candidate.is_file() or not target_root.is_dir():
            return False
        cand_st = os.lstat(candidate)
        if cand_st.st_nlink <= 1:
            return False
        cand_id = (cand_st.st_dev, cand_st.st_ino)
    except OSError:
        return False

    for sub_name in ("skills", "scripts", "config", "docs", "tests"):
        sub_dir = target_root / sub_name
        if not sub_dir.is_dir():
            continue
        for root_dir, _dirs, files in os.walk(sub_dir):
            for fname in files:
                try:
                    st = os.lstat(Path(root_dir) / fname)
                    if (st.st_dev, st.st_ino) == cand_id:
                        return True
                except OSError:
                    continue
    return False


def validate_safe_identifier(value: str, label: str = "sessionId") -> str:
    """Validate an identifier (supports spaces and Unicode/Chinese) while rejecting path traversal."""
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError(f"INVALID_IDENTIFIER: {label} must not be empty")
    if len(cleaned) > 128:
        raise ValueError(f"INVALID_IDENTIFIER: {label} exceeds 128 characters")
    if any(ch in DISALLOWED_ID_CHARS or ord(ch) < 32 for ch in cleaned) or ".." in cleaned:
        raise ValueError(f"PATH_TRAVERSAL_REJECTED: {label} contains disallowed path characters: {cleaned!r}")
    if cleaned.startswith(".") or cleaned.endswith("."):
        raise ValueError(f"PATH_TRAVERSAL_REJECTED: {label} must not start or end with '.': {cleaned!r}")
    return cleaned


def check_confined_path(
    raw_path: str | Path,
    allowed_roots: Sequence[str | Path],
    *,
    workspace_root: str | Path | None = None,
    reject_reparse_in_workspace: bool = True,
    agent_root: str | Path | None = AGENT_ROOT,
    deny_agent_write: bool = False,
) -> dict[str, Any]:
    """Validate a path against boundary roots, reparse/Junction escape, '..', UNC, and tool-repo writes."""
    try:
        lex = lexical_abs_path(raw_path)
        canon = canonicalize_windows_path(raw_path)
    except ValueError as exc:
        msg = str(exc)
        code = msg.split(":", 1)[0] if ":" in msg else "INVALID_PATH"
        return {"ok": False, "code": code, "error": msg, "canonicalPath": None, "reparse": None}

    resolved_agent = canonicalize_windows_path(agent_root) if agent_root is not None else None
    stop_anchor = workspace_root if workspace_root is not None else None
    reparse = inspect_reparse_chain(lex, stop_at=stop_anchor)

    if deny_agent_write and resolved_agent is not None:
        if is_within_root(canon, resolved_agent) or is_within_root(lex, resolved_agent):
            return {
                "ok": False,
                "code": "AGENT_REPO_WRITE_BLOCKED",
                "error": f"Refusing write targeting firmware-debug-agent repository: {canon.as_posix()}",
                "canonicalPath": canon.as_posix(),
                "lexicalPath": lex.as_posix(),
                "reparse": reparse,
            }
        if _file_shares_inode_with_root(lex, resolved_agent):
            return {
                "ok": False,
                "code": "AGENT_REPO_WRITE_BLOCKED",
                "error": (
                    f"Refusing write to hardlinked file shared with firmware-debug-agent: {lex.as_posix()}"
                ),
                "canonicalPath": canon.as_posix(),
                "lexicalPath": lex.as_posix(),
                "reparse": reparse,
            }

    if reject_reparse_in_workspace and reparse["hasReparsePoint"]:
        return {
            "ok": False,
            "code": "REPARSE_ESCAPE_BLOCKED",
            "error": (
                f"Path traverses symlink/NTFS Junction/reparse point {reparse['reparseNodes']}: "
                f"{lex.as_posix()} -> {canon.as_posix()}"
            ),
            "canonicalPath": canon.as_posix(),
            "lexicalPath": lex.as_posix(),
            "reparse": reparse,
        }

    lex_ok = any(is_within_root(lex, root, lexical=True) for root in allowed_roots)
    canon_ok = any(is_within_root(canon, root, lexical=False) for root in allowed_roots)
    if not (lex_ok and canon_ok):
        roots_text = [canonicalize_windows_path(r).as_posix() for r in allowed_roots]
        return {
            "ok": False,
            "code": "PATH_OUTSIDE_BOUNDARY",
            "error": (
                f"Path {canon.as_posix()} (lexical {lex.as_posix()}) escapes allowed roots {roots_text}"
            ),
            "canonicalPath": canon.as_posix(),
            "lexicalPath": lex.as_posix(),
            "reparse": reparse,
        }

    return {
        "ok": True,
        "code": "OK",
        "error": None,
        "canonicalPath": canon.as_posix(),
        "lexicalPath": lex.as_posix(),
        "reparse": reparse,
    }


def detect_target_profiles(workspace_dir: str | Path) -> list[Path]:
    """List debug/targets/*.json profiles safely inside workspace_dir without following escaping junctions."""
    ws = canonicalize_windows_path(workspace_dir)
    targets_dir = ws / "debug" / "targets"
    if not targets_dir.is_dir() or is_reparse_point(targets_dir):
        return []
    found: list[Path] = []
    for item in sorted(targets_dir.glob("*.json")):
        if not item.is_file() or is_reparse_point(item):
            continue
        chk = check_confined_path(item, [ws], workspace_root=ws, reject_reparse_in_workspace=True)
        if chk["ok"]:
            found.append(canonicalize_windows_path(item))
    return found


def find_local_env_file(start_dir: str | Path | None = None, *, stop_root: str | Path | None = None) -> Path | None:
    """Walk upward inside repo/stop_root looking for .agents/firmware-debug-env.json without escaping repo bounds."""
    base = Path.cwd() if start_dir is None else Path(start_dir).expanduser()
    try:
        current = canonicalize_windows_path(base)
    except ValueError:
        return None
    if current.is_file():
        current = current.parent

    stop_key = path_key(stop_root) if stop_root is not None else None
    for directory in (current, *current.parents):
        dir_key = path_key(directory)
        candidate = directory / LOCAL_ENV_REL_PATH
        if candidate.is_file():
            chk = check_confined_path(
                candidate,
                [directory],
                workspace_root=directory,
                reject_reparse_in_workspace=True,
                deny_agent_write=False,
            )
            if chk["ok"]:
                return Path(chk["canonicalPath"])
        if stop_key is not None and dir_key == stop_key:
            break
        # Do not walk past an enclosing git repository boundary into unrelated parent directories
        if stop_key is None and (directory / ".git").exists():
            break
    return None


def load_local_env_config(start_dir: str | Path | None = None) -> tuple[dict[str, object] | None, Path | None]:
    """Load workspace-local .agents/firmware-debug-env.json if present and valid."""
    env_file = find_local_env_file(start_dir)
    if env_file is None:
        return None, None
    try:
        data = load_json_file(env_file)
    except (OSError, json.JSONDecodeError):
        return None, env_file
    return (data if isinstance(data, dict) else None), env_file


def infer_workspace_dir(
    workspace: str | Path | None = None,
    project_config_path: str | Path | None = None,
    artifact_path: str | Path | None = None,
) -> Path | None:
    """Infer target workspace root from explicit workspace, bound profile JSON, or enclosing .agents env file."""
    if workspace is not None and str(workspace).strip():
        try:
            return canonicalize_windows_path(workspace)
        except ValueError:
            return None

    if project_config_path is not None and str(project_config_path).strip():
        try:
            cfg_path = canonicalize_windows_path(project_config_path)
            if cfg_path.is_file():
                loaded = load_json_file(cfg_path)
                if isinstance(loaded, dict):
                    binding = loaded.get("binding") if isinstance(loaded.get("binding"), dict) else {}
                    raw_ws = str(binding.get("workspaceRoot") or "").strip()
                    if raw_ws and not is_placeholder_value(raw_ws):
                        return canonicalize_windows_path(raw_ws)
            if cfg_path.parent.name == "targets" and cfg_path.parent.parent.name == "debug":
                return cfg_path.parent.parent.parent
            if cfg_path.parent.name == "debug":
                return cfg_path.parent.parent
            env_found = find_local_env_file(cfg_path.parent)
            if env_found is not None:
                return env_found.parent.parent
        except (ValueError, OSError, json.JSONDecodeError):
            return None

    if artifact_path is not None and str(artifact_path).strip():
        try:
            art_path = canonicalize_windows_path(artifact_path)
            start = art_path if art_path.is_dir() else art_path.parent
            env_found = find_local_env_file(start)
            if env_found is not None:
                return env_found.parent.parent
        except (ValueError, OSError):
            return None

    return None


def infer_project_workspace_root(
    proj_resolved: Path,
    project_cfg: Mapping[str, Any],
    explicit_ws: str | Path | None = None,
) -> Path:
    """Resolve workspace root from explicit arg, project binding.workspaceRoot, or config path shape."""
    if explicit_ws is not None:
        return canonicalize_windows_path(explicit_ws)
    binding = project_cfg.get("binding") if isinstance(project_cfg.get("binding"), dict) else {}
    raw_ws = str(binding.get("workspaceRoot") or "").strip()
    if raw_ws and not is_placeholder_value(raw_ws):
        return canonicalize_windows_path(raw_ws)
    if proj_resolved.parent.name == "targets" and proj_resolved.parent.parent.name == "debug":
        return proj_resolved.parent.parent.parent
    if proj_resolved.parent.name == "debug":
        return proj_resolved.parent.parent
    return proj_resolved.parent


def resolve_firmware_debug_home(
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: str | Path | None = None,
    workspace_dir: str | Path | None = None,
) -> tuple[Path, str]:
    """Resolve FIRMWARE_DEBUG_HOME with priority: explicit > env > local-env > user default."""
    if explicit_dir is not None and str(explicit_dir).strip():
        candidate = Path(str(explicit_dir).strip()).expanduser()
        return candidate.resolve(strict=False), "explicit"

    env_map = os.environ if env is None else env
    env_val = env_map.get("FIRMWARE_DEBUG_HOME", "").strip()
    if env_val:
        candidate = Path(env_val).expanduser()
        return candidate.resolve(strict=False), "env"

    if home_dir is None or workspace_dir is not None:
        local_cfg, local_path = load_local_env_config(workspace_dir)
        raw_home = str((local_cfg or {}).get("firmwareDebugHome") or "").strip()
        if raw_home and not is_placeholder_value(raw_home):
            cand = Path(raw_home).expanduser()
            if not cand.is_absolute() and local_path is not None:
                cand = local_path.parent.parent / cand
            return cand.resolve(strict=False), "local-env"

    base_home = Path.home() if home_dir is None else Path(home_dir).expanduser()
    return (base_home / ".firmware-debug").resolve(strict=False), "default"


def get_data_layout(data_home: Path, create: bool = False) -> dict[str, Path]:
    """Return canonical data directory layout and optionally create subdirectories."""
    layout = {"root": data_home}
    for name in DATA_SUBDIRS:
        layout[name] = data_home / name
    if create:
        for path in layout.values():
            path.mkdir(parents=True, exist_ok=True)
    return layout


def resolve_station_path(
    station_ref: str,
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: str | Path | None = None,
    workspace_dir: str | Path | None = None,
) -> tuple[Path, str]:
    """Resolve a station config path from a file path or a validated stationId."""
    data_home, source = resolve_firmware_debug_home(explicit_dir, env, home_dir, workspace_dir)
    ref = station_ref.strip()
    ref_path = Path(ref).expanduser()
    if ref_path.suffix.lower() == ".json" or any(sep in ref for sep in ("/", "\\")):
        return canonicalize_windows_path(ref_path), "path"
    safe_id = validate_safe_identifier(ref, label="stationId")
    stations_dir = canonicalize_windows_path(data_home / "stations")
    candidate = stations_dir / f"{safe_id}.json"
    chk = check_confined_path(candidate, [stations_dir], workspace_root=data_home, reject_reparse_in_workspace=True)
    if not chk["ok"]:
        raise ValueError(f"{chk['code']}: {chk['error']}")
    return Path(chk["canonicalPath"]), source


def discover_station_path(
    station_ref: str | None = None,
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: str | Path | None = None,
    workspace_dir: str | Path | None = None,
) -> tuple[Path, str]:
    """Resolve station path from arg, env, local-env config, or unique station file."""
    if station_ref is not None and station_ref.strip():
        return resolve_station_path(station_ref, explicit_dir, env, home_dir, workspace_dir)

    env_map = os.environ if env is None else env
    env_station = env_map.get("FIRMWARE_DEBUG_STATION", "").strip()
    if env_station:
        path, _ = resolve_station_path(env_station, explicit_dir, env, home_dir, workspace_dir)
        return path, "env:FIRMWARE_DEBUG_STATION"

    if home_dir is None or workspace_dir is not None:
        local_cfg, _ = load_local_env_config(workspace_dir)
        local_station = str((local_cfg or {}).get("defaultStation") or "").strip()
        if local_station and not is_placeholder_value(local_station):
            path, _ = resolve_station_path(local_station, explicit_dir, env, home_dir, workspace_dir)
            return path, "local-env:defaultStation"

    data_home, _ = resolve_firmware_debug_home(explicit_dir, env, home_dir, workspace_dir)
    stations_dir = data_home / "stations"
    candidates = sorted(stations_dir.glob("*.json")) if stations_dir.is_dir() else []
    if len(candidates) == 1:
        return candidates[0].resolve(strict=False), "unique-station"
    if len(candidates) > 1:
        names = ", ".join(p.name for p in candidates)
        raise ValueError(
            f"AMBIGUOUS_STATION: multiple station configs found in {stations_dir.as_posix()}: {names}"
        )
    raise FileNotFoundError(
        f"MISSING_STATION_CONFIG: no station config found under {stations_dir.as_posix()}"
    )


def configure_utf8_stdio() -> None:
    """Reconfigure stdio streams to UTF-8 so non-ASCII Windows paths serialize safely."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def resolve_session_path(
    session_id: str,
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: str | Path | None = None,
    workspace_dir: str | Path | None = None,
) -> tuple[Path, str]:
    """Resolve a strictly confined session record JSON path under FIRMWARE_DEBUG_HOME/sessions."""
    data_home, source = resolve_firmware_debug_home(explicit_dir, env, home_dir, workspace_dir)
    safe_id = validate_safe_identifier(session_id, label="sessionId")
    filename = safe_id if safe_id.lower().endswith(".json") else f"{safe_id}.json"
    sessions_dir = canonicalize_windows_path(data_home / "sessions")
    candidate = sessions_dir / filename
    chk = check_confined_path(
        candidate,
        [sessions_dir],
        workspace_root=data_home,
        reject_reparse_in_workspace=True,
        deny_agent_write=True,
    )
    if not chk["ok"]:
        raise ValueError(f"{chk['code']}: {chk['error']}")
    return Path(chk["canonicalPath"]), source


def is_placeholder_value(value: str | None) -> bool:
    """Return True if a configured path or value still contains template placeholders."""
    if value is None:
        return True
    text = value.strip()
    if not text:
        return True
    upper = text.upper()
    return (
        ("<" in text and ">" in text)
        or "YOUR_MCU" in upper
        or "COM_UNSET" in upper
    )


def decode_process_output(raw: bytes | str) -> str:
    """Decode subprocess/log bytes cleanly across UTF-8, BOM UTF-16, and GBK/CP936 mixed output."""
    if isinstance(raw, str):
        return raw
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    lines_out: list[str] = []
    for chunk in raw.splitlines(keepends=True):
        decoded = None
        for enc in ("utf-8", "gbk", "cp1252"):
            try:
                decoded = chunk.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        lines_out.append(decoded if decoded is not None else chunk.decode("utf-8", errors="replace"))
    return "".join(lines_out)


def resolve_project_config_arg(
    project_arg: str | None,
    project_config_arg: str | None,
) -> str | None:
    """Resolve unified --project / --project-config target JSON arguments and reject conflicts."""
    p1 = project_arg.strip() if isinstance(project_arg, str) and project_arg.strip() else None
    p2 = project_config_arg.strip() if isinstance(project_config_arg, str) and project_config_arg.strip() else None
    if p1 and p2:
        k1 = path_key(Path(p1).expanduser().resolve(strict=False))
        k2 = path_key(Path(p2).expanduser().resolve(strict=False))
        if k1 != k2:
            raise ValueError(
                f"PROJECT_ARG_CONFLICT: conflicting values passed for --project ({p1!r}) "
                f"and --project-config ({p2!r}); pass only one or ensure both refer to the same target config JSON."
            )
        return p1
    return p1 or p2


def load_json_file(path: Path) -> object:
    """Read and parse a UTF-8 JSON file cleanly."""
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Resolve FIRMWARE_DEBUG_HOME and inspect subdirectory layout."
    )
    parser.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME override.")
    parser.add_argument("--workspace", help="Optional workspace root to inspect .agents/firmware-debug-env.json.")
    parser.add_argument(
        "--ensure-dirs",
        action="store_true",
        help="Create stations, sessions, logs, and tmp directories if missing.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)

    data_home, source = resolve_firmware_debug_home(args.data_home, workspace_dir=args.workspace)
    local_cfg, local_file = load_local_env_config(args.workspace)
    layout = get_data_layout(data_home, create=args.ensure_dirs)
    payload = {
        "source": source,
        "dataHome": data_home.as_posix(),
        "localEnvFile": local_file.as_posix() if local_file else None,
        "scriptsDir": (local_cfg or {}).get("scriptsDir"),
        "defaultStation": (local_cfg or {}).get("defaultStation"),
        "directories": {key: val.as_posix() for key, val in layout.items() if key != "root"},
        "created": args.ensure_dirs,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"FIRMWARE_DEBUG_HOME ({source}): {payload['dataHome']}")
        for key, val in payload["directories"].items():
            print(f"  {key}: {val}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
