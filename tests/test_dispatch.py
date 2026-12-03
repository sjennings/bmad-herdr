"""Unit tests for bmad_herdr.dispatch."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from bmad_herdr import dispatch as hd


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


SAMPLE_QUOTA = {
    "selected": {
        "provider": "codex",
        "id": "gpt-6.1-terra",
        "band": "surplus",
        "effective": {"effectivePercentRemaining": 99, "runway": {"status": "through_reset"}},
    },
    "fallbacks": [
        {
            "provider": "claude",
            "id": "claude-sonnet-5-5",
            "band": "surplus",
            "effective": {"effectivePercentRemaining": 60, "runway": {"status": "through_reset"}},
        },
        {
            "provider": "agy",
            "id": "gemini-hydrogen",
            "band": "surplus",
            "effective": {"effectivePercentRemaining": 90, "runway": {"status": "through_reset"}},
        },
        {
            "provider": "kimi",
            "id": "kimi-k3.1",
            "band": "on_pace",
            "effective": {"effectivePercentRemaining": 75, "runway": {"status": "projected_exhaustion"}},
        },
    ],
}


class HerdrDispatchTests(unittest.TestCase):
    def test_sanitize_herdr_name_stays_within_32_chars_and_valid_charset(self) -> None:
        name = hd.sanitize_herdr_name("cr-intent-alignment", "opencode-go", suffix="abcdef")
        self.assertLessEqual(len(name), 32)
        self.assertRegex(name, r"^[a-z0-9_-]{1,32}$")
        self.assertTrue(name.startswith("cr-intent-"))
        self.assertTrue(name.endswith("-abcdef"))

    def test_codex_always_uses_no_daemon_and_read_only_for_reviewers(self) -> None:
        rev_argv = hd.build_cli_argv("codex", "gpt-6.1-terra", "hello", is_implementer=False, interactive=True)
        self.assertIn("--no-daemon", rev_argv)
        self.assertIn("--sandbox", rev_argv)
        self.assertIn("read-only", rev_argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", rev_argv)

        impl_argv = hd.build_cli_argv("codex", "gpt-6.1-terra", "hello", is_implementer=True, interactive=True)
        self.assertIn("--no-daemon", impl_argv)
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", impl_argv)

    def test_select_candidates_excludes_author_family_validates_agy_and_maps_pi(self) -> None:
        def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            if argv[:2] == ["model-runway", "select"]:
                return _cp(stdout=json.dumps(SAMPLE_QUOTA))
            if argv == ["agy", "models"]:
                # gemini-4-hydrogen-high is absent -> agy should be skipped cleanly.
                return _cp(stdout="gemini-4-neon-high\n")
            if argv[:2] == ["pi", "--list-models"]:
                return _cp(stdout="kimi-coding/k3.1-pro\n")
            return _cp()

        res = hd.select_candidates(
            roles=["cr-edge", "cr-vgap", "cr-ext"],
            exclude_provider="codex",
            runner=fake_runner,
        )
        self.assertTrue(res["ok"])
        providers = [p["provider"] for p in res["picks"]]
        self.assertNotIn("codex", providers)
        self.assertEqual(providers[:2], ["claude", "kimi"])
        self.assertEqual(res["picks"][1]["cli_model"], "kimi-coding/k3.1-pro")
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(res["skipped"][0]["provider"], "agy")

    def test_watch_returns_immediately_on_message_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "p.md"
            prompt_file.write_text("Review <root>", encoding="utf-8")

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if argv[:2] == ["model-runway", "select"]:
                    return _cp(stdout=json.dumps(SAMPLE_QUOTA))
                if argv[:2] == ["git", "-C"]:
                    return _cp(stdout="")
                if argv[:2] == ["hc", "run"]:
                    return _cp(stdout=json.dumps({"id": "t9", "first_message": {"sent": True}}))
                if argv[:2] == ["hc", "wait"]:
                    return _cp(stdout=json.dumps({"reason": "message"}))
                if argv[:2] == ["hc", "get"]:
                    return _cp(stdout=json.dumps({"state": "live", "status": "working"}))
                return _cp()

            launched = hd.launch_batch(
                root=root,
                specs=[{"role": "cr-ext", "prompt_file": str(prompt_file), "is_implementer": False}],
                use_herdr=True,
                parent="t1",
                skip_model_validation=True,
                runner=fake_runner,
            )
            self.assertTrue(launched["ok"])
            res = hd.watch_batch(Path(launched["state_file"]), runner=fake_runner)
            self.assertEqual(res["status"], "needs_input")
            self.assertEqual(res["reason"], "message")

    def test_watch_reaps_reviewer_whose_herdr_status_object_says_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "p.md"
            prompt_file.write_text("Review <root>", encoding="utf-8")
            state: dict[str, Path] = {}

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if argv[:2] == ["model-runway", "select"]:
                    return _cp(stdout=json.dumps(SAMPLE_QUOTA))
                if argv[:2] == ["git", "-C"]:
                    return _cp(stdout="")
                if argv[:2] == ["hc", "run"]:
                    return _cp(stdout=json.dumps({"id": "t11", "first_message": {"sent": True}}))
                if argv[:2] == ["hc", "wait"]:
                    return _cp(stdout=json.dumps({"reason": "message"}))
                if argv[:2] == ["hc", "get"]:
                    agent = json.loads(state["file"].read_text(encoding="utf-8"))["agents"][0]
                    Path(agent["output_file"]).write_text("- a finding", encoding="utf-8")
                    return _cp(stdout=json.dumps({"state": "live", "status": {"app": "claude-code", "state": "done", "msg": "ok"}}))
                return _cp()

            launched = hd.launch_batch(
                root=root,
                specs=[{"role": "cr-ext", "prompt_file": str(prompt_file), "is_implementer": False}],
                use_herdr=True,
                parent="t1",
                skip_model_validation=True,
                runner=fake_runner,
            )
            state["file"] = Path(launched["state_file"])
            res = hd.watch_batch(state["file"], runner=fake_runner)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["agents"][0]["outcome"], "ok")

    def test_watch_detects_stall_by_unchanged_screen_hash_and_kills_pane(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "p.md"
            prompt_file.write_text("Review <root>", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                calls.append(argv)
                if argv[:2] == ["model-runway", "select"]:
                    return _cp(stdout=json.dumps(SAMPLE_QUOTA))
                if argv[:2] == ["git", "-C"]:
                    return _cp(stdout="")
                if argv[:2] == ["hc", "run"]:
                    return _cp(stdout=json.dumps({"id": "t9", "first_message": {"sent": True}}))
                if argv[:2] == ["hc", "wait"]:
                    return _cp(stdout=json.dumps({"reason": "timeout"}))
                if argv[:2] == ["hc", "get"]:
                    return _cp(stdout=json.dumps({"state": "live", "status": "working"}))
                if argv[:2] == ["hc", "read"]:
                    return _cp(stdout="same frozen screen output")
                return _cp()

            launched = hd.launch_batch(
                root=root,
                specs=[{"role": "cr-ext", "prompt_file": str(prompt_file), "is_implementer": False}],
                use_herdr=True,
                parent="t1",
                skip_model_validation=True,
                runner=fake_runner,
            )
            res = hd.watch_batch(Path(launched["state_file"]), runner=fake_runner)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["agents"][0]["outcome"], "stall")
            self.assertTrue(any(c[:2] == ["hc", "kill"] for c in calls))
            self.assertTrue(any(c[:2] == ["hc", "rm"] for c in calls))
            metrics_file = root / "reports/bmad-metrics/agent-runs.jsonl"
            self.assertTrue(metrics_file.is_file())

    def test_watch_kills_blocked_agent_in_unattended_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "p.md"
            prompt_file.write_text("Implement <root>", encoding="utf-8")

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if argv[:2] == ["model-runway", "select"]:
                    return _cp(stdout=json.dumps(SAMPLE_QUOTA))
                if argv[:2] == ["git", "-C"]:
                    return _cp(stdout="")
                if argv[:2] == ["hc", "run"]:
                    return _cp(stdout=json.dumps({"id": "t10", "first_message": {"sent": True}}))
                if argv[:2] == ["hc", "wait"]:
                    return _cp(stdout=json.dumps({"reason": "blocked"}))
                if argv[:2] == ["hc", "get"]:
                    return _cp(stdout=json.dumps({"state": "live", "status": {"app": "codex", "state": "blocked"}}))
                if argv[:2] == ["hc", "read"]:
                    return _cp(stdout="Allow tool execution? [y/n]")
                return _cp()

            launched = hd.launch_batch(
                root=root,
                specs=[{"role": "impl", "prompt_file": str(prompt_file), "is_implementer": True}],
                mode="unattended",
                use_herdr=True,
                parent="t1",
                skip_model_validation=True,
                runner=fake_runner,
            )
            res = hd.watch_batch(Path(launched["state_file"]), runner=fake_runner)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["agents"][0]["outcome"], "blocked")

    def test_policy_check_enforces_repo_config_and_installer_owned_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".bmad-herdr.json").write_text(
                json.dumps(
                    {
                        "policy": {
                            "protected_paths": ["docs/design/"],
                            "forbidden_paths": ["secrets/"],
                            "forbidden_patterns": [
                                {
                                    "rule": "no-ui-in-core",
                                    "path_prefixes": ["src/core/"],
                                    "extensions": [".ts"],
                                    "regex": r"^\s*import\s+.*from\s+['\"].*ui",
                                    "message": "Core layer must not import UI",
                                }
                            ],
                        }
                    }
                ),
                encoding="utf-8",
            )
            core_ts = root / "src/core/bad.ts"
            core_ts.parent.mkdir(parents=True)
            core_ts.write_text("import { widget } from '../ui/widget';\n", encoding="utf-8")

            def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
                if "diff" in argv:
                    return _cp(
                        stdout=(
                            "docs/design/spec.md\n"
                            "secrets/key.pem\n"
                            "src/core/bad.ts\n"
                            ".agents/skills/bmad-build/SKILL.md\n"
                        )
                    )
                if "ls-files" in argv:
                    return _cp(stdout="")
                return _cp()

            res = hd.run_policy_check(root, runner=fake_runner)
            self.assertFalse(res["ok"])
            rules = {v["rule"] for v in res["violations"]}
            self.assertIn("protected-path", rules)
            self.assertIn("forbidden-path", rules)
            self.assertIn("no-ui-in-core", rules)
            self.assertIn("installer-owned-bmad", rules)


if __name__ == "__main__":
    unittest.main()
