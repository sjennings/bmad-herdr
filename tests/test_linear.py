"""Unit tests for bmad_herdr.linear."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from bmad_herdr import linear as ls


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class LinearSyncTests(unittest.TestCase):
    def test_start_moves_todo_to_in_progress_assigns_me_and_mirrors(self) -> None:
        calls: list[list[str]] = []
        mirror_inputs: list[str] = []
        view_calls = 0

        def fake_runner(argv: list[str], *, input_text: str | None = None, **_: object) -> subprocess.CompletedProcess[str]:
            nonlocal view_calls
            calls.append(argv)
            if "find" in argv:
                return _cp(stdout=json.dumps({"ref": "2.1", "folder": "_bmad-output/i/epic-x", "tracker_id": "AUG-118"}))
            if argv[:4] == ["linear", "--no-input", "issue", "view"]:
                view_calls += 1
                if view_calls == 1:
                    return _cp(stdout=json.dumps({"state": {"name": "Todo"}, "assignee": None}))
                return _cp(stdout=json.dumps({"state": {"name": "In Progress"}, "assignee": {"displayName": "Scott"}}))
            if "mirror" in argv:
                mirror_inputs.append(input_text or "")
                return _cp()
            if "status" in argv:
                return _cp(stdout=" M _bmad-output/i/epic-x/tickets/story-a.md\n")
            return _cp()

        res = ls.sync_start(Path("."), "2.1", runner=fake_runner)
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "updated")
        upd = [c for c in calls if c[:4] == ["linear", "--no-input", "issue", "update"]][0]
        self.assertIn("--assignee", upd)
        self.assertIn("@me", upd)
        self.assertEqual(json.loads(mirror_inputs[0])[0]["assignee"], "Scott")

    def test_finish_holds_in_review_when_followup_review_recommended_is_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "story-plan.md"
            plan.write_text(
                "---\nstatus: built\nreview: thorough\nfollowup_review_recommended: true\nticket: '2.1'\n---\n# Plan\n",
                encoding="utf-8",
            )
            updated_states: list[str] = []

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if "find" in argv:
                    return _cp(stdout=json.dumps({"ref": "2.1", "folder": "epic-x", "tracker_id": "AUG-118"}))
                if argv[:4] == ["linear", "--no-input", "issue", "view"]:
                    return _cp(stdout=json.dumps({"state": {"name": "In Progress"}}))
                if argv[:4] == ["linear", "--no-input", "issue", "update"]:
                    updated_states.append(argv[argv.index("--state") + 1])
                    return _cp()
                if "status" in argv:
                    return _cp(stdout="")
                return _cp()

            res = ls.sync_finish(root, plan, runner=fake_runner)
            self.assertTrue(res["ok"])
            self.assertTrue(res["held_by_followup_review"])
            self.assertEqual(updated_states, ["In Review"])

    def test_finish_moves_to_done_when_reviewed_clean_and_no_followup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "story-plan.md"
            plan.write_text(
                "---\nstatus: built\nreview: quick\nfollowup_review_recommended: false\nticket: '2.2'\n---\n# Plan\n",
                encoding="utf-8",
            )
            updated_states: list[str] = []

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if "find" in argv:
                    return _cp(stdout=json.dumps({"ref": "2.2", "folder": "epic-x", "tracker_id": "AUG-124"}))
                if argv[:4] == ["linear", "--no-input", "issue", "view"]:
                    return _cp(stdout=json.dumps({"state": {"name": "In Progress"}}))
                if argv[:4] == ["linear", "--no-input", "issue", "update"]:
                    updated_states.append(argv[argv.index("--state") + 1])
                    return _cp()
                if "status" in argv:
                    return _cp(stdout="")
                return _cp()

            res = ls.sync_finish(root, plan, runner=fake_runner)
            self.assertTrue(res["ok"])
            self.assertFalse(res["held_by_followup_review"])
            self.assertEqual(updated_states, ["Done"])

    def test_finish_never_touches_canceled_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "story-plan.md"
            plan.write_text("---\nstatus: built\nreview: thorough\nticket: '2.3'\n---\n", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                calls.append(argv)
                if "find" in argv:
                    return _cp(stdout=json.dumps({"ref": "2.3", "folder": "epic-x", "tracker_id": "AUG-123"}))
                if argv[:4] == ["linear", "--no-input", "issue", "view"]:
                    return _cp(stdout=json.dumps({"state": {"name": "Canceled"}}))
                return _cp()

            res = ls.sync_finish(root, plan, runner=fake_runner)
            self.assertEqual(res["action"], "unchanged")
            self.assertFalse(any(c[:4] == ["linear", "--no-input", "issue", "update"] for c in calls))


if __name__ == "__main__":
    unittest.main()
