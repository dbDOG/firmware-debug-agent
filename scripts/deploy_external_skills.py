#!/usr/bin/env python3
"""Deploy and verify zero-copy external-repo Skill links, scripts links, and local env binding."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
AGENT_ROOT = SCRIPT_DIR.parent
SKILLS_SRC_DIR = AGENT_ROOT / "skills"
TARGET_SKILLS: tuple[str, ...] = ("firmware-debug-workflow", "firmware-debug-gdb")
ZHINKGIT_EXCLUDES: tuple[str, ...] = (
    "workflow",
    "jlink",
    "keil",
    "serial",
    "gcc",
    "net",
    "terminal",
)

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from firmware_debug_paths import (  # noqa: E402
    configure_utf8_stdio,
    decode_process_output,
    discover_station_path,
    load_json_file,
    resolve_firmware_debug_home,
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_dir_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junc = getattr(os.path, "isjunction", None)
    return bool(is_junc(path)) if is_junc is not None else False


def _unlink_dir_link(link_path: Path) -> bool:
    if not _is_dir_link(link_path):
        return False
    if link_path.is_symlink():
        link_path.unlink()
    else:
        os.rmdir(link_path)
    return True


def _ensure_dir_link(link_path: Path, target_dir: Path) -> tuple[bool, str]:
    target_resolved = target_dir.resolve(strict=True)
    if link_path.exists() or _is_dir_link(link_path):
        if _is_dir_link(link_path):
            try:
                if link_path.resolve(strict=False) == target_resolved:
                    return True, "already-linked"
            except OSError:
                pass
            _unlink_dir_link(link_path)
        else:
            raise FileExistsError(
                f"Refusing to replace non-link directory at {link_path.as_posix()}; remove manually first"
            )

    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_resolved)],
            capture_output=True,
            text=False,
            check=False,
        )
        if proc.returncode != 0:
            err_msg = decode_process_output(proc.stderr or proc.stdout or b"").strip()
            raise OSError(f"mklink /J failed (rc={proc.returncode}): {err_msg}")
        return True, "junction-created"

    os.symlink(target_resolved, link_path, target_is_directory=True)
    return True, "symlink-created"


def _ensure_hardlink(src_file: Path, dst_file: Path) -> str:
    src_stat = src_file.stat()
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    if dst_file.exists() or dst_file.is_symlink():
        if not dst_file.is_symlink():
            dst_stat = dst_file.stat()
            if (dst_stat.st_dev, dst_stat.st_ino) == (src_stat.st_dev, src_stat.st_ino):
                return "hardlink-intact"
        dst_file.unlink()
    os.link(src_file, dst_file)
    return "hardlink-created"


def _ensure_git_info_exclude(target_repo: Path) -> dict[str, Any]:
    git_dir = target_repo / ".git"
    if not git_dir.is_dir():
        return {"present": False, "updated": False}
    exclude_file = git_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if "/.agents/" in lines or ".agents/" in lines:
        return {"present": True, "updated": False, "path": exclude_file.as_posix()}
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    exclude_file.write_text(f"{existing}{prefix}/.agents/\n", encoding="utf-8")
    return {"present": True, "updated": True, "path": exclude_file.as_posix()}


def _iter_skill_files(skills_src_dir: Path = SKILLS_SRC_DIR) -> list[tuple[str, Path, Path]]:
    items: list[tuple[str, Path, Path]] = []
    for skill_name in TARGET_SKILLS:
        skill_dir = skills_src_dir / skill_name
        if not skill_dir.is_dir():
            raise FileNotFoundError(f"Source Skill directory missing: {skill_dir.as_posix()}")
        for file_path in sorted(skill_dir.rglob("*")):
            if file_path.is_file():
                rel_in_skills = file_path.relative_to(skills_src_dir)
                items.append((skill_name, file_path, rel_in_skills))
    return items


def deploy_external_repo(
    target_repo: Path,
    *,
    firmware_debug_home: str | None = None,
    default_station: str | None = None,
    skills_src_dir: Path = SKILLS_SRC_DIR,
    scripts_src_dir: Path = SCRIPT_DIR,
) -> tuple[int, dict[str, Any]]:
    """Deploy zero-copy hardlinked Skills, scripts dir links, skills.json, and local env config."""
    repo = target_repo.expanduser().resolve(strict=False)
    if not repo.is_dir():
        return 1, {"status": "ERROR", "error": f"Target repo directory not found: {repo.as_posix()}"}

    agents_dir = repo / ".agents"
    skills_dst = agents_dir / "skills"
    agents_dir.mkdir(parents=True, exist_ok=True)

    file_records: dict[str, dict[str, Any]] = {}
    for _skill, src_file, rel_path in _iter_skill_files(skills_src_dir):
        dst_file = skills_dst / rel_path
        action = _ensure_hardlink(src_file, dst_file)
        src_st = src_file.stat()
        dst_st = dst_file.stat()
        key = rel_path.as_posix()
        file_records[key] = {
            "sourceRel": f"skills/{key}",
            "sha256": _sha256_file(src_file),
            "sourceDevice": src_st.st_dev,
            "sourceInode": src_st.st_ino,
            "targetInode": dst_st.st_ino,
            "action": action,
            "linkMethod": "hardlink",
        }

    dir_links: list[dict[str, Any]] = []
    link_targets = [agents_dir / "scripts"] + [skills_dst / name / "scripts" for name in TARGET_SKILLS]
    for link_path in link_targets:
        _ok, mode = _ensure_dir_link(link_path, scripts_src_dir)
        dir_links.append(
            {
                "path": link_path.as_posix(),
                "target": scripts_src_dir.resolve(strict=True).as_posix(),
                "status": mode,
            }
        )

    skills_json_path = agents_dir / "skills.json"
    existing_cfg: dict[str, Any] = {}
    if skills_json_path.is_file():
        loaded = load_json_file(skills_json_path)
        if isinstance(loaded, dict):
            existing_cfg = loaded
    merged_excludes = list(dict.fromkeys([*existing_cfg.get("exclude", []), *ZHINKGIT_EXCLUDES]))
    skills_json_payload = {k: v for k, v in existing_cfg.items() if k != "exclude"}
    skills_json_payload["exclude"] = merged_excludes
    skills_json_path.write_text(json.dumps(skills_json_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    env_path = agents_dir / "firmware-debug-env.json"
    prev_env: dict[str, Any] = {}
    if env_path.is_file():
        loaded_env = load_json_file(env_path)
        if isinstance(loaded_env, dict):
            prev_env = loaded_env

    resolved_home = firmware_debug_home
    if resolved_home is None:
        resolved_home = str(prev_env.get("firmwareDebugHome") or "").strip() or os.environ.get("FIRMWARE_DEBUG_HOME")
    resolved_station = default_station
    if resolved_station is None:
        resolved_station = str(prev_env.get("defaultStation") or "").strip() or os.environ.get(
            "FIRMWARE_DEBUG_STATION"
        )

    env_payload = {
        "schemaVersion": 1,
        "agentRepoRoot": skills_src_dir.parent.resolve(strict=False).as_posix(),
        "scriptsDir": scripts_src_dir.resolve(strict=False).as_posix(),
        "firmwareDebugHome": Path(resolved_home).expanduser().resolve(strict=False).as_posix()
        if resolved_home
        else None,
        "defaultStation": resolved_station or None,
        "skillsManifest": file_records,
    }
    env_path.write_text(json.dumps(env_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    git_exclude = _ensure_git_info_exclude(repo)
    return 0, {
        "status": "DEPLOYED",
        "targetRepo": repo.as_posix(),
        "hardlinkedFilesCount": len(file_records),
        "skillsManifest": file_records,
        "directoryLinks": dir_links,
        "skillsJson": skills_json_path.as_posix(),
        "envFile": env_path.as_posix(),
        "firmwareDebugHome": env_payload["firmwareDebugHome"],
        "defaultStation": env_payload["defaultStation"],
        "gitInfoExclude": git_exclude,
    }


def verify_external_repo(
    target_repo: Path,
    *,
    skills_src_dir: Path = SKILLS_SRC_DIR,
    scripts_src_dir: Path = SCRIPT_DIR,
) -> tuple[int, dict[str, Any]]:
    """Verify hardlink inode binding, SHA256 sync, scripts dir links, and local env resolution."""
    repo = target_repo.expanduser().resolve(strict=False)
    agents_dir = repo / ".agents"
    skills_dst = agents_dir / "skills"
    issues: list[dict[str, str]] = []
    file_checks: list[dict[str, Any]] = []

    env_path = agents_dir / "firmware-debug-env.json"
    env_cfg = load_json_file(env_path) if env_path.is_file() else None
    manifest = env_cfg.get("skillsManifest", {}) if isinstance(env_cfg, dict) else {}

    for _skill, src_file, rel_path in _iter_skill_files(skills_src_dir):
        key = rel_path.as_posix()
        dst_file = skills_dst / rel_path
        src_st = src_file.stat()
        src_sha = _sha256_file(src_file)
        entry: dict[str, Any] = {"file": key, "sourceSha256": src_sha, "sourceInode": src_st.st_ino}

        if not dst_file.is_file():
            issues.append({"code": "MISSING_SKILL_FILE", "file": key, "message": "Deployed file missing"})
            entry["status"] = "MISSING"
            file_checks.append(entry)
            continue

        dst_st = dst_file.stat()
        dst_sha = _sha256_file(dst_file)
        same_inode = (dst_st.st_dev, dst_st.st_ino) == (src_st.st_dev, src_st.st_ino)
        shared_links = src_st.st_nlink >= 2 and dst_st.st_nlink >= 2
        sha_match = dst_sha == src_sha
        recorded_sha = manifest.get(key, {}).get("sha256") if isinstance(manifest.get(key), dict) else None
        manifest_match = (recorded_sha == src_sha) if recorded_sha else True

        entry.update(
            {
                "targetSha256": dst_sha,
                "targetInode": dst_st.st_ino,
                "sameInode": same_inode,
                "sharedLinks": shared_links,
                "sha256Match": sha_match,
                "manifestSha256Match": manifest_match,
            }
        )
        if not sha_match:
            issues.append(
                {
                    "code": "CONTENT_MISMATCH",
                    "file": key,
                    "message": "Deployed Skill SHA256 diverges from source; run deploy to resync",
                }
            )
            entry["status"] = "CONTENT_MISMATCH"
        elif not same_inode or not shared_links:
            issues.append(
                {
                    "code": "HARDLINK_DETACHED",
                    "file": key,
                    "message": (
                        "NTFS/POSIX hardlink inode detached (e.g. atomic save or git checkout replaced source); "
                        "run deploy to re-bind hardlink before editing"
                    ),
                }
            )
            entry["status"] = "HARDLINK_DETACHED"
        elif not manifest_match:
            issues.append(
                {
                    "code": "MANIFEST_STALE",
                    "file": key,
                    "message": "Source Skill updated via hardlink since last deploy; manifest SHA256 stale",
                }
            )
            entry["status"] = "MANIFEST_STALE"
        else:
            entry["status"] = "OK"
        file_checks.append(entry)

    dir_checks: list[dict[str, Any]] = []
    expected_scripts = scripts_src_dir.resolve(strict=True)
    for link_path in [agents_dir / "scripts"] + [skills_dst / name / "scripts" for name in TARGET_SKILLS]:
        linked = _is_dir_link(link_path)
        resolved = link_path.resolve(strict=False) if linked else None
        matches = bool(linked and resolved == expected_scripts)
        dir_checks.append(
            {
                "path": link_path.as_posix(),
                "isDirLink": linked,
                "resolvedTarget": resolved.as_posix() if resolved else None,
                "matchesExpected": matches,
            }
        )
        if not matches:
            issues.append(
                {
                    "code": "MISSING_OR_BROKEN_SCRIPTS_LINK",
                    "file": link_path.as_posix(),
                    "message": "scripts directory link missing or does not point to canonical scripts/",
                }
            )

    skills_json_path = agents_dir / "skills.json"
    if not skills_json_path.is_file():
        issues.append({"code": "MISSING_SKILLS_JSON", "file": ".agents/skills.json", "message": "Missing skills.json"})
    else:
        cfg = load_json_file(skills_json_path)
        excludes = set(cfg.get("exclude", [])) if isinstance(cfg, dict) else set()
        missing_ex = [name for name in ZHINKGIT_EXCLUDES if name not in excludes]
        if missing_ex:
            issues.append(
                {
                    "code": "INCOMPLETE_EXCLUDE",
                    "file": ".agents/skills.json",
                    "message": f"Missing zhinkgit excludes: {missing_ex}",
                }
            )

    data_home, home_source = resolve_firmware_debug_home(env={}, workspace_dir=repo)
    station_ok = False
    station_path_str: str | None = None
    station_source: str | None = None
    try:
        st_path, st_src = discover_station_path(env={}, workspace_dir=repo)
        station_path_str = st_path.as_posix()
        station_source = st_src
        station_ok = st_path.is_file()
        if not station_ok:
            issues.append(
                {
                    "code": "STATION_CONFIG_NOT_FOUND",
                    "file": station_path_str,
                    "message": "Resolved station JSON path does not exist on disk",
                }
            )
    except (FileNotFoundError, ValueError) as exc:
        issues.append({"code": "STATION_UNRESOLVED", "file": ".agents/firmware-debug-env.json", "message": str(exc)})

    if home_source != "local-env" or not data_home.is_dir():
        issues.append(
            {
                "code": "LOCAL_ENV_MISSING_OR_INVALID",
                "file": ".agents/firmware-debug-env.json",
                "message": f"firmwareDebugHome not resolved cleanly via local-env (source={home_source})",
            }
        )

    status = "OK" if not issues else "SYNC_NEEDED"
    return (0 if status == "OK" else 1), {
        "status": status,
        "targetRepo": repo.as_posix(),
        "issues": issues,
        "hardlinkChecks": file_checks,
        "directoryLinks": dir_checks,
        "envResolution": {
            "envFilePresent": env_path.is_file(),
            "dataHome": data_home.as_posix(),
            "dataHomeSource": home_source,
            "stationPath": station_path_str,
            "stationSource": station_source,
            "stationExists": station_ok,
        },
    }


def detach_external_repo(target_repo: Path) -> tuple[int, dict[str, Any]]:
    """Safely detach legacy hardlinks and directory Junctions without touching project configs or firmware code."""
    repo = target_repo.expanduser().resolve(strict=False)
    if not repo.is_dir():
        return 1, {"status": "ERROR", "error": f"Target repo directory not found: {repo.as_posix()}"}

    agents_dir = repo / ".agents"
    skills_dst = agents_dir / "skills"
    removed_dir_links: list[str] = []
    removed_skill_files: list[str] = []

    if agents_dir.is_dir():
        for link_path in [agents_dir / "scripts"] + [skills_dst / name / "scripts" for name in TARGET_SKILLS]:
            if _unlink_dir_link(link_path):
                removed_dir_links.append(link_path.as_posix())

        for name in TARGET_SKILLS:
            skill_dir = skills_dst / name
            if not os.path.lexists(skill_dir):
                continue
            if _unlink_dir_link(skill_dir):
                removed_dir_links.append(skill_dir.as_posix())
                continue
            if skill_dir.is_dir():
                for cur_root, dirs, files in os.walk(skill_dir, topdown=False, followlinks=False):
                    cur_p = Path(cur_root)
                    for fname in sorted(files):
                        fpath = cur_p / fname
                        if os.path.lexists(fpath):
                            fpath.unlink()
                            removed_skill_files.append(fpath.as_posix())
                    for dname in sorted(dirs):
                        dpath = cur_p / dname
                        if _unlink_dir_link(dpath):
                            removed_dir_links.append(dpath.as_posix())
                        elif dpath.is_dir() and not any(dpath.iterdir()):
                            dpath.rmdir()
                if skill_dir.is_dir() and not any(skill_dir.iterdir()):
                    skill_dir.rmdir()

        if skills_dst.is_dir() and not _is_dir_link(skills_dst) and not any(skills_dst.iterdir()):
            skills_dst.rmdir()

    env_path = agents_dir / "firmware-debug-env.json"
    env_updated = False
    if env_path.is_file():
        loaded_env = load_json_file(env_path)
        if isinstance(loaded_env, dict):
            cleaned_env = {
                "schemaVersion": int(loaded_env.get("schemaVersion") or 1),
                "deploymentMode": "global-user-skills",
                "firmwareDebugHome": loaded_env.get("firmwareDebugHome"),
                "defaultStation": loaded_env.get("defaultStation"),
            }
            env_path.write_text(json.dumps(cleaned_env, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            env_updated = True

    skills_json_preserved = (agents_dir / "skills.json").is_file()
    return 0, {
        "status": "DETACHED",
        "targetRepo": repo.as_posix(),
        "removedDirectoryLinks": removed_dir_links,
        "removedSkillFiles": removed_skill_files,
        "envFilePreservedAndUpdated": env_updated,
        "skillsJsonPreserved": skills_json_preserved,
    }


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Deploy, verify, or safely detach legacy external-repo Skill links and local env binding."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_deploy = sub.add_parser("deploy", help="Deploy or resync hardlinked Skills, scripts link, and local env JSON.")
    p_deploy.add_argument("--target", required=True, help="Target firmware repository root.")
    p_deploy.add_argument("--data-home", help="Explicit FIRMWARE_DEBUG_HOME to record in .agents/firmware-debug-env.json.")
    p_deploy.add_argument("--station", help="Default stationId or path to record in .agents/firmware-debug-env.json.")
    p_deploy.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    p_verify = sub.add_parser("verify", help="Verify external deployment hardlink inode binding, SHA256, and scripts link.")
    p_verify.add_argument("--target", required=True, help="Target firmware repository root.")
    p_verify.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    p_detach = sub.add_parser("detach", help="Safely remove legacy hardlinked Skills and Junctions while keeping configs.")
    p_detach.add_argument("--target", required=True, help="Target firmware repository root.")
    p_detach.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    args = parser.parse_args(argv)
    if args.command == "deploy":
        code, rep = deploy_external_repo(
            Path(args.target),
            firmware_debug_home=args.data_home,
            default_station=args.station,
        )
    elif args.command == "verify":
        code, rep = verify_external_repo(Path(args.target))
    else:
        code, rep = detach_external_repo(Path(args.target))

    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"External Skill {args.command}: {rep['status']} ({rep.get('targetRepo')})")
        for issue in rep.get("issues", []):
            print(f"  [{issue['code']}] {issue['file']}: {issue['message']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
