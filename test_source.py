# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from build_source import FILES, NAME, build


class SourceArchive(unittest.TestCase):
    def fixture(self, files=FILES):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("# synthetic")
        return root

    def test_exact_inventory(self):
        root = self.fixture()
        for name in ("echo.jpg", "echo.gif", "echo_long_memory.json", "echo_dreams.json", "echo_mnema_light.sqlite3", "echo_mnema_light.sqlite3-journal", ".env"):
            (root / name).write_text("excluded")
        with zipfile.ZipFile(build(root)) as z:
            expected = ("LICENSE", "NOTICE", "COMMERCIAL-LICENSING.md", "LICENSE-MEDIA.txt", "README.md", "CHANGELOG.md", "requirements.txt", "echo.py", "mnema_light.py",
                            "echo_app/__init__.py", "echo_app/config.py", "echo_app/provider.py", "echo_app/prompts.py", "echo_app/estimate.py",
                            "echo_app/sessions.py", "echo_app/commands.py", "echo_app/claims.py", "echo_app/background.py", "echo_app/routes.py",
                            "echo_app/web/chat.html", "echo_app/web/chat.css", "echo_app/web/chat.js", "echo_app/web/memory.html", "echo_app/web/face.svg",
                            "build_source.py", "test_source.py", "test_mnema_light.py", "test_echo_memory.py",
                            "SOPHROMETIS.md",
                            "echo_app/sl08.py",
                            "echo_app/sl10_policy.py",
                            "echo_app/sl11.py",
                            "qualification/echo_memory_smoke.py",
                            "qualification/guard_api_smoke.py",
                            "qualification/tests/__init__.py",
                            "qualification/tests/test_context_resources.py",
                            "qualification/tests/test_core.py",
                            "qualification/tests/test_evidence.py",
                            "qualification/tests/test_guard.py",
                            "qualification/tests/test_sl07_adversarial.py",
                            "release_checks.py",
                            "sl08_checks.py",
                            "sl10_checks.py",
                            "sl11_checks.py",
                            "sophrometis_light/__init__.py",
                            "sophrometis_light/adapters/__init__.py",
                            "sophrometis_light/adapters/mistikguard.py",
                            "sophrometis_light/adapters/mnema.py",
                            "sophrometis_light/adapters/openai_text.py",
                            "sophrometis_light/context.py",
                            "sophrometis_light/contracts.py",
                            "sophrometis_light/evidence.py",
                            "sophrometis_light/governor.py",
                            "sophrometis_light/orchestrator.py",
                            "sophrometis_light/resources.py",
                            "verify_sl08.sh",
                       )
            self.assertEqual(z.namelist(), [NAME + "/" + name for name in expected])
            self.assertIsNone(z.testzip())

    def test_version_is_the_same_everywhere(self):
        self.assertEqual(NAME, "Echo_Mnema_Light_0.4.0_SL_0.8.1_preview")
        here = Path(__file__).parent
        for name, text in (("echo.py", "Echo v0.4.0 "), ("README.md", "release-v0.4.0-"),
                           ("README.md", "In version 0.4.0,"), ("README.md", NAME + ".zip"),
                           ("CHANGELOG.md", "## v0.4.0 ")):
            with self.subTest(name=name, text=text):
                self.assertIn(text, (here / name).read_text(encoding="utf-8"))
        self.assertNotIn("## Unreleased", (here / "CHANGELOG.md").read_text(encoding="utf-8"))

    def test_identical_contents_across_directories(self):
        self.assertEqual(build(self.fixture()).read_bytes(), build(self.fixture()).read_bytes())

    def test_no_overwrite(self):
        root = self.fixture()
        build(root)
        with self.assertRaises(FileExistsError):
            build(root)

    def test_missing_license(self):
        root = self.fixture()
        (root / "LICENSE").unlink()
        with self.assertRaises(ValueError):
            build(root)

    def test_symlink_refused(self):
        root = self.fixture()
        (root / "echo.py").unlink()
        try:
            (root / "echo.py").symlink_to(root / "NOTICE")
        except OSError:
            self.skipTest("System does not allow symlinks")
        with self.assertRaises(ValueError):
            build(root)

    def test_files_in_subfolders_keep_their_path(self):
        files = ("a.py", "app/web/b.js")
        with patch("build_source.FILES", files):
            with zipfile.ZipFile(build(self.fixture(files))) as z:
                self.assertEqual(z.namelist(), [NAME + "/a.py", NAME + "/app/web/b.js"])

    def test_linked_subfolder_refused(self):
        root, other = self.fixture(), self.fixture(("b.js",))
        try:
            (root / "app").symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("System does not allow symlinks")
        with patch("build_source.FILES", ("app/b.js",)), self.assertRaises(ValueError):
            build(root)
