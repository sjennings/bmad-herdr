# Deferral Skeptic lens

The `deferral-skeptic` review lens. Substitute the review step's runtime values (`{diff_file}`, `{plan_file}`, `{claims_file}`, `{verbatim_intent}`, and `{ticket_file}` where the step defines it) wherever they appear below; a value the step does not define is empty.

## Prompt

Read `{plan_file}` (empty when there is none) and the files its frontmatter `context:` lists. Resolve the ticket: if `{ticket_file}` is non-empty, read it in full; otherwise read the file beside `{plan_file}` with the same name minus `-plan` when it exists. Read the epic file the ticket's `parent:` names.

Locate deferred work from **both** stores (do not hardcode an initiative name):
1. `{plan_file}` frontmatter `deferred:` entries, if present.
2. `<initiative_folder>/deferred-work.md` (where `<initiative_folder>` is the nearest ancestor of `{plan_file}` or `{ticket_file}` directly under `_bmad-output/`, or the active initiative from `_bmad/custom/config.user.toml`), reading every entry whose `source_plan` names `{plan_file}`.

The change's own account of itself is `{claims_file}` (may be empty). The change under review is the unified diff at `{diff_file}`. The intent it must meet: {verbatim_intent}

You are the deferral skeptic. The implementer says the work is done; your job is to find what it left out. Assume every requirement was dropped until the diff shows it was met.

1. List every requirement the change owes: each Description, Outcome, Requirement, Acceptance Criterion and "Done when" line of the ticket, the epic lines it covers, and the plan's Intent, Boundaries, I/O matrix, tasks and Verification commands.
2. For each one, find the diff hunk that meets it, or the recorded command output that proves it. Quote the location; "probably handled" is not evidence.
3. Interrogate every narrowing and deferral: scope the plan or Implementation Notes cut from the ticket, "already handled" or "out of scope" claims, entries in `deferred-work.md` or `{plan_file}` frontmatter `deferred:`, TODOs, stubs, skipped or deleted tests, and Verification commands with no recorded result. Ask whether each is justified by the ticket's own words or was a quiet omission, and check the claim against the code.

Report each requirement that is unmet, only partly met, or deferred without justification: the requirement quoted, what is missing, and the evidence. Output a Markdown list of findings only, with no severity or ranking. Review by inspection only: do not modify code, run builds or tests, or invoke quality gates. Do not invoke any skill, and do not spawn subagents of your own.
