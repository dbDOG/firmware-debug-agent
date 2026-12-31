"""Offline tests for self-contained ordinary-file Skill packaging, install, verify, protected update, and detach."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_external_skills  # noqa: E402
import package_skills  # noqa: E402


def _run_py_b(script_path: Path, args: list[str], cwd: Path, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-B", str(script_path), *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def _write_minimal_fw_workspace(root: Path, data_home: Path) -> tuple[Path, Path, Path]:
    ws = root / "fw_ws"
    (ws / "Core" / "Src").mkdir(parents=True)
    (ws / "Core" / "Src" / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    (ws / "Objects").mkdir(parents=True)
    (ws / "Objects" / "app.bin").write_bytes(b"\x00\x00\x00\x20\x01\x01\x00\x08" + b"\xff" * 64)

    uvprojx = ws / "app.uvprojx"
    uvprojx.write_text(
        "<Project><Targets><Target><TargetName>App_V1</TargetName>"
        "<TargetOption><TargetCommonOption><OutputDirectory>.\\Objects\\</OutputDirectory>"
        "<OutputName>app</OutputName><CreateExecutable>1</CreateExecutable></TargetCommonOption></TargetOption>"
        "</Target></Targets></Project>\n",
        encoding="utf-8",
    )

    proj_cfg = ws / "debug" / "project.json"
    proj_cfg.parent.mkdir(parents=True)
    proj_cfg.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "projectId": "portable-test",
                "target": {"device": "GENERIC_CM4", "architecture": "cortex-m4"},
                "build": {
                    "system": "keil",
                    "projectFile": "app.uvprojx",
                    "targetName": "App_V1",
                    "imageRole": "app",
                    "symbolFile": "Objects/app.axf",
                    "flashArtifact": "Objects/app.bin",
                },
                "flash": {
                    "owner": "serial-agent-keil",
                    "defaultFlashAllowed": True,
                    "allowedRanges": [{"name": "app_flash", "start": "0x08000000", "size": "0x00040000"}],
                    "protectedRanges": [],
                    "requireVerify": True,
                },
                "evidence": {"channels": ["uart"], "prefer": ["uart"]},
                "debug": {
                    "defaultIntent": "preserve-attach",
                    "allowAutoReset": False,
                    "haltSafetyPolicy": "confirm-before-halt",
                    "exitPolicy": "leave-halted",
                },
                "binding": {
                    "workspaceRoot": ws.resolve().as_posix(),
                    "projectConfigPath": "debug/project.json",
                    "keilProjectFile": "app.uvprojx",
                    "targetName": "App_V1",
                    "device": "GENERIC_CM4",
                    "imageRole": "app",
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    tools_stub = root / "tools_stub"
    tools_stub.mkdir(parents=True, exist_ok=True)
    gdb_stub = tools_stub / "arm-none-eabi-gdb.exe"
    keil_stub = tools_stub / "UV4.exe"
    gdb_stub.write_bytes(b"")
    keil_stub.write_bytes(b"")
    stations = data_home / "stations"
    stations.mkdir(parents=True, exist_ok=True)
    station_cfg = stations / "bench-sim.json"
    station_cfg.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "stationId": "bench-sim",
                "probe": {"provider": "jlink", "interface": "SWD", "speedKHz": 4000, "selection": "auto-if-single"},
                "uart": {"port": "COM9", "baudRate": 115200},
                "tools": {
                    "jlinkInstallDir": tools_stub.resolve().as_posix(),
                    "gdbPath": gdb_stub.resolve().as_posix(),
                    "keilPath": keil_stub.resolve().as_posix(),
                },
                "preflight": {
                    "requireOfficialProbe": False,
                    "requireSerialNumber": False,
                    "allowUnknownHardwareVersion": True,
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return ws, proj_cfg, station_cfg


class TestPortableSkillPackaging(unittest.TestCase):
    def test_build_package_hygiene_and_per_skill_contents(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "dist"
            code, rep = package_skills.build_packages(dist, skill="all", repo_root=REPO_ROOT, version="1.2.3-test")
            self.assertEqual(code, 0)
            self.assertEqual(rep["status"], "BUILT")
            self.assertEqual(len(rep["packages"]), 2)

            wf_pkg = dist / "firmware-debug-workflow"
            gdb_pkg = dist / "firmware-debug-gdb"
            self.assertTrue((wf_pkg / "scripts" / "keil_build.py").is_file())
            self.assertTrue((wf_pkg / "scripts" / "check_flash_image.py").is_file())
            self.assertTrue((wf_pkg / "scripts" / "init_environment.py").is_file())
            self.assertFalse((gdb_pkg / "scripts" / "keil_build.py").exists())
            self.assertFalse((gdb_pkg / "scripts" / "check_flash_image.py").exists())
            self.assertTrue((gdb_pkg / "scripts" / "session_record.py").is_file())
            self.assertTrue((gdb_pkg / "scripts" / "init_environment.py").is_file())
            self.assertTrue((gdb_pkg / "README.md").is_file())
            self.assertTrue((wf_pkg / "README.md").is_file())
            self.assertTrue((gdb_pkg / "config" / "station.example.json").is_file())

            # Zero __pycache__, hardlinks, or reparse points; zero Windows drive hardcodes or trailing whitespace
            for pkg_dir in (wf_pkg, gdb_pkg):
                for cur_root, dirs, files in os.walk(pkg_dir, followlinks=False):
                    self.assertNotIn("__pycache__", dirs)
                    for fname in files:
                        fpath = Path(cur_root) / fname
                        self.assertFalse(fname.endswith((".pyc", ".pyo")))
                        self.assertFalse(package_skills.is_reparse_point(fpath))
                        self.assertEqual(os.lstat(fpath).st_nlink, 1)
                        if fname.endswith((".md", ".py", ".json")) and fname != ".skill-manifest.json":
                            txt = fpath.read_text(encoding="utf-8")
                            self.assertIsNone(WINDOWS_DRIVE_RE.search(txt), f"Drive leak in {fpath.as_posix()}")
                            self.assertIsNone(TRAILING_WS_RE.search(txt), f"Trailing whitespace in {fpath.as_posix()}")

            v_code, v_rep = package_skills.verify_packages(dist, skill="all")
            self.assertEqual(v_code, 0, msg=v_rep)
            self.assertEqual(v_rep["status"], "OK")

    def test_single_skill_standalone_execution_in_isolated_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dist = base / "dist"
            install_root = base / "portable_host_skills"
            package_skills.build_packages(dist, skill="all", repo_root=REPO_ROOT, version="1.2.3-test")

            c_inst, r_inst = package_skills.install_packages(dist, install_root, skill="all", version="1.2.3-test")
            self.assertEqual(c_inst, 0, msg=r_inst)

            data_home = base / "debug_data"
            ws, proj_cfg, station_cfg = _write_minimal_fw_workspace(base, data_home)
            env_vars = {"FIRMWARE_DEBUG_HOME": str(data_home)}

            # Copy ONLY firmware-debug-gdb to an unrelated directory to prove true single-Skill portability
            isolated_gdb = base / "another_machine" / "firmware-debug-gdb"
            shutil.copytree(install_root / "firmware-debug-gdb", isolated_gdb)
            gdb_scripts = isolated_gdb / "scripts"

            p_val = _run_py_b(
                gdb_scripts / "validate_configs.py",
                ["--project", str(proj_cfg), "--station", str(station_cfg), "--json"],
                cwd=isolated_gdb,
                env_extra=env_vars,
            )
            self.assertEqual(p_val.returncode, 0, msg=p_val.stdout + p_val.stderr)

            p_st = _run_py_b(
                gdb_scripts / "check_station.py",
                ["--station", "bench-sim", "--project", str(proj_cfg), "--intent", "probe-test", "--json"],
                cwd=isolated_gdb,
                env_extra=env_vars,
            )
            self.assertEqual(p_st.returncode, 0, msg=p_st.stdout + p_st.stderr)

            p_sess = _run_py_b(
                gdb_scripts / "session_record.py",
                [
                    "--json",
                    "create",
                    "--workspace",
                    str(ws),
                    "--project",
                    str(proj_cfg),
                    "--station",
                    "bench-sim",
                    "--intent",
                    "probe-test",
                ],
                cwd=isolated_gdb,
                env_extra=env_vars,
            )
            self.assertEqual(p_sess.returncode, 0, msg=p_sess.stdout + p_sess.stderr)
            sid = json.loads(p_sess.stdout)["session"]["sessionId"]

            p_img_missing = _run_py_b(
                gdb_scripts / "session_record.py",
                [
                    "--json",
                    "record-image-check",
                    "--session",
                    sid,
                    "--image",
                    str(ws / "Objects" / "app.bin"),
                    "--project",
                    str(proj_cfg),
                ],
                cwd=isolated_gdb,
                env_extra=env_vars,
            )
            self.assertNotEqual(p_img_missing.returncode, 0)
            self.assertEqual(json.loads(p_img_missing.stdout)["code"], "MISSING_WORKFLOW_HELPER")

            # Standalone firmware-debug-workflow runs workflow-specific discover + check_flash_image cleanly
            wf_scripts = install_root / "firmware-debug-workflow" / "scripts"
            p_disc = _run_py_b(
                wf_scripts / "discover_project.py",
                ["--workspace", str(ws), "--project-config", str(proj_cfg), "--json"],
                cwd=install_root / "firmware-debug-workflow",
                env_extra=env_vars,
            )
            self.assertEqual(p_disc.returncode, 0, msg=p_disc.stdout + p_disc.stderr)

            p_chk = _run_py_b(
                wf_scripts / "check_flash_image.py",
                ["--image", str(ws / "Objects" / "app.bin"), "--project", str(proj_cfg), "--base-address", "0x08000000", "--json"],
                cwd=install_root / "firmware-debug-workflow",
                env_extra=env_vars,
            )
            self.assertEqual(p_chk.returncode, 0, msg=p_chk.stdout + p_chk.stderr)

    def test_protected_update_preserves_local_edits_and_independence_from_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            fake_repo = base / "repo"
            shutil.copytree(REPO_ROOT / "skills", fake_repo / "skills")
            shutil.copytree(
                REPO_ROOT / "scripts",
                fake_repo / "scripts",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            shutil.copytree(REPO_ROOT / "config", fake_repo / "config")

            dest = base / "user_home" / ".agents" / "skills"
            backup_dir = base / "backups"

            c_inst, _ = package_skills.install_packages(fake_repo, dest, skill="firmware-debug-gdb", version="1.0.0")
            self.assertEqual(c_inst, 0)

            installed_readme = dest / "firmware-debug-gdb" / "README.md"
            src_skill = fake_repo / "skills" / "firmware-debug-gdb" / "SKILL.md"
            installed_skill = dest / "firmware-debug-gdb" / "SKILL.md"

            # Verify installed copy has an independent inode from source
            self.assertNotEqual(os.lstat(src_skill).st_ino, os.lstat(installed_skill).st_ino)
            orig_src_text = src_skill.read_text(encoding="utf-8")
            installed_skill.write_text(orig_src_text + "\n<!-- local edit -->\n", encoding="utf-8")
            self.assertEqual(src_skill.read_text(encoding="utf-8"), orig_src_text)

            # Reset local SKILL.md via install --force, then simulate real v1.0.0 -> v1.1.0 update
            package_skills.install_packages(fake_repo, dest, skill="firmware-debug-gdb", version="1.0.0", force=True)
            installed_readme.write_text("# USER CUSTOM NOTES\nDo not clobber\n", encoding="utf-8")
            (dest / "firmware-debug-gdb" / "user-extra.txt").write_text("keep me\n", encoding="utf-8")

            # Advance source repo SKILL.md for v1.1.0
            src_skill.write_text(orig_src_text + "\n<!-- upstream v1.1.0 -->\n", encoding="utf-8")

            c_upd, r_upd = package_skills.update_packages(
                fake_repo,
                dest,
                skill="firmware-debug-gdb",
                version="1.1.0",
                force=False,
                backup_dir=backup_dir,
            )
            self.assertEqual(c_upd, 2, msg=r_upd)
            self.assertEqual(r_upd["status"], "UPDATED_WITH_PRESERVED_MODIFICATIONS")
            skill_rep = r_upd["skills"][0]
            self.assertIn("SKILL.md", skill_rep["updatedFiles"])
            self.assertIn("README.md", skill_rep["preservedModifiedFiles"])
            self.assertIn("user-extra.txt", skill_rep["preservedExtraFiles"])
            self.assertIn("USER CUSTOM NOTES", installed_readme.read_text(encoding="utf-8"))
            self.assertIn("upstream v1.1.0", installed_skill.read_text(encoding="utf-8"))

            # Forced update backs up modified README.md before overwriting
            c_force, r_force = package_skills.update_packages(
                fake_repo,
                dest,
                skill="firmware-debug-gdb",
                version="1.1.0",
                force=True,
                backup_dir=backup_dir,
            )
            self.assertEqual(c_force, 0, msg=r_force)
            self.assertEqual(r_force["status"], "UPDATED")
            bkp_entries = r_force["skills"][0]["backedUpFiles"]
            self.assertTrue(any(item["file"] == "README.md" for item in bkp_entries))
            bkp_file = Path(bkp_entries[0]["backupPath"])
            self.assertTrue(bkp_file.is_file())
            self.assertIn("USER CUSTOM NOTES", bkp_file.read_text(encoding="utf-8"))
            self.assertEqual((dest / "firmware-debug-gdb" / "user-extra.txt").read_text(encoding="utf-8"), "keep me\n")

            c_ver, v_rep = package_skills.verify_packages(dest, skill="firmware-debug-gdb")
            self.assertEqual(c_ver, 0, msg=v_rep)

    def test_refuse_install_over_reparse_point_and_safe_legacy_detach(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            target_fw = base / "fw_repo"
            (target_fw / "firmware").mkdir(parents=True)
            (target_fw / "firmware" / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
            (target_fw / "debug").mkdir(parents=True)
            (target_fw / "debug" / "project.json").write_text('{"schemaVersion": 1}\n', encoding="utf-8")

            third_party = target_fw / ".agents" / "skills" / "third-party-skill"
            third_party.mkdir(parents=True)
            (third_party / "SKILL.md").write_text("# Keep intact\n", encoding="utf-8")

            data_home = base / "debug_data"
            (data_home / "stations").mkdir(parents=True)
            (data_home / "stations" / "s1.json").write_text('{"stationId":"s1"}\n', encoding="utf-8")

            fake_repo = base / "fake_agent"
            shutil.copytree(REPO_ROOT / "skills", fake_repo / "skills")
            shutil.copytree(
                REPO_ROOT / "scripts",
                fake_repo / "scripts",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

            c_dep, _ = deploy_external_skills.deploy_external_repo(
                target_fw,
                firmware_debug_home=str(data_home),
                default_station="s1",
                skills_src_dir=fake_repo / "skills",
                scripts_src_dir=fake_repo / "scripts",
            )
            self.assertEqual(c_dep, 0)

            # Attempting package_skills.install over Junction at .agents/scripts/.. would be blocked cleanly
            fake_install_dest = base / "global_dest"
            fake_install_dest.mkdir(parents=True)
            link_dst = fake_install_dest / "firmware-debug-gdb"
            deploy_external_skills._ensure_dir_link(link_dst, REPO_ROOT / "skills" / "firmware-debug-gdb")
            c_blk, r_blk = package_skills.install_packages(REPO_ROOT, fake_install_dest, skill="firmware-debug-gdb", force=True)
            self.assertEqual(c_blk, 1)
            self.assertEqual(r_blk["code"], "REPARSE_TARGET_EXISTS")
            deploy_external_skills._unlink_dir_link(link_dst)

            # Detach removes only self-deployed Skill files & Junctions while keeping firmware, debug/, skills.json, and 3rd-party
            c_det, r_det = deploy_external_skills.detach_external_repo(target_fw)
            self.assertEqual(c_det, 0, msg=r_det)
            self.assertFalse((target_fw / ".agents" / "scripts").exists())
            self.assertFalse((target_fw / ".agents" / "skills" / "firmware-debug-workflow").exists())
            self.assertFalse((target_fw / ".agents" / "skills" / "firmware-debug-gdb").exists())
            self.assertTrue((third_party / "SKILL.md").is_file())
            self.assertTrue((target_fw / ".agents" / "skills.json").is_file())
            self.assertTrue((target_fw / "debug" / "project.json").is_file())
            self.assertTrue((target_fw / "firmware" / "main.c").is_file())
            self.assertTrue((fake_repo / "scripts" / "package_skills.py").is_file())
            env_after = json.loads((target_fw / ".agents" / "firmware-debug-env.json").read_text(encoding="utf-8"))
            self.assertEqual(env_after["deploymentMode"], "global-user-skills")
            self.assertEqual(env_after["defaultStation"], "s1")

    def test_packaging_files_sanitized(self) -> None:
        for path in (SCRIPTS_DIR / "package_skills.py", SCRIPTS_DIR / "deploy_external_skills.py", Path(__file__)):
            txt = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(txt), f"Drive leak in {path.name}")
            self.assertIsNone(TRAILING_WS_RE.search(txt), f"Trailing whitespace in {path.name}")


if __name__ == "__main__":
    unittest.main()
