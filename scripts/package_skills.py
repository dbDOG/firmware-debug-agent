#!/usr/bin/env python3
"""Self-contained ordinary-file Skill packager, installer, verifier, and protected updater."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from firmware_debug_paths import (  # noqa: E402
    configure_utf8_stdio,
    is_reparse_point,
    load_json_file,
)

REPO_ROOT: Path = SCRIPT_DIR.parent
MANIFEST_FILENAME = ".skill-manifest.json"
DEFAULT_VERSION = "1.0.0"

SKILL_SPECS: dict[str, dict[str, Any]] = {
    "firmware-debug-workflow": {
        "role": "综合固件故障排查、证据寿命路由、最小安全修改与 Build -> Flash -> Verify 闭环调试 Skill。",
        "peer": "firmware-debug-gdb",
        "scripts": (
            "firmware_debug_paths.py",
            "validate_configs.py",
            "check_station.py",
            "init_environment.py",
            "check_symbols.py",
            "discover_project.py",
            "keil_build.py",
            "check_flash_image.py",
            "session_record.py",
            "check_dependencies.py",
        ),
        "configs": (
            "project.example.json",
            "station.example.json",
            "session-record.example.json",
            "dependencies.json",
        ),
        "contracts": (
            "jlink_mcp_tools_fork_v0_8_0.json",
            "jlink_mcp_tools_v0_8_0.json",
            "serial_agent_mcp_tools.json",
        ),
        "externalDependencies": [
            {
                "name": "Python",
                "required": True,
                "location": "本机 PATH（不随 Skill 打包）",
                "notes": "建议 Python 3.10+，用于运行随包携带的 scripts/*.py 检查与会话锁脚本。",
            },
            {
                "name": "Serial Agent MCP",
                "required": True,
                "location": "外部 MCP 注册（@ranceowo/serial-agent-mcp + IDE Bridge）",
                "notes": "独立上游 MCP，负责 UART 串口日志与已支持场景的 Keil 编译/烧录。",
            },
            {
                "name": "J-Link MCP",
                "required": True,
                "location": "外部 MCP 注册（v0.8.0+）",
                "notes": "独立上游 MCP，负责 SWD/GDB、RTT、外设读取、SVD 解码与 Flash 工具。",
            },
            {
                "name": "SEGGER J-Link 软件包",
                "required": True,
                "location": "宿主机原安装目录，通过工位配置 tools.jlinkInstallDir 声明",
                "notes": "大型二进制与驱动保留原位，不打包进 Skill。",
            },
            {
                "name": "Keil MDK (µVision / UV4.exe)",
                "required": False,
                "location": "宿主机原安装目录，通过工位配置 tools.keilPath 声明",
                "notes": "严格可选（MDK 5 官方命令行程序名即 UV4.exe，无需安装旧版 Keil 4）；仅在编译/烧录 Keil 工程时需要，缺失不影响已有 ELF/AXF/BIN/HEX 的 J-Link 调试与烧录。",
            },
            {
                "name": "ARM GNU Toolchain GDB (arm-none-eabi-gdb / gdb-multiarch)",
                "required": False,
                "location": "宿主机原安装目录或 PATH，通过工位配置 tools.gdbPath 声明",
                "notes": "用于符号 DWARF 行号与源码可信校验；缺失时 check_symbols.py 返回 MISSING_GDB。",
            },
        ],
    },
    "firmware-debug-gdb": {
        "role": "源码级 GDB 在线调试 Skill，支持 Probe Test / Preserve Attach / Launch 三意图与五步安全退出协议。",
        "peer": "firmware-debug-workflow",
        "scripts": (
            "firmware_debug_paths.py",
            "validate_configs.py",
            "check_station.py",
            "init_environment.py",
            "check_symbols.py",
            "session_record.py",
            "check_dependencies.py",
        ),
        "configs": (
            "project.example.json",
            "station.example.json",
            "session-record.example.json",
            "dependencies.json",
        ),
        "contracts": (
            "jlink_mcp_tools_fork_v0_8_0.json",
            "jlink_mcp_tools_v0_8_0.json",
            "serial_agent_mcp_tools.json",
        ),
        "externalDependencies": [
            {
                "name": "Python",
                "required": True,
                "location": "本机 PATH（不随 Skill 打包）",
                "notes": "建议 Python 3.10+，用于运行随包携带的预检与符号门禁脚本。",
            },
            {
                "name": "J-Link MCP",
                "required": True,
                "location": "外部 MCP 注册（v0.8.0+）",
                "notes": "独立上游 MCP，负责 GDB Server、gdb_connect、断点/单步、SVD 与现场诊断。",
            },
            {
                "name": "Serial Agent MCP",
                "required": False,
                "location": "外部 MCP 注册（独立同级上游 MCP）",
                "notes": "本 Skill 不主动发起完整编译烧录闭环；如涉及综合故障定位可交由 firmware-debug-workflow。",
            },
            {
                "name": "SEGGER J-Link 软件包",
                "required": True,
                "location": "宿主机原安装目录，通过工位配置 tools.jlinkInstallDir 声明",
                "notes": "大型二进制与驱动保留原位，不打包进 Skill。",
            },
            {
                "name": "ARM GNU Toolchain GDB (arm-none-eabi-gdb / gdb-multiarch)",
                "required": True,
                "location": "宿主机原安装目录或 PATH，通过工位配置 tools.gdbPath 声明",
                "notes": "Preserve Attach / Launch 源码调试必选；缺失时 check_symbols.py 明确返回 MISSING_GDB。",
            },
        ],
    },
}


def default_install_root(home_dir: Path | None = None) -> Path:
    """Return the user-level global .agents/skills root dynamically without hardcoded paths."""
    base = Path.home() if home_dir is None else Path(home_dir).expanduser()
    return base.resolve(strict=False) / ".agents" / "skills"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _detect_source_commit(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return "unknown"
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            rev = proc.stdout.strip()
            if rev:
                return rev
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _write_ordinary_bytes(dst: Path, content: bytes) -> None:
    """Write an ordinary file with an isolated inode (st_nlink == 1)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(dst):
        if dst.is_dir() and not is_reparse_point(dst):
            raise IsADirectoryError(f"Destination path is a directory: {dst.as_posix()}")
        dst.unlink()
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-pkg-", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _copy_ordinary_file(src: Path, dst: Path) -> None:
    _write_ordinary_bytes(dst, src.read_bytes())


