# bmad-herdr

Deterministic multi-model agent orchestration for [BMad 7.x](https://github.com/bmad-code-org/BMAD-METHOD) workflows using [`herdr-core`](https://github.com/herdr-dev/herdr-core) (`hc`) and [`model-runway`](https://github.com/sjennings/model-runway).

Instead of asking a coordinator LLM to improvise fragile shell loops for model selection, pane naming, stall detection, verification locking, Linear state syncing, and review telemetry, `bmad-herdr` moves all of that operational plumbing into tested, deterministic Python commands — paired with drop-in `_bmad/custom/` overlays that never touch installer-owned BMad skill files.

## What's Inside

- **`bmad-herdr dispatch`** — Picks models via `model-runway select --json`, excludes the author's model family for cross-family reviewers, validates CLI model IDs (`claude`, `codex --no-daemon`, `agy`, `pi`), launches/watches Herdr panes (`hc run --bg`, with automatic non-Herdr fallback when `$HC_TERMINAL_ID` is unset), hashes 40-line screen tails to detect stalls, unwraps Herdr's object-shaped `status`, checks `git status` for stray reviewer edits, runs configurable post-implementer policy guardrails (`policy-check`), and logs runs to `reports/bmad-metrics/agent-runs.jsonl`.
- **`bmad-herdr verify`** — Extracts commands from a plan's `## Verification` section (or `--cmd`), serializes build-mutating commands sharing build artifacts, runs independent checks in parallel, kills blocked checks, and emits a compact JSON verdict.
- **`bmad-herdr linear`** — Deterministic `start` / `finish` Linear lifecycle sync that moves Backlog/Todo issues to `In Progress`, enforces `followup_review_recommended: true` staying in `In Review`, mirrors into the local BMad ticket tree, and never moves an issue to `Canceled`.
- **`bmad-herdr metrics`** — Lightweight JSONL ledger (`record-run`, `record-triage`, `report`, `prune`) surfaced in `bmad-retrospective` so you can measure provider reliability, stall rate, and lens triage precision across epics.
- **`bmad-herdr install`** — Installs project-agnostic `_bmad/custom/` overlay templates (`rules.toml`, `bmad-build.toml`, `bmad-build-auto.toml`, `bmad-code-review.toml`, `bmad-retrospective.toml`, `agents/herdr-agents.md`, `lenses/external-reviewers.md`, `lenses/deferral-skeptic.md`) into any BMad repository.

## Prerequisites

- Python 3.11+
- [`model-runway`](https://github.com/sjennings/model-runway) on `PATH` (for quota- and benchmark-aware model selection)
- [`herdr-core`](https://github.com/herdr-dev/herdr-core) (`hc`) on `PATH` (optional — falls back to non-interactive CLI execution when `$HC_TERMINAL_ID` is unset)
- One or more supported agent CLIs (`claude`, `codex`, `agy`, `pi`)

## Installation

Zero runtime dependencies (Python standard library only):

```sh
# With uv
uv tool install .

# Or editable install for development
pip install -e .
```

## Quick Start

1. Install the BMad customization overlays into your BMad repository:

```sh
bmad-herdr install --target /path/to/your-repo
```

2. Validate the installed overlays with BMad's own customization checker:

```sh
python3 _bmad/scripts/resolve_customization.py --skill .agents/skills/bmad-build --check
python3 _bmad/scripts/resolve_customization.py --skill .agents/skills/bmad-code-review --check
```

3. Optionally add a `.bmad-herdr.json` in your repository root for project-specific policy guardrails and build-lock patterns (see [docs/POLICY_CONFIG.md](docs/POLICY_CONFIG.md)).

4. Smoke-test model selection:

```sh
bmad-herdr dispatch pick --capability coding --difficulty medium --roles cr-ext
```

## Commands

```sh
# Model picking & agent dispatch
bmad-herdr dispatch pick --capability coding --difficulty medium --roles cr-ext,cr-edge
bmad-herdr dispatch run --root . --role impl --implementer --difficulty medium --prompt-file /tmp/prompt.md
bmad-herdr dispatch watch --state /tmp/bmad-dispatch-.../state.json
bmad-herdr dispatch send-patch --state /tmp/bmad-dispatch-.../state.json --message-file /tmp/patch.md
bmad-herdr dispatch close --state /tmp/bmad-dispatch-.../state.json
bmad-herdr dispatch policy-check --root . --baseline HEAD~1

# Verification
bmad-herdr verify --plan path/to/plan.md --root .
bmad-herdr verify --cmd "pytest" --root .

# Linear lifecycle sync
bmad-herdr linear start --ref <ticket-ref> --root .
bmad-herdr linear finish --plan path/to/plan.md --root .

# Metrics & retention
bmad-herdr metrics report --root .
bmad-herdr metrics prune --root . --max-age-days 90

# Install overlays
bmad-herdr install --target /path/to/repo --dry-run
bmad-herdr install --target /path/to/repo
```

## Development

```sh
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```

## License

[MIT](LICENSE) — Copyright (c) 2026 Scott Jennings.
