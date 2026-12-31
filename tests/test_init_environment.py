"""Offline tests for idempotent first-run environment initialization and dependency checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_gdb_skill_static import TRAILING_WS_RE, WINDOWS_DRIVE_RE  # noqa: E402

REPO_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_external_skills  # noqa: E402
import init_environment  # noqa: E402
import package_skills  # noqa: E402
import validate_configs  # noqa: E402


def _make_fake_tools(root: Path, *, include_gdb: bool = True, include_jlink: bool = True, include_keil: bool = True) -> dict[str, Path]:
    created: dict[str, Path] = {}
    if include_gdb:
        gdb = root / "Arm GNU Toolchain" / "bin" / "arm-none-eabi-gdb.exe"
        gdb.parent.mkdir(parents=True, exist_ok=True)
        gdb.write_bytes(b"")
        created["gdb"] = gdb
    if include_jlink:
        jlink_dir = root / "SEGGER" / "JLink_V900"
        jlink_dir.mkdir(parents=True, exist_ok=True)
        (jlink_dir / "JLink.exe").write_bytes(b"")
        (jlink_dir / "JLinkGDBServerCL.exe").write_bytes(b"")
        created["jlink"] = jlink_dir
    if include_keil:
        keil = root / "Keil_v5" / "UV4" / "UV4.exe"
        keil.parent.mkdir(parents=True, exist_ok=True)
        keil.write_bytes(b"")
        created["keil"] = keil
    return created


class TestInitEnvironment(unittest.TestCase):
    def test_fresh_init_and_idempotent_second_run_preserves_station(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data_home = base / "fw_data"
            tools_root = base / "vendor_tools"
            tools = _make_fake_tools(tools_root)

            def fake_which(cmd: str) -> str | None:
                mapping = {
                    "arm-none-eabi-gdb.exe": str(tools["gdb"]),
                    "arm-none-eabi-gdb": str(tools["gdb"]),
                    "JLink.exe": str(tools["jlink"] / "JLink.exe"),
                    "UV4.exe": str(tools["keil"]),
                }
                return mapping.get(cmd)

            c1, r1 = init_environment.run_init_environment(
                explicit_data_home=str(data_home),
                env={},
                home_dir=base / "user_home",
                which_fn=fake_which,
                search_roots=[],
                registry_reader=lambda _k: [],
            )
            self.assertEqual(c1, 0, msg=r1)
            self.assertEqual(r1["status"], "INITIALIZED_READY")
            self.assertEqual(r1["readinessStatus"], "READY")
            self.assertEqual(r1["station"]["action"], "CREATED")
            for sub in ("stations", "sessions", "logs", "tmp"):
                self.assertEqual(r1["directories"][sub]["action"], "CREATED")
                self.assertTrue((data_home / sub).is_dir())

            st_path = Path(r1["station"]["path"])
            self.assertTrue(st_path.is_file())
            st_cfg = json.loads(st_path.read_text(encoding="utf-8"))
            self.assertEqual(validate_configs.validate_station_config(st_cfg)["errors"], [])
            self.assertEqual(st_cfg["tools"]["gdbPath"], tools["gdb"].resolve().as_posix())
            self.assertEqual(st_cfg["tools"]["jlinkInstallDir"], tools["jlink"].resolve().as_posix())
            self.assertEqual(st_cfg["tools"]["keilPath"], tools["keil"].resolve().as_posix())

            st_cfg["probe"]["speedKHz"] = 1000
            st_cfg["uart"]["port"] = "COM12"
            st_path.write_text(json.dumps(st_cfg, indent=2) + "\n", encoding="utf-8")
            log_file = data_home / "logs" / "preserve-me.log"
            log_file.write_text("history line\n", encoding="utf-8")

            c2, r2 = init_environment.run_init_environment(
                explicit_data_home=str(data_home),
                env={},
                home_dir=base / "user_home",
                which_fn=fake_which,
                search_roots=[],
                registry_reader=lambda _k: [],
            )
            self.assertEqual(c2, 0, msg=r2)
            self.assertEqual(r2["station"]["action"], "REUSED_EXISTING")
            for sub in ("stations", "sessions", "logs", "tmp"):
                self.assertEqual(r2["directories"][sub]["action"], "REUSED")
            reloaded = json.loads(st_path.read_text(encoding="utf-8"))
            self.assertEqual(reloaded["probe"]["speedKHz"], 1000)
            self.assertEqual(reloaded["uart"]["port"], "COM12")
            self.assertEqual(log_file.read_text(encoding="utf-8"), "history line\n")

    def test_preserves_unknown_session_and_legacy_data_dir_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            old_home = base / "legacy-debug-data"
            (old_home / "stations").mkdir(parents=True)
            (old_home / "stations" / "legacy.json").write_text('{"stationId":"legacy"}\n', encoding="utf-8")

            new_home = base / "workspace_root" / "demo-debug-data"
            (new_home / "sessions").mkdir(parents=True)
            unk_file = new_home / "sessions" / "sess-unk-01.json"
            unk_payload = {
                "sessionId": "sess-unk-01",
                "projectId": "p1",
                "stationId": "local-default",
                "boardBinding": {},
                "build": {},
                "operations": {
                    "status": "UNKNOWN",
                    "unknownLock": True,
                    "unknownReason": "Simulated flash timeout",
                },
                "final": {"closed": False},
            }
            unk_text = json.dumps(unk_payload, indent=2) + "\n"
            unk_file.write_text(unk_text, encoding="utf-8")

            code, rep = init_environment.run_init_environment(
                explicit_data_home=str(new_home),
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(code, 0, msg=rep)
            self.assertTrue(rep["allExistingHistoryPreserved"])
            self.assertEqual(rep["existingSessions"]["totalFiles"], 1)
            self.assertEqual(rep["existingSessions"]["unknownSessions"][0]["sessionId"], "sess-unk-01")
            self.assertTrue(any("UNKNOWN" in w for w in rep["warnings"]))
            self.assertEqual(unk_file.read_text(encoding="utf-8"), unk_text)
            self.assertTrue((old_home / "stations" / "legacy.json").is_file())

    def test_dry_run_and_check_perform_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data_home = base / "never_created"

            c_dry, r_dry = init_environment.run_init_environment(
                explicit_data_home=str(data_home),
                dry_run=True,
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_dry, 0, msg=r_dry)
            self.assertEqual(r_dry["status"], "DRY_RUN_PENDING_CONFIG")
            self.assertFalse(r_dry["writesPerformed"])
            self.assertEqual(len(r_dry["plannedCreations"]), 5)
            self.assertIsNotNone(r_dry["station"]["previewDraft"])
            self.assertFalse(data_home.exists())

            c_chk, r_chk = init_environment.run_init_environment(
                explicit_data_home=str(data_home),
                check_only=True,
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_chk, 1)
            self.assertEqual(r_chk["status"], "NOT_INITIALIZED")
            self.assertFalse(r_chk["writesPerformed"])
            self.assertFalse(data_home.exists())

    def test_missing_and_ambiguous_tools_never_fake_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dh1 = base / "dh_missing_all"
            c1, r1 = init_environment.run_init_environment(
                explicit_data_home=str(dh1),
                env={},
                home_dir=base / "home1",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c1, 0)
            self.assertEqual(r1["status"], "INITIALIZED_PENDING_CONFIG")
            self.assertEqual(r1["readinessStatus"], "PENDING_CONFIG")
            dep_names = {d["dependency"]: d["status"] for d in r1["missingDependencies"]}
            self.assertEqual(dep_names["gdb"], "UNCONFIGURED")
            self.assertEqual(dep_names["jlink"], "UNCONFIGURED")
            self.assertEqual(dep_names["keil"], "UNCONFIGURED")
            c_chk, r_chk = init_environment.run_init_environment(
                explicit_data_home=str(dh1),
                check_only=True,
                env={},
                home_dir=base / "home1",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_chk, 1)
            self.assertEqual(r_chk["readinessStatus"], "PENDING_CONFIG")

            multi_segger = base / "multi_segger"
            for ver in ("JLink_V900", "JLink_V910"):
                d = multi_segger / "SEGGER" / ver
                d.mkdir(parents=True)
                (d / "JLink.exe").write_bytes(b"")
            dh2 = base / "dh_multi_jlink"
            c2, r2 = init_environment.run_init_environment(
                explicit_data_home=str(dh2),
                env={},
                home_dir=base / "home2",
                which_fn=lambda _: None,
                search_roots=[multi_segger],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c2, 0)
            self.assertEqual(r2["discoveredTools"]["jlink"]["status"], "AMBIGUOUS")
            self.assertEqual(len(r2["discoveredTools"]["jlink"]["candidates"]), 2)
            self.assertEqual(r2["discoveredTools"]["jlink"]["configuredValue"], "<SEGGER_JLINK_DIR>")
            self.assertEqual(r2["readinessStatus"], "PENDING_CONFIG")

            tools_no_keil = _make_fake_tools(base / "only_gdb_jlink", include_keil=False)
            dh3 = base / "dh_no_keil"
            c3, r3 = init_environment.run_init_environment(
                explicit_data_home=str(dh3),
                env={},
                home_dir=base / "home3",
                which_fn=lambda cmd: str(tools_no_keil["gdb"]) if "gdb" in cmd else None,
                search_roots=[base / "only_gdb_jlink"],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c3, 0, msg=r3)
            self.assertEqual(r3["readinessStatus"], "READY_WITHOUT_KEIL")

    def test_chinese_space_paths_priority_and_conflicts_no_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws = base / "通用 固件 示例"
            ws.mkdir(parents=True)
            local_home = base / "本地 工位 数据"
            env_home = base / "环境 数据 目录"
            explicit_home = base / "显式 数据 目录"

            (ws / ".agents").mkdir()
            (ws / ".agents" / "firmware-debug-env.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "firmwareDebugHome": str(local_home),
                        "defaultStation": "工位 一号",
                    }
                ),
                encoding="utf-8",
            )

            c_env, r_env = init_environment.run_init_environment(
                workspace=ws,
                env={"FIRMWARE_DEBUG_HOME": str(env_home)},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_env, 0)
            self.assertEqual(Path(r_env["dataHome"]["path"]), env_home.resolve())
            self.assertEqual(r_env["dataHome"]["source"], "env")
            self.assertEqual(r_env["station"]["stationId"], "工位 一号")
            self.assertFalse(local_home.exists())

            c_exp, r_exp = init_environment.run_init_environment(
                explicit_data_home=str(explicit_home),
                workspace=ws,
                env={"FIRMWARE_DEBUG_HOME": str(env_home)},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_exp, 0)
            self.assertEqual(Path(r_exp["dataHome"]["path"]), explicit_home.resolve())
            self.assertEqual(r_exp["dataHome"]["source"], "explicit")

            c_conf, r_conf = init_environment.run_init_environment(
                explicit_data_home=str(explicit_home),
                station_id="other-bench",
                workspace=ws,
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_conf, 1)
            self.assertEqual(r_conf["status"], "CONFLICT")
            self.assertEqual(r_conf["conflicts"][0]["code"], "STATION_CONFLICT")
            self.assertFalse((explicit_home / "stations" / "other-bench.json").exists())

            file_blocker = base / "file_not_dir"
            file_blocker.write_text("not a dir\n", encoding="utf-8")
            default_home = base / "user_home" / ".firmware-debug"
            c_blk, r_blk = init_environment.run_init_environment(
                explicit_data_home=str(file_blocker),
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            self.assertEqual(c_blk, 1)
            self.assertEqual(r_blk["code"], "DATA_HOME_PATH_CONFLICT")
            self.assertTrue(r_blk.get("recoveryHint"))
            self.assertFalse(default_home.exists())

            junc_dh = base / "junc_data_home"
            real_target = base / "real_target_dir"
            real_target.mkdir()
            deploy_external_skills._ensure_dir_link(junc_dh, real_target)
            c_junc, r_junc = init_environment.run_init_environment(
                explicit_data_home=str(junc_dh),
                env={},
                home_dir=base / "user_home",
                which_fn=lambda _: None,
                search_roots=[],
                registry_reader=lambda _: [],
            )
            deploy_external_skills._unlink_dir_link(junc_dh)
            self.assertEqual(c_junc, 1)
            self.assertEqual(r_junc["code"], "REPARSE_DATA_HOME_BLOCKED")

    def test_both_portable_packages_run_init_standalone(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dist = base / "dist"
            package_skills.build_packages(dist, skill="all", repo_root=REPO_ROOT, version="1.0.0-rc1")

            for skill_name in ("firmware-debug-gdb", "firmware-debug-workflow"):
                isolated = base / f"host_{skill_name}" / skill_name
                package_skills.install_packages(dist / skill_name, isolated.parent, skill=skill_name, version="1.0.0-rc1")
                dh = base / f"dh_{skill_name}"
                init_py = isolated / "scripts" / "init_environment.py"
                self.assertTrue(init_py.is_file())
                env = os.environ.copy()
                env["PYTHONDONTWRITEBYTECODE"] = "1"

                proc_dry = subprocess.run(
                    [sys.executable, str(init_py), "--data-home", str(dh), "--dry-run", "--json"],
                    cwd=str(isolated),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=20,
                    check=False,
                )
                self.assertEqual(proc_dry.returncode, 0, msg=proc_dry.stdout + proc_dry.stderr)
                self.assertFalse(dh.exists())

                proc_init = subprocess.run(
                    [sys.executable, str(init_py), "--data-home", str(dh), "--json"],
                    cwd=str(isolated),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=20,
                    check=False,
                )
                self.assertEqual(proc_init.returncode, 0, msg=proc_init.stdout + proc_init.stderr)
                payload = json.loads(proc_init.stdout)
                self.assertTrue((dh / "stations" / "local-default.json").is_file())
                self.assertEqual(payload["station"]["action"], "CREATED")
                self.assertFalse((isolated / "scripts" / "__pycache__").exists())

    def test_init_script_and_test_sanitized(self) -> None:
        init_txt = (SCRIPTS_DIR / "init_environment.py").read_text(encoding="utf-8")
        self.assertIsNone(WINDOWS_DRIVE_RE.search(init_txt), "Drive leak in init_environment.py")
        self.assertIsNone(TRAILING_WS_RE.search(init_txt), "Trailing whitespace in init_environment.py")
        self.assertNotIn("app" + "data", init_txt.lower(), "Forbidden legacy path token in init_environment.py")

        self_txt = Path(__file__).read_text(encoding="utf-8")
        self.assertIsNone(WINDOWS_DRIVE_RE.search(self_txt), "Drive leak in test_init_environment.py")
        self.assertIsNone(TRAILING_WS_RE.search(self_txt), "Trailing whitespace in test_init_environment.py")


if __name__ == "__main__":
    unittest.main()