def _safe_remove_tree_ordinary_only(path: Path) -> None:
    """Remove an ordinary directory tree, explicitly refusing to recurse into reparse points."""
    if not os.path.lexists(path):
        return
    if is_reparse_point(path):
        raise ValueError(f"REPARSE_TARGET_EXISTS: Refusing recursive delete on symlink/Junction: {path.as_posix()}")
    if not path.is_dir():
        path.unlink()
        return
    for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
        root_p = Path(root)
        for fname in files:
            fpath = root_p / fname
            if is_reparse_point(fpath):
                raise ValueError(f"REPARSE_TARGET_EXISTS: Refusing delete of linked file: {fpath.as_posix()}")
            fpath.unlink()
        for dname in dirs:
            dpath = root_p / dname
            if is_reparse_point(dpath):
                raise ValueError(f"REPARSE_TARGET_EXISTS: Refusing delete through Junction: {dpath.as_posix()}")
            dpath.rmdir()
    path.rmdir()


def _select_skill_names(skill: str | None) -> list[str]:
    if not skill or skill == "all":
        return list(SKILL_SPECS.keys())
    if skill not in SKILL_SPECS:
        raise ValueError(f"Unknown skill name {skill!r}; expected one of {sorted(SKILL_SPECS)}")
    return [skill]


