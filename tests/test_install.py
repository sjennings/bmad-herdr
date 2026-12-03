from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from bmad_herdr import cli, install


class InstallTests(unittest.TestCase):
    def test_install_writes_overlays_and_skips_existing_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dry = install.install_overlays(repo, dry_run=True)
            self.assertTrue(dry["ok"])
            self.assertGreaterEqual(len(dry["written"]), 7)
            self.assertFalse((repo / "_bmad" / "custom" / "rules.toml").exists())

            first = install.install_overlays(repo)
            self.assertEqual(len(first["skipped"]), 0)
            rules = repo / "_bmad" / "custom" / "rules.toml"
            self.assertTrue(rules.is_file())
            self.assertIn("bmad-herdr dispatch", rules.read_text(encoding="utf-8"))
            self.assertNotIn("AugustStorm", rules.read_text(encoding="utf-8"))

            rules.write_text("# custom local edit\n", encoding="utf-8")
            second = install.install_overlays(repo)
            self.assertEqual(len(second["written"]), 0)
            self.assertIn(str(rules), second["skipped"])
            self.assertEqual(rules.read_text(encoding="utf-8"), "# custom local edit\n")

            forced = install.install_overlays(repo, force=True)
            self.assertIn(str(rules), forced["written"])
            self.assertIn("bmad-herdr dispatch", rules.read_text(encoding="utf-8"))

    def test_cli_version_and_unknown_command(self) -> None:
        self.assertEqual(cli.main(["--version"]), 0)
        self.assertEqual(cli.main(["--help"]), 0)
        self.assertEqual(cli.main(["bogus"]), 2)

    def test_cli_install_subcommand_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc = cli.main(["install", "--target", tmp, "--dry-run"])
            self.assertEqual(rc, 0)
            # Confirm dry-run wrote nothing.
            self.assertFalse((Path(tmp) / "_bmad").exists())
            rc2 = cli.main(["install", "--target", tmp])
            self.assertEqual(rc2, 0)
            self.assertTrue((Path(tmp) / "_bmad" / "custom" / "lenses" / "external-reviewers.md").is_file())


if __name__ == "__main__":
    unittest.main()
