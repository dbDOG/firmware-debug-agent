#!/usr/bin/env python3
"""Static validation for public Skill manifest, .gitignore hygiene, public docs, and generic demo example."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import validate_configs  # noqa: E402

SKILLS_JSON = REPO_ROOT / ".agents" / "skills.json"
GITIGNORE = REPO_ROOT / ".gitignore"
DEMO_ROOT = REPO_ROOT / "examples" / "generic-cm4-demo"

WIN_DRIVE_RE = re.compile(r"\b[A-Za-z]:" + r"\\")
TRAILING_WS_RE = re.compile(r"[ \t]+$", re.MULTILINE)


class TestPublicDeploymentDocsAndDemo(unittest.TestCase):
    """Validate portable public Skill manifest, hygiene, and generic Cortex-M4 demo configs."""

    def test_project_level_skills_manifest_clean_and_portable(self) -> None:
        self.assertTrue(SKILLS_JSON.is_file(), msg=".agents/skills.json must exist")
        raw = SKILLS_JSON.read_text(encoding="utf-8")
        self.assertIsNone(WIN_DRIVE_RE.search(raw))
        data = json.loads(raw)
        self.assertEqual(data.get("entries"), [{"path": "skills"}])

    def test_gitignore_excludes_local_agent_skills_and_binaries(self) -> None:
        gitignore_text = GITIGNORE.read_text(encoding="utf-8")
        for expected in ("/.agents/skills/", "*.axf", "*.hex", "*.bin", "*.log", ".firmware-debug/"):
            self.assertIn(expected, gitignore_text)

    def test_public_docs_and_generic_cm4_demo_configs_valid(self) -> None:
        docs_to_check = [
            REPO_ROOT / "LICENSE",
            REPO_ROOT / "README.md",
            REPO_ROOT / "CHANGELOG.md",
            REPO_ROOT / "CONTRIBUTING.md",
            REPO_ROOT / "SECURITY.md",
            REPO_ROOT / "docs" / "installation.md",
            REPO_ROOT / "docs" / "dependencies.md",
            REPO_ROOT / "docs" / "usage.md",
            REPO_ROOT / "docs" / "verification-matrix.md",
            REPO_ROOT / "docs" / "mcp-compatibility.md",
            REPO_ROOT / "docs" / "safety.md",
            REPO_ROOT / "docs" / "troubleshooting.md",
            DEMO_ROOT / "README.md",
            DEMO_ROOT / "src" / "main.c",
        ]
        for doc in docs_to_check:
            self.assertTrue(doc.is_file(), msg=f"Missing public doc {doc}")
            text = doc.read_text(encoding="utf-8")
            self.assertIsNone(WIN_DRIVE_RE.search(text), msg=f"Windows drive path leaked in {doc}")
            self.assertIsNone(TRAILING_WS_RE.search(text), msg=f"Trailing whitespace in {doc}")

        # Validate all three generic-cm4-demo target profiles and demo station template
        station_data = json.loads((DEMO_ROOT / "station.demo.json").read_text(encoding="utf-8"))
        self.assertEqual(validate_configs.validate_station_config(station_data)["errors"], [])
        for profile_name in ("rev-a-app.json", "rev-a-boot.json", "rev-b-app.json"):
            pdata = json.loads((DEMO_ROOT / "debug" / "targets" / profile_name).read_text(encoding="utf-8"))
            self.assertEqual(
                validate_configs.validate_project_config(pdata)["errors"],
                [],
                msg=f"Demo profile {profile_name} failed validation",
            )


if __name__ == "__main__":
    unittest.main()