def _render_skill_readme(skill_name: str, version: str, source_commit: str) -> str:
    spec = SKILL_SPECS[skill_name]
    scripts_lines = "\n".join(f"- `scripts/{name}`" for name in spec["scripts"])
    configs_lines = "\n".join(f"- `config/{name}`" for name in spec["configs"])
    contracts_lines = "\n".join(f"- `contracts/{name}`" for name in spec.get("contracts", ()))
    deps_lines = "\n".join(
        f"- **{dep['name']}**（{'必选' if dep['required'] else '按需'}）：{dep['location']} — {dep['notes']}"
        for dep in spec["externalDependencies"]
    )
    return (
        f"# {skill_name}\n"
        "\n"
        f"- **定位**：{spec['role']}\n"
        f"- **同级协作 Skill**：`{spec['peer']}`（保持同级分工，无程序级调用绑定；可独立单包复制使用）\n"
        f"- **包格式**：`portable-ordinary-files`（普通文件自包含包，无跨仓库 NTFS 硬链接、无 Junction、无 `__pycache__`）\n"
        f"- **打包版本**：`{version}`（源码提交 `{source_commit}`）\n"
        "\n"
        "## 目录结构\n"
        "\n"
        "- `SKILL.md`：Skill 主工作流规范与安全约束\n"
        "- `references/`：配套域规则、MCP 工具能力与检查细节参考文档\n"
        "- `.skill-manifest.json`：版本、文件 SHA-256 清单与外部依赖元数据\n"
        f"{scripts_lines}\n"
        f"{configs_lines}\n"
        f"{contracts_lines}\n"
        "\n"
        "> 说明：`scripts/` 中部分公共底层校验模块由源码仓库通过单源构建复制到各独立包；`contracts/` 仅包含 3 份精简 MCP 契约夹具 JSON（不打包 `tests/`），确保脱离原仓后仍可运行 `scripts/check_dependencies.py`。\n"
        "\n"
        "## 外部依赖（宿主机原位保留，不随包分发）\n"
        "\n"
        f"{deps_lines}\n"
        "\n"
        "## 配置与多 Skill 隔离\n"
        "\n"
        "1. **数据根目录 `FIRMWARE_DEBUG_HOME` 解析优先级**：\n"
        "   - `--data-home` 显式参数 > 环境变量 `FIRMWARE_DEBUG_HOME` > 固件工程 `.agents/firmware-debug-env.json` > 默认 `<USER_HOME>/.firmware-debug`。\n"
        "2. **工程与工位模板**：\n"
        "   - 工程配置：参考 `config/project.example.json`，在固件仓库创建 `debug/project.json` 或多变体 `debug/targets/<profile>.json`。\n"
        "   - 工位配置：参考 `config/station.example.json`，在 `${FIRMWARE_DEBUG_HOME}/stations/<station>.json` 配置本机探针、串口与工具路径。\n"
        "   - 会话记录：参考 `config/session-record.example.json`，由 `scripts/session_record.py` 自动维护。\n"
        "3. **宿主机全局同名/同域 Skill 隔离**：\n"
        "   - 建议安装于用户级目录 `<USER_HOME>/.agents/skills/<skill-name>`；本机若同时存在 `zhinkgit` 等第三方全局 Skill，可在目标固件仓库 `.agents/skills.json` 中使用 `exclude` 进行项目级隔离，不改动第三方 Skill 本体。\n"
        "\n"
        "## 安装、首次环境初始化与接入工程\n"
        "\n"
        "### 1. 首次安装或跨机复制\n"
        "\n"
        f"将整个 `{skill_name}/` 普通文件夹直接复制到目标电脑的 `<USER_HOME>/.agents/skills/{skill_name}/`（或在源码仓库运行 `package_skills.py install`）。"
        "本包仅包含轻量级 Markdown、配置模板与 Python 辅助脚本；**Python、ARM GNU GDB、SEGGER J-Link、Keil UV4 与双独立 MCP Server 需保留宿主机原安装位置，不打包进 Skill 目录**。\n"
        "\n"
        "```bash\n"
        f"python scripts/package_skills.py build-package --skill {skill_name} --json\n"
        f"python scripts/package_skills.py install --skill {skill_name} --json\n"
        f"python scripts/package_skills.py verify --skill {skill_name} --json\n"
        f"python scripts/package_skills.py update --skill {skill_name} --json\n"
        "```\n"
        "\n"
        "### 2. 首次运行环境初始化与依赖检查（幂等 / 不覆盖已有配置）\n"
        "\n"
        "在当前 Skill 目录（或显式指定脚本完整路径）下运行（使用 `--dry-run` 可预览，使用 `--check` 可只读检查而不写入）：\n"
        "\n"
        "```bash\n"
        "# 预览初始化目录（stations / sessions / logs / tmp）与自动发现到的本机工具\n"
        "python -B scripts/init_environment.py --data-home \"<FIRMWARE_DEBUG_HOME>\" --dry-run --json\n"
        "\n"
        "# 执行首次初始化（重复运行不会覆盖既有工位或 UNKNOWN 会话；找不到 GDB/J-Link/Keil 时保留占位符并提示）\n"
        "python -B scripts/init_environment.py --data-home \"<FIRMWARE_DEBUG_HOME>\" --json\n"
        "\n"
        "# 日常只读环境健康检查\n"
        "python -B scripts/init_environment.py --data-home \"<FIRMWARE_DEBUG_HOME>\" --check --json\n"
        "\n"
        "# 离线依赖与兼容性检查（Standard / Full）\n"
        "python -B scripts/check_dependencies.py --profile standard --json\n"
        "```\n"
        "\n"
        "### 3. 接入固件工程与预检命令\n"
        "\n"
        "1. 将 `config/project.example.json` 复制到目标固件工程 `debug/project.json`（多变体/Bootloader 工程使用 `debug/targets/<profile>.json`），填写 MCU、`.uvprojx` / `targetName`、Flash `allowedRanges`/`protectedRanges` 与 `binding`。\n"
        "2. 按需在固件仓库创建 `.agents/firmware-debug-env.json` 指定本机 `firmwareDebugHome` 与 `defaultStation`，并在 `.agents/skills.json` 添加 `exclude` 隔离同域第三方 Skill。\n"
        "3. 执行预检脚本（建议 `-B` 避免生成 `__pycache__`）：\n"
        "\n"
        "```bash\n"
        "python -B scripts/validate_configs.py --project \"<profile.json>\" --station \"<station_id_or_path>\"\n"
        "python -B scripts/check_station.py --station \"<station_id_or_path>\" --project \"<profile.json>\" --intent preserve-attach --json\n"
        "python -B scripts/check_symbols.py --elf \"<symbolFile>\" --symbol main --station \"<station_id_or_path>\" --project \"<profile.json>\" --workspace \"<repo>\" --json\n"
        "```\n"
    )


def _categorize_rel_path(rel_posix: str) -> str:
    if rel_posix == "SKILL.md" or rel_posix == "README.md":
        return "doc"
    if rel_posix.startswith("references/"):
        return "reference"
    if rel_posix.startswith("scripts/"):
        return "script"
    if rel_posix.startswith("config/"):
        return "config"
    if rel_posix.startswith("contracts/"):
        return "contract"
    return "other"


def _inspect_directory_links_and_cache(root: Path) -> dict[str, Any]:
    reparse_entries: list[str] = []
    hardlinked_entries: list[dict[str, Any]] = []
    bytecode_caches: list[str] = []

    if os.path.lexists(root) and is_reparse_point(root):
        reparse_entries.append(".")

    if root.is_dir() and not is_reparse_point(root):
        for cur_root, dirs, files in os.walk(root, followlinks=False):
            cur_p = Path(cur_root)
            for dname in sorted(dirs):
                dpath = cur_p / dname
                rel = dpath.relative_to(root).as_posix()
                if is_reparse_point(dpath):
                    reparse_entries.append(rel)
                if dname == "__pycache__":
                    bytecode_caches.append(rel)
            for fname in sorted(files):
                fpath = cur_p / fname
                rel = fpath.relative_to(root).as_posix()
                if is_reparse_point(fpath):
                    reparse_entries.append(rel)
                    continue
                if fpath.suffix.lower() in (".pyc", ".pyo") or "__pycache__" in fpath.parts:
                    bytecode_caches.append(rel)
                try:
                    st = os.lstat(fpath)
                    if st.st_nlink > 1:
                        hardlinked_entries.append({"file": rel, "nlink": st.st_nlink})
                except OSError:
                    pass

    return {
        "reparseEntries": sorted(set(reparse_entries)),
        "hardlinkedEntries": hardlinked_entries,
        "bytecodeCaches": sorted(set(bytecode_caches)),
    }


