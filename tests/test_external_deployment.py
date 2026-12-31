"""Offline tests for external Skill deployment, hardlink sync/detachment detection, and local-env."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_external_skills  # noqa: E402
import firmware_debug_paths  # noqa: E402


def _make_fake_agent_repo(root: Path) -> tuple[Path, Path]:
    skills_dir = root / "skills"
    scripts_dir = root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "helper_stub.py").write_text("print('ok')\n", encoding="utf-8")

    for name in ("firmware-debug-workflow", "firmware-debug-gdb"):
        sdir = skills_dir / name
        refs = sdir / "references"
        refs.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(f"# {name}\nversion: 1\n", encoding="utf-8")
        (refs / "ref.md").write_text(f"ref for {name}\n", encoding="utf-8")
    return skills_dir, scripts_dir


class TestExternalDeploymentAndSync(unittest.TestCase):
    def test_deploy_hardlink_sync_atomic_detach_and_directory_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_agent = base / "agent_repo"
            target_repo = base / "target_fw"
            (target_repo / ".git" / "info").mkdir(parents=True)

            data_home = base / "debug_data"
            stations = data_home / "stations"
            stations.mkdir(parents=True)
            (stations / "bench-cm4.json").write_text('{"stationId": "bench-cm4"}\n', encoding="utf-8")

            skills_dir, scripts_dir = _make_fake_agent_repo(fake_agent)

            code, rep = deploy_external_skills.deploy_external_repo(
                target_repo,
                firmware_debug_home=str(data_home),
                default_station="bench-cm4",
                skills_src_dir=skills_dir,
                scripts_src_dir=scripts_dir,
            )
            self.assertEqual(code, 0)
            self.assertEqual(rep["status"], "DEPLOYED")
            self.assertEqual(rep["hardlinkedFilesCount"], 4)
            self.assertIn("/.agents/\n", (target_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8"))

            linked_helper = target_repo / ".agents" / "scripts" / "helper_stub.py"
            self.assertTrue(linked_helper.is_file())
            self.assertFalse((target_repo / ".agents" / "scripts").is_file())
            self.assertEqual(
                (target_repo / ".agents" / "scripts").resolve(strict=True),
                scripts_dir.resolve(strict=True),
            )

            v_code, v_rep = deploy_external_skills.verify_external_repo(
                target_repo, skills_src_dir=skills_dir, scripts_src_dir=scripts_dir
            )
            self.assertEqual(v_code, 0)
            self.assertEqual(v_rep["status"], "OK")
            self.assertTrue(v_rep["envResolution"]["stationExists"])
            self.assertEqual(v_rep["envResolution"]["dataHomeSource"], "local-env")

            (scripts_dir / "new_tool.py").write_text("VALUE = 42\n", encoding="utf-8")
            self.assertEqual(
                (target_repo / ".agents" / "skills" / "firmware-debug-gdb" / "scripts" / "new_tool.py").read_text(
                    encoding="utf-8"
                ),
                "VALUE = 42\n",
            )

            wf_src = skills_dir / "firmware-debug-workflow" / "SKILL.md"
            with wf_src.open("w", encoding="utf-8") as fh:
                fh.write("# firmware-debug-workflow\nversion: 2\n")
            v_stale_code, v_stale = deploy_external_skills.verify_external_repo(
                target_repo, skills_src_dir=skills_dir, scripts_src_dir=scripts_dir
            )
            self.assertEqual(v_stale_code, 1)
            self.assertEqual(v_stale["status"], "SYNC_NEEDED")
            self.assertEqual(
                (target_repo / ".agents" / "skills" / "firmware-debug-workflow" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "# firmware-debug-workflow\nversion: 2\n",
            )
            self.assertTrue(any(i["code"] == "MANIFEST_STALE" for i in v_stale["issues"]))

            code_re, _ = deploy_external_skills.deploy_external_repo(
                target_repo,
                firmware_debug_home=str(data_home),
                default_station="bench-cm4",
                skills_src_dir=skills_dir,
                scripts_src_dir=scripts_dir,
            )
            self.assertEqual(code_re, 0)

            gdb_src = skills_dir / "firmware-debug-gdb" / "SKILL.md"
            same_content = gdb_src.read_bytes()
            tmp_new = skills_dir / "firmware-debug-gdb" / "SKILL.md.tmp"
            tmp_new.write_bytes(same_content)
            os.replace(tmp_new, gdb_src)

            v_det_code, v_det = deploy_external_skills.verify_external_repo(
                target_repo, skills_src_dir=skills_dir, scripts_src_dir=scripts_dir
            )
            self.assertEqual(v_det_code, 1)
            self.assertEqual(v_det["status"], "SYNC_NEEDED")
            self.assertTrue(any(i["code"] == "HARDLINK_DETACHED" for i in v_det["issues"]))

            deploy_external_skills.deploy_external_repo(
                target_repo,
                firmware_debug_home=str(data_home),
                default_station="bench-cm4",
                skills_src_dir=skills_dir,
                scripts_src_dir=scripts_dir,
            )
            v_ok_code, v_ok = deploy_external_skills.verify_external_repo(
                target_repo, skills_src_dir=skills_dir, scripts_src_dir=scripts_dir
            )
            self.assertEqual(v_ok_code, 0)
            self.assertEqual(v_ok["status"], "OK")

    def test_local_env_priority_and_even_utf8_plus_gbk_decode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "ext_ws"
            sub = ws / "project" / "src"
            sub.mkdir(parents=True)
            data_home = base / "local_data"
            (data_home / "stations").mkdir(parents=True)
            (data_home / "stations" / "s1.json").write_text("{}\n", encoding="utf-8")

            env_file = ws / ".agents" / "firmware-debug-env.json"
            env_file.parent.mkdir(parents=True)
            env_file.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "firmwareDebugHome": str(data_home),
                        "defaultStation": "s1",
                    }
                ),
                encoding="utf-8",
            )

            h_path, h_src = firmware_debug_paths.resolve_firmware_debug_home(env={}, workspace_dir=sub)
            self.assertEqual(h_src, "local-env")
            self.assertEqual(h_path, data_home.resolve(strict=False))

            st_path, st_src = firmware_debug_paths.discover_station_path(env={}, workspace_dir=sub)
            self.assertEqual(st_src, "local-env:defaultStation")
            self.assertEqual(st_path, (data_home / "stations" / "s1.json").resolve(strict=False))

            override_home = base / "session_home"
            h_env, src_env = firmware_debug_paths.resolve_firmware_debug_home(
                env={"FIRMWARE_DEBUG_HOME": str(override_home)},
                workspace_dir=sub,
            )
            self.assertEqual(src_env, "env")
            self.assertEqual(h_env, override_home.resolve(strict=False))

            # Even count of UTF-8 Chinese chars mixed with GBK line must NOT decode as GBK mojibake
            mixed = "中文混合测试\n".encode("utf-8") + "成功: 已终止进程\r\n".encode("gbk")
            decoded = firmware_debug_paths.decode_process_output(mixed)
            self.assertIn("中文混合测试", decoded)
            self.assertIn("成功: 已终止进程", decoded)

    def test_deploy_script_and_test_sanitized(self) -> None:
        for path in (SCRIPTS_DIR / "deploy_external_skills.py", Path(__file__)):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(WINDOWS_DRIVE_RE.search(text), f"Drive path in {path.name}")
            self.assertIsNone(TRAILING_WS_RE.search(text), f"Trailing whitespace in {path.name}")


if __name__ == "__main__":
    unittest.main()
