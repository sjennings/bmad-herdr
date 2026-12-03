# bmad-herdr

Multi-model agent dispatch, verification locking, Linear sync, and run metrics for [BMad 7.x](https://github.com/bmad-code-org/BMAD-METHOD) workflows using [`herdr-core`](https://github.com/herdr-dev/herdr-core) (`hc`) and [`model-runway`](https://github.com/sjennings/model-runway).

`bmad-herdr` moves the shell glue that BMad coordinators otherwise improvise (model picking, pane naming, stall checks, verification locking, Linear state updates, and review telemetry) into tested Python commands. It ships with drop-in `_bmad/custom/` overlays that leave installer-owned BMad skill files untouched.

## Commands

| Command              | What it does                                                                                                                                             |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bmad-herdr dispatch` | Picks models via `model-runway select --json` (excluding the author's family for reviewers), validates CLI model IDs (`claude`, `codex --no-daemon`, `agy`, `pi`), and launches/watches Herdr panes via `hc run --bg` (falling back to non-interactive CLI calls when `$HC_TERMINAL_ID` is unset). Also detects stalls via 40-line screen-tail hashes, checks `git status` for stray reviewer edits, runs `policy-check`, and logs runs to `reports/bmad-metrics/agent-runs.jsonl`. |
| `bmad-herdr verify`   | Extracts commands from a plan's `## Verification` section (or `--cmd`), serializes build-mutating commands, runs independent checks in parallel, kills blocked checks, and returns a JSON verdict. |
| `bmad-herdr linear`   | Moves linked Backlog/Todo Linear issues to `In Progress` on start; on finish, enforces `followup_review_recommended: true` staying in `In Review`, mirrors into the local BMad ticket tree, and never sets `Canceled`. |
| `bmad-herdr metrics`  | Records agent runs and triage verdicts (`record-run`, `record-triage`), summarizes provider reliability, stall rate, and lens precision (`report`), and rotates entries older than 90 days (`prune`). |
| `bmad-herdr install`  | Copies project-agnostic `_bmad/custom/` overlays (`rules.toml`, workflow overrides, `agents/herdr-agents.md`, and `external` / `deferral-skeptic` lenses) into a BMad repository without overwriting existing files unless `--force` is passed. |

## Prerequisites

- Python 3.11+
- [`model-runway`](https://github.com/sjennings/model-runway) on `PATH`
- [`herdr-core`](https://github.com/herdr-dev/herdr-core) (`hc`) on `PATH` (optional; falls back to non-interactive CLI execution when `$HC_TERMINAL_ID` is unset)
- One or more supported agent CLIs (`claude`, `codex`, `agy`, `pi`)

## Installation

No third-party Python dependencies (standard library only):

```sh
# With uv
uv tool install .

# Or editable install for development
pip install -e .
```

## Quick Start

1. Install the `_bmad/custom/` overlays into your BMad repository:

```sh
bmad-herdr install --target /path/to/your-repo
```

2. Validate the overlays with BMad's customization checker:

```sh
python3 _bmad/scripts/resolve_customization.py --skill .agents/skills/bmad-build --check
python3 _bmad/scripts/resolve_customization.py --skill .agents/skills/bmad-code-review --check
```

3. Optionally add `.bmad-herdr.json` at your repository root for project-specific policy rules and build-lock patterns (see [docs/POLICY_CONFIG.md](docs/POLICY_CONFIG.md)).

4. Check model selection:

```sh
bmad-herdr dispatch pick --capability coding --difficulty medium --roles cr-ext
```

## Usage Examples

```sh
# Model picking and agent dispatch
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

# Metrics and retention
bmad-herdr metrics report --root .
bmad-herdr metrics prune --root . --max-age-days 90

# Overlay installation
bmad-herdr install --target /path/to/repo --dry-run
bmad-herdr install --target /path/to/repo
```

## Development

```sh
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```

## License

[MIT](LICENSE) — Copyright (c) 2026 Scott Jennings.
