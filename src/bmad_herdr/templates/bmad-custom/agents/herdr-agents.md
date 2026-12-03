# Herdr agents, dispatched deterministically

How Build's implementer and every review lens run: `bmad-herdr dispatch` handles `model-runway` model picking, CLI model-name validation (`claude`, `codex --no-daemon`, `agy`, `pi`), Herdr pane naming (`<=32` chars), prompt staging, direct `hc run --bg` launches (or non-Herdr fallback when `$HC_TERMINAL_ID` is unset), deterministic check-in stall detection, pane cleanup, pre/post `git status` checks, and metrics logging to `reports/bmad-metrics/agent-runs.jsonl`.

## Run a single implementer

Write the substituted implementer prompt to a temp file, then run:

```bash
bmad-herdr dispatch run --root <root> --role impl --implementer --difficulty <risk> --mode <interactive|unattended> --ticket "<ref>" --route "<route>" --prompt-file <prompt.md>
```

- Report the `pick_report` line from the JSON result (role, provider, model, band, remaining %, runway).
- Keep the returned `state_file` until Build finishes.
- On **`patch`** findings, write the patch message to a temp file and re-engage the live implementer pane:
  `bmad-herdr dispatch send-patch --state <state_file> --message-file <patch.md>`
- On a **`bad_plan`** loopback (before reverting and re-deriving), close the old implementer pane so the fresh re-derivation never anchors on reverted state:
  `bmad-herdr dispatch close --state <state_file>`
- At Build completion, close the implementer pane the same way.

## Run a review batch (all active lenses together)

Write one JSON manifest file listing every active lens (one object per reviewer: `{"role": "cr-<id>", "lens_id": "<id>", "prompt_file": "<abs prompt path>", "is_implementer": false}` — repeat `cr-ext` for 1–3 external reviewers), then launch and watch them all together:

```bash
bmad-herdr dispatch run --root <root> --manifest <manifest.json> --difficulty <risk> --exclude-provider <author-provider> --mode <interactive|unattended> --ticket "<ref>" --pass-num <pass>
```

- Pass `--models <provider:id,...>` when the invocation explicitly names models.
- Pass `--exclude-provider` set to the implementer's provider (or `claude` when this session implemented it) so reviewers come from different model families.
- `bmad-herdr dispatch` automatically overrides any `"Return your findings as text in your final message"` instruction so every lens writes `<work dir>/findings.md`, runs Codex with `--no-daemon --sandbox read-only`, checks stalls every 5 minutes (up to 30 minutes max) via screen-tail hashes without dumping pane text into coordinator context, closes finished reviewers immediately, and checks `git status` before and after.

## Handling `needs_input`

If `run`, `watch`, or `send-patch` returns `{"status": "needs_input", ...}`:

- **`reason: "message"`**: End your current tool call so the child's `<hc from="...">` message is delivered in your next turn. Answer with `hc send <name> "<answer>"` from the ticket, plan, and diff (asking the user only for decisions that are theirs), then resume:
  `bmad-herdr dispatch watch --state <state_file>`
- **`reason: "blocked"`** (interactive mode only): Inspect `blocked[].screen_tail`, answer with `hc send <name> "<answer>"` (never `--force`; ask the user only when what it waits for is theirs), then resume `watch --state <state_file>`.
- In **`unattended`** mode (`bmad-build-auto`), `bmad-herdr dispatch` never waits for a human: a blocked agent is killed immediately and reported with `outcome: "blocked"`.

## Policy guardrail (after implementation or patches)

Before review (and after review patches), verify repository policy guardrails (configured in `.bmad-herdr.json`) deterministically:

```bash
bmad-herdr dispatch policy-check --root <root> --baseline <baseline_revision>
```

Fix any reported violation before continuing.
