# External reviewers, picked by quota

The `external` review lens. It runs adversarial reviewers picked by `model-runway` from the user's benchmarks, each in its own model family's CLI via `bmad-herdr dispatch`. Substitute the review step's runtime values (`{diff_file}`, `{plan_file}`, and `{ticket_file}` where the step defines it) wherever they appear below; a value the step does not define is empty.

## How many

- On a **follow-up review pass** (after `patch` or `followup_review_recommended: true`): run **1** external reviewer.
- Otherwise read `risk` from `{plan_file}` frontmatter: `low` runs **1** reviewer, `medium` **2**, `high` **3**. With no plan or no `risk`, run **2**.

## Dispatch and collect

Follow `_bmad/custom/agents/herdr-agents.md` in the project root: include one manifest entry per external reviewer (`role: "cr-ext"`, `lens_id: "external"`, `is_implementer: false`) alongside the other active lenses in a single `bmad-herdr dispatch run` batch, passing `--difficulty <risk>` and `--exclude-provider <author provider>`.

`bmad-herdr dispatch` handles `model-runway` selection, provider cycling, Herdr vs non-Herdr (`-p` / `exec`) fallback, pre/post `git status` verification, stall detection, pane cleanup, and metrics logging.

Label each finding with the provider and model that raised it, head the lens's findings with `pick_report` and any failed reviewer, and report any files listed in `dirty_files`.

## Prompt

You are an adversarial code reviewer from a different model family than the change's author. Read `{ticket_file}`, the ticket the change must satisfy, and `{plan_file}`, the plan holding the intent and acceptance criteria, with the files its frontmatter `context:` lists; either may be empty when there is none. Read `AGENTS.md` at the repository root and in each directory the diff touches; those are the rules. Then read the unified diff at `{diff_file}`, the change under review. Assume the change is wrong until the code shows otherwise. Report unmet acceptance criteria, broken rules, bugs, and missing handling. For each finding give the location, what goes wrong, and evidence checked against the surrounding code. The repository is `<root>`; run git there with `git -C <root>`. Write your findings to `<work dir>/findings.md` as a Markdown list with no severity or ranking; write nothing else anywhere. Review by inspection only: do not modify any file in the repository, run builds or tests, start agents, or read secrets or token files.
