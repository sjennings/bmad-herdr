"""Unit tests for bmad_herdr.verify."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest

from bmad_herdr import verify as vr


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class VerifyRunnerTests(unittest.TestCase):
    def test_extract_verification_commands_parses_fences_and_bullets(self) -> None:
        plan = """# Plan
## Tasks
- Do work

## Verification
```bash
# build first
cargo build --workspace
pnpm test
```
- `python3 tools/check_lint.py`

## Implementation Notes
- done
"""
        cmds = vr.extract_verification_commands(plan)
        self.assertEqual(
            cmds,
            [
                "cargo build --workspace",
                "pnpm test",
                "python3 tools/check_lint.py",
            ],
        )

    def test_requires_build_lock_classifies_mutating_vs_readonly(self) -> None:
        self.assertTrue(vr.requires_build_lock("dotnet build App.sln -warnaserror"))
        self.assertTrue(vr.requires_build_lock("cargo test --workspace"))
        self.assertTrue(vr.requires_build_lock("pnpm run build"))
        self.assertFalse(vr.requires_build_lock("python3 -m unittest discover -s tests"))
        self.assertFalse(vr.requires_build_lock("ruff check src/"))
        custom = vr._compile_lock_patterns([r"run-engine-tests\.sh\b"])
        self.assertTrue(vr.requires_build_lock("bash scripts/run-engine-tests.sh", custom))

    def test_evaluate_verdict_fails_on_result_fail_even_with_exit_zero(self) -> None:
        passed, verdict = vr.evaluate_verdict(0, "running...\nRESULT: FAIL\n")
        self.assertFalse(passed)
        self.assertEqual(verdict, "RESULT: FAIL")

        passed2, verdict2 = vr.evaluate_verdict(0, "all good\nRESULT: PASS\n")
        self.assertTrue(passed2)
        self.assertEqual(verdict2, "RESULT: PASS")

    def test_herdr_verification_kills_blocked_program_and_cleans_up_pane(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            if argv[:2] == ["hc", "run"]:
                return _cp(stdout=json.dumps({"id": "t5"}))
            if argv[:2] == ["hc", "wait"]:
                return _cp(stdout=json.dumps({"reason": "blocked"}))
            if argv[:2] == ["hc", "get"]:
                return _cp(stdout=json.dumps({"state": "live", "status": {"app": "dotnet", "state": "blocked"}}))
            if argv[:2] == ["hc", "read"]:
                return _cp(stdout="Press Enter to continue:")
            return _cp()

        res = vr.run_verification(
            ["dotnet build App.sln -warnaserror"],
            root=Path("."),
            slug="t-1",
            use_herdr=True,
            runner=fake_runner,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["checks"][0]["verdict"], "blocked waiting for input")
        self.assertTrue(any(c[:2] == ["hc", "kill"] for c in calls))
        self.assertTrue(any(c[:2] == ["hc", "rm"] for c in calls))


if __name__ == "__main__":
    unittest.main()