def build_skill_package(
    skill_name: str,
    out_root: Path,
    *,
    repo_root: Path = REPO_ROOT,
    version: str = DEFAULT_VERSION,
) -> dict[str, Any]:
    """Build a standalone, ordinary-file portable directory for a single Skill."""
    if skill_name not in SKILL_SPECS:
        raise ValueError(f"Unsupported skill: {skill_name}")
    spec = SKILL_SPECS[skill_name]
    skills_src = repo_root / "skills" / skill_name
    scripts_src = repo_root / "scripts"
    config_src = repo_root / "config"

    if not (skills_src / "SKILL.md").is_file():
        raise FileNotFoundError(f"Missing SKILL.md in {skills_src.as_posix()}")

    out_dir = out_root.expanduser().resolve(strict=False) / skill_name
    if os.path.lexists(out_dir):
        _safe_remove_tree_ordinary_only(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    source_commit = _detect_source_commit(repo_root)
    files_meta: dict[str, dict[str, Any]] = {}

    def _stage_file(src_path: Path, rel_posix: str) -> None:
        if not src_path.is_file():
            raise FileNotFoundError(f"Required package file missing: {src_path.as_posix()}")
        dst_path = out_dir / rel_posix
        data = src_path.read_bytes()
        _write_ordinary_bytes(dst_path, data)
        files_meta[rel_posix] = {
            "sha256": _sha256_bytes(data),
            "size": len(data),
            "category": _categorize_rel_path(rel_posix),
        }

    _stage_file(skills_src / "SKILL.md", "SKILL.md")

    refs_dir = skills_src / "references"
    if not refs_dir.is_dir():
        raise FileNotFoundError(f"Missing references directory in {skills_src.as_posix()}")
    for ref_file in sorted(refs_dir.glob("*.md")):
        if ref_file.is_file():
            _stage_file(ref_file, f"references/{ref_file.name}")

    for script_name in spec["scripts"]:
        _stage_file(scripts_src / script_name, f"scripts/{script_name}")

    for cfg_name in spec["configs"]:
        _stage_file(config_src / cfg_name, f"config/{cfg_name}")

    for contract_name in spec.get("contracts", ()):
        c_src = repo_root / "tests" / "fixtures" / contract_name
        if not c_src.is_file():
            alt_packaged = repo_root / "contracts" / contract_name
            if alt_packaged.is_file():
                c_src = alt_packaged
            elif not (repo_root / "tests").exists():
                c_src = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / contract_name
        _stage_file(c_src, f"contracts/{contract_name}")

    readme_bytes = _render_skill_readme(skill_name, version, source_commit).encode("utf-8")
    _write_ordinary_bytes(out_dir / "README.md", readme_bytes)
    files_meta["README.md"] = {
        "sha256": _sha256_bytes(readme_bytes),
        "size": len(readme_bytes),
        "category": "doc",
    }

    manifest = {
        "schemaVersion": 1,
        "packageFormat": "portable-ordinary-files",
        "skillName": skill_name,
        "version": version,
        "sourceRepo": "firmware-debug-agent",
        "sourceCommit": source_commit,
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "externalDependencies": spec["externalDependencies"],
        "files": dict(sorted(files_meta.items())),
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_ordinary_bytes(out_dir / MANIFEST_FILENAME, manifest_bytes)

    hygiene = _inspect_directory_links_and_cache(out_dir)
    if hygiene["reparseEntries"] or hygiene["hardlinkedEntries"] or hygiene["bytecodeCaches"]:
        raise RuntimeError(f"Built package failed ordinary-file hygiene check: {hygiene}")

    content_bytes = sum(entry["size"] for entry in files_meta.values())
    total_bytes = content_bytes + len(manifest_bytes)
    return {
        "skill": skill_name,
        "packageDir": out_dir.as_posix(),
        "version": version,
        "sourceCommit": source_commit,
        "fileCount": len(files_meta) + 1,
        "contentBytes": content_bytes,
        "totalBytes": total_bytes,
        "hygiene": hygiene,
    }


def build_packages(
    out_root: Path,
    *,
    skill: str = "all",
    repo_root: Path = REPO_ROOT,
    version: str = DEFAULT_VERSION,
) -> tuple[int, dict[str, Any]]:
    """Build ordinary-file packages for one or both Skills."""
    names = _select_skill_names(skill)
    resolved_out = out_root.expanduser().resolve(strict=False)
    resolved_out.mkdir(parents=True, exist_ok=True)
    built = [build_skill_package(name, resolved_out, repo_root=repo_root, version=version) for name in names]
    return 0, {
        "status": "BUILT",
        "outRoot": resolved_out.as_posix(),
        "version": version,
        "packages": built,
        "totalBytes": sum(item["totalBytes"] for item in built),
    }


def _resolve_package_dirs(source: Path, names: list[str], *, temp_build_dir: Path, version: str) -> dict[str, Path]:
    src = source.expanduser().resolve(strict=False)
    if not src.exists():
        raise FileNotFoundError(f"Package or repo source does not exist: {src.as_posix()}")

    if (src / MANIFEST_FILENAME).is_file():
        loaded = load_json_file(src / MANIFEST_FILENAME)
        if isinstance(loaded, dict) and loaded.get("skillName") in SKILL_SPECS:
            sname = str(loaded["skillName"])
            if sname not in names:
                raise ValueError(f"Single package source is for {sname!r}, requested {names}")
            return {sname: src}

    if all((src / name / MANIFEST_FILENAME).is_file() for name in names):
        return {name: src / name for name in names}

    if (src / "skills").is_dir() and (src / "scripts").is_dir() and (src / "config").is_dir():
        built: dict[str, Path] = {}
        for name in names:
            build_skill_package(name, temp_build_dir, repo_root=src, version=version)
            built[name] = temp_build_dir / name
        return built

    raise FileNotFoundError(
        f"Source {src.as_posix()} is neither a built package folder nor a firmware-debug-agent repo."
    )


def verify_installed_skill(
    skill_dir: Path,
    *,
    expected_skill: str | None = None,
    allow_pycache: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Verify ordinary-file integrity, version manifest, SHA-256 hashes, zero links, and script syntax."""
    target = skill_dir.expanduser()
    issues: list[dict[str, str]] = []
    skill_name = expected_skill or target.name

    if not os.path.lexists(target):
        return 1, {
            "status": "MISSING",
            "skill": skill_name,
            "targetDir": target.as_posix(),
            "issues": [{"code": "SKILL_DIR_MISSING", "file": ".", "message": "Installed Skill directory missing"}],
        }

    hygiene = _inspect_directory_links_and_cache(target)
    for rel in hygiene["reparseEntries"]:
        issues.append(
            {
                "code": "REPARSE_POINT_FOUND",
                "file": rel,
                "message": "Symlink or NTFS Junction detected inside ordinary-file Skill directory",
            }
        )
    for hl in hygiene["hardlinkedEntries"]:
        issues.append(
            {
                "code": "HARDLINK_DETECTED",
                "file": hl["file"],
                "message": f"Hardlinked file (st_nlink={hl['nlink']}) detected; must be independent ordinary copy",
            }
        )
    if not allow_pycache and hygiene["bytecodeCaches"]:
        issues.append(
            {
                "code": "BYTECODE_CACHE_FOUND",
                "file": hygiene["bytecodeCaches"][0],
                "message": f"Unexpected Python bytecode cache entries: {hygiene['bytecodeCaches']}",
            }
        )

    manifest_path = target / MANIFEST_FILENAME
    manifest: dict[str, Any] | None = None
    if not manifest_path.is_file() or is_reparse_point(manifest_path):
        issues.append({"code": "MISSING_MANIFEST", "file": MANIFEST_FILENAME, "message": "Missing .skill-manifest.json"})
    else:
        try:
            loaded = load_json_file(manifest_path)
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                issues.append({"code": "INVALID_MANIFEST", "file": MANIFEST_FILENAME, "message": "Manifest is not JSON object"})
        except (OSError, json.JSONDecodeError) as exc:
            issues.append({"code": "INVALID_MANIFEST", "file": MANIFEST_FILENAME, "message": str(exc)})

    missing_files: list[str] = []
    modified_files: list[str] = []
    extra_files: list[str] = []
    syntax_errors: list[str] = []
    verified_files = 0
    total_manifest_bytes = 0

    if manifest is not None:
        if manifest.get("packageFormat") != "portable-ordinary-files":
            issues.append(
                {
                    "code": "INVALID_PACKAGE_FORMAT",
                    "file": MANIFEST_FILENAME,
                    "message": f"Unexpected packageFormat={manifest.get('packageFormat')!r}",
                }
            )
        if expected_skill and manifest.get("skillName") != expected_skill:
            issues.append(
                {
                    "code": "SKILL_NAME_MISMATCH",
                    "file": MANIFEST_FILENAME,
                    "message": f"Manifest skillName={manifest.get('skillName')!r} != expected {expected_skill!r}",
                }
            )
        manifest_skill = str(manifest.get("skillName") or skill_name)
        files_map = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}

        required_rel: list[str] = ["SKILL.md", "README.md"]
        if manifest_skill in SKILL_SPECS:
            required_rel.extend(f"scripts/{s}" for s in SKILL_SPECS[manifest_skill]["scripts"])
            required_rel.extend(f"config/{c}" for c in SKILL_SPECS[manifest_skill]["configs"])
        for req in required_rel:
            if req not in files_map:
                missing_files.append(req)
                issues.append({"code": "MISSING_REQUIRED_MANIFEST_ENTRY", "file": req, "message": "Missing from manifest"})
        if not any(rel.startswith("references/") and rel.endswith(".md") for rel in files_map):
            issues.append({"code": "MISSING_REFERENCES", "file": "references/", "message": "No reference docs in manifest"})

        for rel, meta in sorted(files_map.items()):
            fpath = target / rel
            if not fpath.is_file():
                missing_files.append(rel)
                issues.append({"code": "MISSING_FILE", "file": rel, "message": "Manifest file missing on disk"})
                continue
            expected_sha = str((meta or {}).get("sha256") or "").lower()
            actual_sha = _sha256_file(fpath)
            actual_size = fpath.stat().st_size
            total_manifest_bytes += actual_size
            if actual_sha != expected_sha:
                modified_files.append(rel)
                issues.append(
                    {
                        "code": "SHA256_MISMATCH",
                        "file": rel,
                        "message": f"Expected {expected_sha[:12]}, got {actual_sha[:12]}",
                    }
                )
            else:
                verified_files += 1
            if rel.startswith("scripts/") and rel.endswith(".py"):
                try:
                    ast.parse(fpath.read_text(encoding="utf-8"), filename=fpath.as_posix())
                except (SyntaxError, UnicodeDecodeError) as exc:
                    syntax_errors.append(rel)
                    issues.append({"code": "SCRIPT_SYNTAX_ERROR", "file": rel, "message": str(exc)})

        if not hygiene["reparseEntries"] and target.is_dir():
            known = set(files_map.keys()) | {MANIFEST_FILENAME}
            for cur_root, _dirs, files in os.walk(target, followlinks=False):
                cur_p = Path(cur_root)
                for fname in files:
                    rel = (cur_p / fname).relative_to(target).as_posix()
                    if "__pycache__" in Path(rel).parts or rel.endswith((".pyc", ".pyo")):
                        continue
                    if rel not in known:
                        extra_files.append(rel)

    status = "OK" if not issues else "FAILED"
    return (0 if status == "OK" else 1), {
        "status": status,
        "skill": skill_name,
        "targetDir": target.as_posix(),
        "version": (manifest or {}).get("version"),
        "sourceCommit": (manifest or {}).get("sourceCommit"),
        "verifiedFiles": verified_files,
        "totalTrackedBytes": total_manifest_bytes,
        "missingFiles": sorted(set(missing_files)),
        "modifiedFiles": sorted(set(modified_files)),
        "extraFiles": sorted(extra_files),
        "syntaxErrors": syntax_errors,
        "hygiene": hygiene,
        "issues": issues,
    }


def verify_packages(
    dest_root: Path,
    *,
    skill: str = "all",
    allow_pycache: bool = False,
) -> tuple[int, dict[str, Any]]:
    names = _select_skill_names(skill)
    root = dest_root.expanduser().resolve(strict=False)
    results = [
        verify_installed_skill(root / name, expected_skill=name, allow_pycache=allow_pycache)
        for name in names
    ]
    overall_ok = all(code == 0 for code, _ in results)
    return (0 if overall_ok else 1), {
        "status": "OK" if overall_ok else "FAILED",
        "destRoot": root.as_posix(),
        "skills": [rep for _code, rep in results],
    }


def install_packages(
    source: Path,
    dest_root: Path,
    *,
    skill: str = "all",
    version: str = DEFAULT_VERSION,
    force: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Install ordinary-file Skill packages into dest_root without hardlinks or Junctions."""
    names = _select_skill_names(skill)
    dest = dest_root.expanduser().resolve(strict=False)
    dest.mkdir(parents=True, exist_ok=True)
    if is_reparse_point(dest):
        return 1, {
            "status": "BLOCKED",
            "code": "REPARSE_DEST_ROOT",
            "error": f"Destination skills root is a symlink/Junction: {dest.as_posix()}",
        }

    installed_reports: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="fwdbg-pkg-stage-") as tmp:
        pkg_dirs = _resolve_package_dirs(source, names, temp_build_dir=Path(tmp), version=version)
        for name in names:
            dst_skill = dest / name
            if os.path.lexists(dst_skill):
                if is_reparse_point(dst_skill):
                    return 1, {
                        "status": "BLOCKED",
                        "code": "REPARSE_TARGET_EXISTS",
                        "skill": name,
                        "error": f"Refusing overwrite of existing symlink/Junction at {dst_skill.as_posix()}; remove it explicitly first",
                    }
                if not force:
                    return 1, {
                        "status": "BLOCKED",
                        "code": "ALREADY_INSTALLED",
                        "skill": name,
                        "error": f"Target already exists at {dst_skill.as_posix()}; use update or pass --force",
                    }
                _safe_remove_tree_ordinary_only(dst_skill)

            src_pkg = pkg_dirs[name]
            copied = 0
            total_bytes = 0
            for cur_root, _dirs, files in os.walk(src_pkg, followlinks=False):
                cur_p = Path(cur_root)
                if "__pycache__" in cur_p.parts:
                    continue
                for fname in sorted(files):
                    if fname.endswith((".pyc", ".pyo")):
                        continue
                    src_file = cur_p / fname
                    if is_reparse_point(src_file):
                        raise ValueError(f"Package source unexpectedly contains reparse link: {src_file.as_posix()}")
                    rel = src_file.relative_to(src_pkg)
                    _copy_ordinary_file(src_file, dst_skill / rel)
                    copied += 1
                    total_bytes += src_file.stat().st_size

            v_code, v_rep = verify_installed_skill(dst_skill, expected_skill=name)
            if v_code != 0:
                return 1, {"status": "FAILED", "code": "POST_INSTALL_VERIFY_FAILED", "skill": name, "verify": v_rep}
            installed_reports.append(
                {
                    "skill": name,
                    "installedDir": dst_skill.as_posix(),
                    "version": v_rep["version"],
                    "filesCopied": copied,
                    "totalBytes": total_bytes,
                    "verifyStatus": v_rep["status"],
                }
            )

    return 0, {
        "status": "INSTALLED",
        "destRoot": dest.as_posix(),
        "skills": installed_reports,
        "totalBytes": sum(item["totalBytes"] for item in installed_reports),
    }


def _backup_user_file(src_file: Path, rel_posix: str, backup_root: Path, skill_name: str, stamp: str) -> str:
    backup_dst = backup_root / stamp / skill_name / rel_posix
    _copy_ordinary_file(src_file, backup_dst)
    return backup_dst.as_posix()


def update_packages(
    source: Path,
    dest_root: Path,
    *,
    skill: str = "all",
    version: str = DEFAULT_VERSION,
    force: bool = False,
    backup_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Safely update installed ordinary-file Skills while protecting local user modifications."""
    names = _select_skill_names(skill)
    dest = dest_root.expanduser().resolve(strict=False)
    backup_root = (
        backup_dir.expanduser().resolve(strict=False)
        if backup_dir is not None
        else Path(tempfile.gettempdir()) / "firmware-debug-skill-backups"
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    skill_results: list[dict[str, Any]] = []
    any_preserved_conflict = False
    any_error = False

    with tempfile.TemporaryDirectory(prefix="fwdbg-pkg-upd-") as tmp:
        pkg_dirs = _resolve_package_dirs(source, names, temp_build_dir=Path(tmp), version=version)
        for name in names:
            dst_skill = dest / name
            src_pkg = pkg_dirs[name]
            if not os.path.lexists(dst_skill):
                c_inst, r_inst = install_packages(src_pkg, dest, skill=name, version=version, force=False)
                if c_inst != 0:
                    any_error = True
                    skill_results.append({"skill": name, "status": "FAILED", "detail": r_inst})
                else:
                    skill_results.append(
                        {"skill": name, "status": "INSTALLED_NEW", "detail": r_inst["skills"][0]}
                    )
                continue

            if is_reparse_point(dst_skill):
                any_error = True
                skill_results.append(
                    {
                        "skill": name,
                        "status": "BLOCKED",
                        "code": "REPARSE_TARGET_EXISTS",
                        "error": f"Refusing update of symlink/Junction at {dst_skill.as_posix()}",
                    }
                )
                continue

            new_manifest = load_json_file(src_pkg / MANIFEST_FILENAME)
            assert isinstance(new_manifest, dict)
            new_files = new_manifest["files"]

            old_manifest_path = dst_skill / MANIFEST_FILENAME
            old_files: dict[str, dict[str, Any]] = {}
            old_version: str | None = None
            if old_manifest_path.is_file():
                loaded_old = load_json_file(old_manifest_path)
                if isinstance(loaded_old, dict) and isinstance(loaded_old.get("files"), dict):
                    old_files = loaded_old["files"]
                    old_version = str(loaded_old.get("version") or "")

            updated_files: list[str] = []
            unchanged_files: list[str] = []
            added_files: list[str] = []
            removed_files: list[str] = []
            preserved_modified: list[str] = []
            backed_up: list[dict[str, str]] = []
            preserved_extra: list[str] = []

            for rel, new_meta in sorted(new_files.items()):
                src_file = src_pkg / rel
                dst_file = dst_skill / rel
                new_sha = str(new_meta["sha256"]).lower()
                old_sha = str((old_files.get(rel) or {}).get("sha256") or "").lower()

                if not os.path.lexists(dst_file):
                    _copy_ordinary_file(src_file, dst_file)
                    added_files.append(rel)
                    continue

                if is_reparse_point(dst_file):
                    any_error = True
                    preserved_modified.append(rel)
                    continue

                cur_sha = _sha256_file(dst_file)
                if cur_sha == new_sha:
                    unchanged_files.append(rel)
                    continue

                locally_modified = not old_sha or cur_sha != old_sha
                if locally_modified and not force:
                    preserved_modified.append(rel)
                    any_preserved_conflict = True
                    continue

                if locally_modified and force:
                    bkp_path = _backup_user_file(dst_file, rel, backup_root, name, stamp)
                    backed_up.append({"file": rel, "backupPath": bkp_path})

                _copy_ordinary_file(src_file, dst_file)
                updated_files.append(rel)

            for rel, old_meta in sorted(old_files.items()):
                if rel in new_files:
                    continue
                obsolete = dst_skill / rel
                if not obsolete.is_file():
                    continue
                if _sha256_file(obsolete) == str(old_meta.get("sha256") or "").lower():
                    obsolete.unlink()
                    removed_files.append(rel)
                elif force:
                    bkp_path = _backup_user_file(obsolete, rel, backup_root, name, stamp)
                    backed_up.append({"file": rel, "backupPath": bkp_path})
                    obsolete.unlink()
                    removed_files.append(rel)
                else:
                    preserved_modified.append(rel)
                    any_preserved_conflict = True

            known_paths = set(new_files.keys()) | set(old_files.keys()) | {MANIFEST_FILENAME}
            for cur_root, _dirs, files in os.walk(dst_skill, followlinks=False):
                cur_p = Path(cur_root)
                for fname in sorted(files):
                    rel = (cur_p / fname).relative_to(dst_skill).as_posix()
                    if "__pycache__" in Path(rel).parts or rel.endswith((".pyc", ".pyo")):
                        continue
                    if rel not in known_paths:
                        preserved_extra.append(rel)

            _copy_ordinary_file(src_pkg / MANIFEST_FILENAME, old_manifest_path)

            if preserved_modified and not force:
                skill_status = "UPDATED_WITH_PRESERVED_MODIFICATIONS"
            else:
                v_code, _ = verify_installed_skill(dst_skill, expected_skill=name)
                skill_status = "UPDATED" if v_code == 0 else "FAILED"
                if v_code != 0:
                    any_error = True

            skill_results.append(
                {
                    "skill": name,
                    "status": skill_status,
                    "targetDir": dst_skill.as_posix(),
                    "previousVersion": old_version,
                    "targetVersion": new_manifest.get("version"),
                    "addedFiles": added_files,
                    "updatedFiles": updated_files,
                    "unchangedFilesCount": len(unchanged_files),
                    "removedFiles": removed_files,
                    "preservedModifiedFiles": sorted(set(preserved_modified)),
                    "preservedExtraFiles": sorted(set(preserved_extra)),
                    "backedUpFiles": backed_up,
                }
            )

    if any_error:
        code = 1
        overall_status = "FAILED"
    elif any_preserved_conflict:
        code = 2
        overall_status = "UPDATED_WITH_PRESERVED_MODIFICATIONS"
    else:
        code = 0
        overall_status = "UPDATED"

    return code, {
        "status": overall_status,
        "destRoot": dest.as_posix(),
        "backupRoot": backup_root.as_posix(),
        "skills": skill_results,
    }


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Build, install, verify, and safely update self-contained ordinary-file Skill packages."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build-package", help="Build standalone ordinary-file Skill directories.")
    p_build.add_argument("--skill", default="all", choices=["all", *SKILL_SPECS.keys()])
    p_build.add_argument("--out", default=str(REPO_ROOT / "dist" / "skills"), help="Output directory for built Skill packages.")
    p_build.add_argument("--version", default=DEFAULT_VERSION, help="Package semantic version tag.")
    p_build.add_argument("--repo", default=str(REPO_ROOT), help="Source firmware-debug-agent repository root.")
    p_build.add_argument("--json", action="store_true")

    p_install = sub.add_parser("install", help="Install ordinary-file Skill packages into global user skills dir.")
    p_install.add_argument("--source", default=str(REPO_ROOT), help="Built package root, single Skill package, or source repo.")
    p_install.add_argument("--dest", default=str(default_install_root()), help="Target skills directory (default ~/.agents/skills).")
    p_install.add_argument("--skill", default="all", choices=["all", *SKILL_SPECS.keys()])
    p_install.add_argument("--version", default=DEFAULT_VERSION)
    p_install.add_argument("--force", action="store_true", help="Replace existing ordinary Skill directories.")
    p_install.add_argument("--json", action="store_true")

    p_verify = sub.add_parser("verify", help="Verify installed Skill manifest, SHA-256 hashes, AST syntax, and zero links.")
    p_verify.add_argument("--dest", default=str(default_install_root()), help="Installed skills root (default ~/.agents/skills).")
    p_verify.add_argument("--skill", default="all", choices=["all", *SKILL_SPECS.keys()])
    p_verify.add_argument("--allow-pycache", action="store_true", help="Ignore Python __pycache__ bytecode files.")
    p_verify.add_argument("--json", action="store_true")

    p_update = sub.add_parser("update", help="Update installed Skills while protecting user-modified files.")
    p_update.add_argument("--source", default=str(REPO_ROOT), help="Built package root, single Skill package, or source repo.")
    p_update.add_argument("--dest", default=str(default_install_root()), help="Installed skills root (default ~/.agents/skills).")
    p_update.add_argument("--skill", default="all", choices=["all", *SKILL_SPECS.keys()])
    p_update.add_argument("--version", default=DEFAULT_VERSION)
    p_update.add_argument("--force", action="store_true", help="Back up user modifications and apply upstream files.")
    p_update.add_argument("--backup-dir", help="Custom backup root used when --force overwrites modified files.")
    p_update.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "build-package":
        code, rep = build_packages(Path(args.out), skill=args.skill, repo_root=Path(args.repo), version=args.version)
    elif args.command == "install":
        code, rep = install_packages(
            Path(args.source),
            Path(args.dest),
            skill=args.skill,
            version=args.version,
            force=args.force,
        )
    elif args.command == "verify":
        code, rep = verify_packages(Path(args.dest), skill=args.skill, allow_pycache=args.allow_pycache)
    else:
        code, rep = update_packages(
            Path(args.source),
            Path(args.dest),
            skill=args.skill,
            version=args.version,
            force=args.force,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
        )

    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"package_skills {args.command}: {rep['status']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
