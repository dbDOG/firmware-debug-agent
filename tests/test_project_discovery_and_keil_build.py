"""Offline unit and subprocess tests for P2-D1 project discovery and controlled Keil build helpers."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from test_configs_and_scripts import _build_synthetic_elf32
from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import discover_project  # noqa: E402
import keil_build  # noqa: E402


def _write_keil_project(
    path: Path,
    targets: list[dict[str, str]],
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    target_xml_blocks = []
    for t in targets:
        out_dir = t.get("out_dir", ".\\\\Objects\\\\")
        target_xml_blocks.append(
            f"""    <Target>
      <TargetName>{t["name"]}</TargetName>
      <uAC6>{t.get("uac6", "0")}</uAC6>
      <TargetOption>
        <TargetCommonOption>
          <Device>{t.get("device", "GENERIC_CM4")}</Device>
          <Vendor>{t.get("vendor", "Generic")}</Vendor>
          <Cpu>IRAM(0x20000000,0x10000) IROM(0x08000000,0x80000) CPUTYPE("{t.get("cputype", "Cortex-M4")}")</Cpu>
          <OutputDirectory>{out_dir}</OutputDirectory>
          <OutputName>{t.get("out_name", "")}</OutputName>
          <CreateHexFile>{t.get("create_hex", "1")}</CreateHexFile>
        </TargetCommonOption>
      </TargetOption>
    </Target>"""
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
        "<Project>\n  <Targets>\n"
        + "\n".join(target_xml_blocks)
        + "\n  </Targets>\n</Project>\n"
    )
    path.write_text(xml, encoding="utf-8")
    return path


def _create_mock_uv4_launcher(base_dir: Path) -> tuple[Path, Path]:
    """Create an executable .cmd/.sh wrapper invoking a configurable Python mock UV4 script."""
    base_dir.mkdir(parents=True, exist_ok=True)
    py_script = base_dir / "mock_uv4_impl.py"
    py_script.write_text(
        textwrap.dedent(
            """
            import json
            import os
            import sys
            import time
            from pathlib import Path

            args = sys.argv[1:]
            record_file = os.environ.get("MOCK_UV4_RECORD")
            if record_file:
                Path(record_file).write_text(json.dumps({"argv": args}, ensure_ascii=False), encoding="utf-8")

            sentinel_file = os.environ.get("MOCK_UV4_SENTINEL")
            if sentinel_file:
                Path(sentinel_file).write_text("ran", encoding="utf-8")

            sleep_sec = float(os.environ.get("MOCK_UV4_SLEEP", "0"))
            if sleep_sec > 0:
                time.sleep(sleep_sec)

            log_path = None
            target = ""
            for idx, tok in enumerate(args):
                if tok == "-o" and idx + 1 < len(args):
                    log_path = Path(args[idx + 1])
                elif tok == "-t" and idx + 1 < len(args):
                    target = args[idx + 1]

            if os.environ.get("MOCK_UV4_SKIP_LOG") != "1" and log_path is not None:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                encoding = os.environ.get("MOCK_UV4_LOG_ENCODING", "utf-8")
                raw_text = os.environ.get(
                    "MOCK_UV4_LOG_TEXT",
                    f'Build target \\'{target}\\'\\n".\\\\out.axf" - 0 Error(s), 1 Warning(s).\\n'
                    "Program Size: Code=1024 RO-data=128 RW-data=32 ZI-data=256\\n",
                )
                log_path.write_bytes(raw_text.encode(encoding, errors="replace"))

            axf_out = os.environ.get("MOCK_UV4_AXF_OUT")
            axf_template = os.environ.get("MOCK_UV4_AXF_TEMPLATE")
            if axf_out and os.environ.get("MOCK_UV4_CREATE_OUTPUTS", "1") == "1":
                out_p = Path(axf_out)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                if axf_template and Path(axf_template).is_file():
                    out_p.write_bytes(Path(axf_template).read_bytes())
                else:
                    out_p.write_bytes(b"MOCK_AXF")

            hex_out = os.environ.get("MOCK_UV4_HEX_OUT")
            if hex_out and os.environ.get("MOCK_UV4_CREATE_OUTPUTS", "1") == "1":
                hp = Path(hex_out)
                hp.parent.mkdir(parents=True, exist_ok=True)
                hp.write_text(":020000040800F2\\n:00000001FF\\n", encoding="utf-8")

            sys.exit(int(os.environ.get("MOCK_UV4_EXIT", "0")))
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        launcher = base_dir / "UV4.cmd"
        launcher.write_text(
            f'@echo off\r\nchcp 65001 >nul\r\n"{sys.executable}" "%~dp0mock_uv4_impl.py" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = base_dir / "UV4"
        launcher.write_text(f'#!/usr/bin/env sh\nexec "{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    return launcher, py_script


def _run_py_script(
    script_name: str, args: list[str], env_overrides: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class TestProjectDiscoveryAndKeilBuild(unittest.TestCase):
    def test_single_keil_project_and_target_discovery_and_safe_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "fw-single"
            uvproj = _write_keil_project(
                ws / "MDK-ARM" / "sensor_node.uvprojx",
                [
                    {
                        "name": "App_Release",
                        "device": "ARMCM4_FP",
                        "out_dir": ".\\BuildOut\\",
                        "out_name": "sensor_fw",
                        "uac6": "1",
                    }
                ],
            )
            (uvproj.parent / "BuildOut").mkdir(parents=True, exist_ok=True)
            elf_path = _build_synthetic_elf32(uvproj.parent / "BuildOut" / "sensor_fw.axf", include_dwarf=True)
            hex_path = uvproj.parent / "BuildOut" / "sensor_fw.hex"
            hex_path.write_text(":00000001FF\n", encoding="utf-8")

            res = _run_py_script("discover_project.py", ["--workspace", str(ws), "--write-draft", "--json"])
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["status"], "READY")
            self.assertEqual(payload["selectedTarget"]["name"], "App_Release")
            self.assertEqual(payload["selectedTarget"]["compiler"], "armclang-ac6")
            self.assertEqual(payload["selectedTarget"]["symbolArtifact"]["path"], "MDK-ARM/BuildOut/sensor_fw.axf")
            self.assertEqual(
                payload["selectedTarget"]["symbolArtifact"]["sha256"],
                hashlib.sha256(elf_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(payload["selectedTarget"]["flashArtifact"]["path"], "MDK-ARM/BuildOut/sensor_fw.hex")

            draft_path = ws / "debug" / "project.json"
            self.assertTrue(draft_path.is_file())
            draft = json.loads(draft_path.read_text(encoding="utf-8"))
            self.assertEqual(draft["build"]["system"], "keil")
            self.assertEqual(draft["build"]["targetName"], "App_Release")
            self.assertEqual(draft["flash"]["allowedRanges"], [])

            # Existing config MUST NOT be overwritten
            draft_path.write_text('{"custom": "keep-me"}\n', encoding="utf-8")
            res2 = _run_py_script("discover_project.py", ["--workspace", str(ws), "--write-draft", "--json"])
            self.assertEqual(res2.returncode, 1)
            self.assertEqual(json.loads(res2.stdout)["status"], "DRAFT_EXISTS")
            self.assertEqual(draft_path.read_text(encoding="utf-8"), '{"custom": "keep-me"}\n')

    def test_multi_project_multi_target_ambiguity_and_uvproj_cmake_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "fw-multi"
            _write_keil_project(
                ws / "Boot" / "boot.uvproj",
                [{"name": "Boot_Default", "out_dir": ".\\Obj\\", "out_name": ""}],
            )
            _write_keil_project(
                ws / "App" / "app.uvprojx",
                [
                    {"name": "App_Debug", "out_dir": ".\\Debug\\"},
                    {"name": "App_Prod", "out_dir": ".\\Prod\\"},
                ],
            )
            # Also add a CMake+Presets dir to test read-only hint discovery
            (ws / "cmake-fw").mkdir()
            (ws / "cmake-fw" / "CMakeLists.txt").write_text("project(test)\n", encoding="utf-8")
            (ws / "cmake-fw" / "CMakePresets.json").write_text("{}\n", encoding="utf-8")

            # 1) Two projects -> AMBIGUOUS_PROJECT
            res_amb_proj = discover_project.select_keil_project_and_target(ws)
            self.assertEqual(res_amb_proj["status"], "AMBIGUOUS_PROJECT")
            self.assertEqual(res_amb_proj["otherBuildSystemsDetected"]["cmake"], ["cmake-fw"])

            # 2) Narrow project, two targets -> AMBIGUOUS_TARGET
            res_amb_tgt = discover_project.select_keil_project_and_target(ws, project_ref="App/app.uvprojx")
            self.assertEqual(res_amb_tgt["status"], "AMBIGUOUS_TARGET")

            # 3) Missing target -> TARGET_NOT_FOUND
            res_bad_tgt = discover_project.select_keil_project_and_target(
                ws, project_ref="App/app.uvprojx", target_ref="NonExistent"
            )
            self.assertEqual(res_bad_tgt["status"], "TARGET_NOT_FOUND")

            # 4) Legacy .uvproj fallback outputName -> stem ("boot")
            res_uvproj = discover_project.select_keil_project_and_target(ws, project_ref="Boot/boot.uvproj")
            self.assertEqual(res_uvproj["status"], "READY")
            self.assertEqual(res_uvproj["selectedProject"]["format"], "uvproj")
            self.assertEqual(res_uvproj["selectedTarget"]["outputName"], "boot")

    def test_chinese_and_space_paths_discovery_and_mock_uv4_build_with_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "测试 根目录 (Bench)"
            ws = base / "固件 工程"
            data_home = base / "数据 目录"
            uvproj = _write_keil_project(
                ws / "Keil 子目录" / "主控 工程.uvprojx",
                [
                    {
                        "name": "调试 Target 中文",
                        "device": "GENERIC_M33",
                        "cputype": "Cortex-M33",
                        "out_dir": ".\\输出 目录\\",
                        "out_name": "固件 镜像",
                    }
                ],
            )
            elf_template = _build_synthetic_elf32(base / "template.axf", include_dwarf=True)
            expected_axf = uvproj.parent / "输出 目录" / "固件 镜像.axf"
            expected_hex = uvproj.parent / "输出 目录" / "固件 镜像.hex"
            launcher, _ = _create_mock_uv4_launcher(base / "Keil 工具")
            rec_file = base / "uv4_call.json"

            env = {
                "FIRMWARE_DEBUG_HOME": str(data_home),
                "MOCK_UV4_RECORD": str(rec_file),
                "MOCK_UV4_AXF_OUT": str(expected_axf),
                "MOCK_UV4_AXF_TEMPLATE": str(elf_template),
                "MOCK_UV4_HEX_OUT": str(expected_hex),
            }
            res = _run_py_script(
                "keil_build.py",
                [
                    "--workspace",
                    str(ws),
                    "--uv4",
                    str(launcher),
                    "--timeout",
                    "15",
                    "--json",
                ],
                env_overrides=env,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            rep = json.loads(res.stdout)
            self.assertEqual(rep["status"], "OK")
            self.assertEqual(rep["targetName"], "调试 Target 中文")
            self.assertFalse(rep["flashPerformed"])
            self.assertFalse(rep["hardwareTouched"])
            self.assertTrue(Path(rep["logFile"]).is_file())
            self.assertEqual(
                rep["provenance"]["symbolSha256"],
                hashlib.sha256(expected_axf.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                rep["provenance"]["flashArtifactSha256"],
                hashlib.sha256(expected_hex.read_bytes()).hexdigest(),
            )
            self.assertTrue(rep["provenance"]["hasDwarfSections"])
            self.assertTrue(rep["provenance"]["symbolUpdated"])
            self.assertEqual(rep["log"]["errorCount"], 0)
            self.assertEqual(rep["log"]["warningCount"], 1)
            self.assertEqual(rep["log"]["flashBytes"], 1024 + 128 + 32)
            self.assertEqual(rep["log"]["ramBytes"], 32 + 256)

            recorded_argv = json.loads(rec_file.read_text(encoding="utf-8"))["argv"]
            self.assertIn("-t", recorded_argv)
            self.assertIn("调试 Target 中文", recorded_argv)
            self.assertNotIn("-f", recorded_argv)

    def test_missing_uv4_and_missing_target_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj"
            _write_keil_project(ws / "app.uvprojx", [{"name": "App"}])

            with mock.patch("shutil.which", return_value=None):
                code_uv4, rep_uv4 = keil_build.run_keil_build(
                    workspace=ws,
                    explicit_uv4=str(Path(tmp) / "missing" / "UV4.exe"),
                    explicit_data_home=str(Path(tmp) / "data"),
                )
            self.assertEqual(code_uv4, 2)
            self.assertEqual(rep_uv4["status"], "MISSING_UV4")
            self.assertFalse(rep_uv4["flashPerformed"])

            code_tgt, rep_tgt = keil_build.run_keil_build(
                workspace=ws,
                target_ref="WrongTarget",
                explicit_data_home=str(Path(tmp) / "data"),
            )
            self.assertEqual(code_tgt, 1)
            self.assertEqual(rep_tgt["status"], "TARGET_NOT_FOUND")

    def test_uv4_winerror_740_reports_elevation_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "proj"
            _write_keil_project(ws / "app.uvprojx", [{"name": "App"}])
            fake_uv4 = base / "Keil_v5" / "UV4" / "UV4.exe"
            fake_uv4.parent.mkdir(parents=True)
            fake_uv4.write_text("", encoding="utf-8")

            elev_exc = OSError(22, "The requested operation requires elevation", None, 740)
            if not hasattr(elev_exc, "winerror"):
                elev_exc.winerror = 740  # type: ignore[attr-defined]
            with mock.patch("subprocess.Popen", side_effect=elev_exc):
                code, rep = keil_build.run_keil_build(
                    workspace=ws,
                    explicit_uv4=str(fake_uv4),
                    explicit_data_home=str(base / "data"),
                )
            self.assertEqual(code, 2)
            self.assertEqual(rep["status"], "UV4_ELEVATION_REQUIRED")
            self.assertTrue(rep["elevationRequired"])
            self.assertEqual(rep["winerror"], 740)
            self.assertEqual(rep["uv4"]["executable"], fake_uv4.as_posix())
            self.assertFalse(rep["flashPerformed"])

    def test_log_errors_missing_artifacts_stale_rebuild_and_gbk_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "proj"
            uvproj = _write_keil_project(
                ws / "app.uvprojx",
                [{"name": "Debug", "out_dir": ".\\Obj\\", "out_name": "app"}],
            )
            axf_path = uvproj.parent / "Obj" / "app.axf"
            hex_path = uvproj.parent / "Obj" / "app.hex"
            launcher, _ = _create_mock_uv4_launcher(base / "tools")
            data_home = base / "data"

            # 1) Exit code 0 yet GBK log reports 1 Error(s) -> MUST report BUILD_FAILED
            env_err = {
                "FIRMWARE_DEBUG_HOME": str(data_home),
                "MOCK_UV4_EXIT": "0",
                "MOCK_UV4_LOG_ENCODING": "gbk",
                "MOCK_UV4_LOG_TEXT": "src/main.c(12): error: #5: 未找到头文件\n\"app.axf\" - 1 Error(s), 0 Warning(s).\n",
                "MOCK_UV4_CREATE_OUTPUTS": "0",
            }
            res_err = _run_py_script(
                "keil_build.py",
                ["--workspace", str(ws), "--uv4", str(launcher), "--json"],
                env_overrides=env_err,
            )
            self.assertEqual(res_err.returncode, 1)
            rep_err = json.loads(res_err.stdout)
            self.assertEqual(rep_err["status"], "BUILD_FAILED")
            self.assertEqual(rep_err["log"]["errorCount"], 1)
            self.assertIn("未找到头文件", rep_err["log"]["diagnostics"][0])

            # 2) Exit code 0 and 0 Error(s), yet artifacts missing -> MUST report ARTIFACT_MISSING
            env_no_art = {
                "FIRMWARE_DEBUG_HOME": str(data_home),
                "MOCK_UV4_EXIT": "0",
                "MOCK_UV4_CREATE_OUTPUTS": "0",
            }
            res_missing = _run_py_script(
                "keil_build.py",
                ["--workspace", str(ws), "--uv4", str(launcher), "--json"],
                env_overrides=env_no_art,
            )
            self.assertEqual(res_missing.returncode, 1)
            self.assertEqual(json.loads(res_missing.stdout)["status"], "ARTIFACT_MISSING")

            # 3) Rebuild where pre-existing artifact was NOT updated -> STALE_ARTIFACT
            axf_path.parent.mkdir(parents=True, exist_ok=True)
            axf_path.write_bytes(b"OLD_STALE_AXF")
            hex_path.write_text("OLD", encoding="utf-8")
            res_stale = _run_py_script(
                "keil_build.py",
                ["--workspace", str(ws), "--mode", "rebuild", "--uv4", str(launcher), "--json"],
                env_overrides=env_no_art,
            )
            self.assertEqual(res_stale.returncode, 1)
            self.assertEqual(json.loads(res_stale.stdout)["status"], "STALE_ARTIFACT")

    def test_timeout_and_uncertain_outcome_enter_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "proj"
            _write_keil_project(ws / "app.uvprojx", [{"name": "Debug", "out_dir": ".\\Obj\\", "out_name": "app"}])
            launcher, _ = _create_mock_uv4_launcher(base / "tools")
            data_home = base / "data"

            # 1) Subprocess timeout -> exit 3, UNKNOWN, forbids blind retry/backend switch
            res_timeout = _run_py_script(
                "keil_build.py",
                ["--workspace", str(ws), "--uv4", str(launcher), "--timeout", "0.25", "--json"],
                env_overrides={
                    "FIRMWARE_DEBUG_HOME": str(data_home),
                    "MOCK_UV4_SLEEP": "3.0",
                },
            )
            self.assertEqual(res_timeout.returncode, 3)
            rep_to = json.loads(res_timeout.stdout)
            self.assertEqual(rep_to["status"], "UNKNOWN")
            self.assertEqual(rep_to["buildOutcome"], "unknown")
            self.assertTrue(rep_to["processObservedAliveAtTimeout"])
            self.assertIn("blind-retry", rep_to["forbiddenNextActions"])
            self.assertIn("switch-build-backend", rep_to["forbiddenNextActions"])
            self.assertFalse(rep_to["flashPerformed"])

            # 2) Missing build log even with exit 0 -> UNKNOWN
            res_nolog = _run_py_script(
                "keil_build.py",
                ["--workspace", str(ws), "--uv4", str(launcher), "--json"],
                env_overrides={
                    "FIRMWARE_DEBUG_HOME": str(data_home),
                    "MOCK_UV4_SKIP_LOG": "1",
                },
            )
            self.assertEqual(res_nolog.returncode, 3)
            self.assertEqual(json.loads(res_nolog.stdout)["status"], "UNKNOWN")

    def test_dry_run_never_executes_uv4_and_forbids_flash_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "proj"
            _write_keil_project(
                ws / "app.uvprojx",
                [{"name": "TargetA", "out_dir": ".\\Obj\\"}, {"name": "TargetB", "out_dir": ".\\ObjB\\"}],
            )
            launcher, _ = _create_mock_uv4_launcher(base / "tools")
            sentinel = base / "uv4_was_invoked.txt"
            log_file = ws / "should_not_exist.log"
            data_home = base / "data"

            res = _run_py_script(
                "keil_build.py",
                [
                    "--workspace",
                    str(ws),
                    "--target",
                    "TargetB",
                    "--uv4",
                    str(launcher),
                    "--log-file",
                    str(log_file),
                    "--dry-run",
                    "--json",
                ],
                env_overrides={"FIRMWARE_DEBUG_HOME": str(data_home), "MOCK_UV4_SENTINEL": str(sentinel)},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            rep = json.loads(res.stdout)
            self.assertEqual(rep["status"], "DRY_RUN")
            self.assertFalse(rep["executed"])
            self.assertFalse(rep["flashPerformed"])
            self.assertEqual(rep["targetName"], "TargetB")
            self.assertIn("-t", rep["command"])
            self.assertIn("TargetB", rep["command"])
            self.assertNotIn("-f", rep["command"])
            self.assertFalse(sentinel.exists())
            self.assertFalse(log_file.exists())

            # Flash mode MUST be rejected by CLI and Python API
            res_flash = _run_py_script("keil_build.py", ["--mode", "flash"])
            self.assertEqual(res_flash.returncode, 2)
            code_api, rep_api = keil_build.run_keil_build(workspace=ws, mode="flash")
            self.assertEqual(code_api, 1)
            self.assertEqual(rep_api["status"], "ERROR")

    def test_project_config_alignment_and_station_uv4_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "proj"
            _write_keil_project(
                ws / "MDK" / "fw.uvprojx",
                [
                    {"name": "Bootloader", "out_dir": ".\\BootObj\\"},
                    {"name": "App_Debug", "out_dir": ".\\AppObj\\", "out_name": "app"},
                ],
            )
            proj_cfg = json.loads((REPO_ROOT / "config" / "project.example.json").read_text(encoding="utf-8"))
            proj_cfg["build"]["projectFile"] = "MDK/fw.uvprojx"
            proj_cfg["build"]["targetName"] = "App_Debug"
            proj_cfg_path = ws / "debug" / "project.json"
            proj_cfg_path.parent.mkdir(parents=True)
            proj_cfg_path.write_text(json.dumps(proj_cfg), encoding="utf-8")

            launcher, _ = _create_mock_uv4_launcher(base / "Keil_v5")
            data_home = base / "fw_data"
            (data_home / "stations").mkdir(parents=True)
            station_cfg = json.loads((REPO_ROOT / "config" / "station.example.json").read_text(encoding="utf-8"))
            station_cfg["tools"]["keilPath"] = str(launcher)
            (data_home / "stations" / "bench-01.json").write_text(json.dumps(station_cfg), encoding="utf-8")

            # Resolves target & UV4 via project.json + station.json automatically in dry-run
            code_ok, rep_ok = keil_build.run_keil_build(
                workspace=ws,
                explicit_data_home=str(data_home),
                project_config_path=proj_cfg_path,
                dry_run=True,
            )
            self.assertEqual(code_ok, 0)
            self.assertEqual(rep_ok["status"], "DRY_RUN")
            self.assertEqual(rep_ok["targetName"], "App_Debug")
            self.assertTrue(rep_ok["uv4"]["source"].startswith("station:"))

            # Mismatched target vs project.json -> PROJECT_CONFIG_MISMATCH
            code_bad, rep_bad = keil_build.run_keil_build(
                workspace=ws,
                target_ref="Bootloader",
                explicit_data_home=str(data_home),
                project_config_path=proj_cfg_path,
                dry_run=True,
            )
            self.assertEqual(code_bad, 1)
            self.assertEqual(rep_bad["status"], "PROJECT_CONFIG_MISMATCH")

    def test_p2d1_files_sanitized_no_trailing_whitespace_and_workflow_integrated(self) -> None:
        wf_text = (REPO_ROOT / "skills" / "firmware-debug-workflow" / "SKILL.md").read_text(encoding="utf-8")
        ev_text = (
            REPO_ROOT / "skills" / "firmware-debug-workflow" / "references" / "evidence-routing.md"
        ).read_text(encoding="utf-8")
        self.assertIn("scripts/discover_project.py", wf_text)
        self.assertIn("scripts/keil_build.py", wf_text)
        self.assertIn("buildEngine", wf_text)
        self.assertIn("build != flashed != board-verified", wf_text)
        self.assertIn("scripts/keil_build.py", ev_text)

        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("Copyright (c) 2026 luhao200", notices)
        self.assertIn("zhinkgit/embeddedskills", notices)

        for path in (
            SCRIPTS_DIR / "discover_project.py",
            SCRIPTS_DIR / "keil_build.py",
            Path(__file__),
            REPO_ROOT / "THIRD_PARTY_NOTICES.md",
            REPO_ROOT / "README.md",
            REPO_ROOT / "CHANGELOG.md",
            REPO_ROOT / "docs" / "verification-matrix.md",
        ):
            content = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(content), f"Drive path in {path.name}")
            self.assertIsNone(TRAILING_WS_RE.search(content), f"Trailing whitespace in {path.name}")


if __name__ == "__main__":
    unittest.main()
