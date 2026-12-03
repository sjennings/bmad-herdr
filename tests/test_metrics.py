"""Unit tests for bmad_herdr.metrics."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest

from bmad_herdr import metrics as m


class MetricsTests(unittest.TestCase):
    def test_record_triage_and_report_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / "_bmad-output/i/tickets/epic-foo/tickets/story-x-plan.md"
            plan.parent.mkdir(parents=True)
            plan.write_text(
                """---
status: built
risk: medium
route: full
review: thorough
lenses_ran: [external, deferral-skeptic]
followup_review_recommended: false
ticket: '1.1'
---
# Plan

## Review Triage Log

### 2026-12-02 — Review pass
- verdicts: 3 findings — high 1, medium 0, low 1, false 1, maybe-false 0
- findings:
  - `high` `patch` Missing guard — fixed in commit abc
  - `low` `reject` Nitpick — skipped
  - `false` `reject` Not reachable — checked callers
""",
                encoding="utf-8",
            )
            first = m.record_triage_from_plan(root, plan)
            self.assertEqual(first["recorded"], 1)
            # Re-recording same plan is idempotent.
            second = m.record_triage_from_plan(root, plan)
            self.assertEqual(second["recorded"], 0)

            m.append_agent_run(
                root,
                {"epic": "epic-foo", "role": "cr-ext", "provider": "codex", "duration_s": 42.5, "outcome": "ok"},
            )
            rep = m.build_report(root, epic="epic-foo")
            self.assertEqual(rep["triage_passes_count"], 1)
            self.assertEqual(rep["triage_totals"]["high"], 1)
            self.assertEqual(rep["precision_pct"], 66.7)
            md = m.format_markdown_report(rep)
            self.assertIn("codex", md)
            self.assertIn("66.7%", md)

    def test_prune_rolls_old_entries_into_archive_without_touching_sibling_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sibling = root / "reports/important-balance-report.md"
            sibling.parent.mkdir(parents=True)
            sibling.write_text("keep me", encoding="utf-8")

            m.append_agent_run(
                root,
                {"timestamp": "2025-01-01T00:00:00Z", "role": "cr-ext", "provider": "codex", "duration_s": 30.0, "outcome": "ok"},
            )
            m.append_agent_run(
                root,
                {"timestamp": "2026-12-01T00:00:00Z", "role": "cr-ext", "provider": "claude", "duration_s": 20.0, "outcome": "ok"},
            )

            now = dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc)
            stats = m.prune_metrics(root, keep_days=90, now=now)
            self.assertEqual(stats["pruned_agent_runs"], 1)
            self.assertEqual(stats["kept_agent_runs"], 1)
            self.assertEqual(sibling.read_text(encoding="utf-8"), "keep me")

            archive = json.loads((root / "reports/bmad-metrics/archive-summary.json").read_text(encoding="utf-8"))
            self.assertEqual(archive["pruned_agent_runs"], 1)
            self.assertEqual(archive["by_provider"]["codex"]["runs"], 1)


if __name__ == "__main__":
    unittest.main()
