#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Deterministic Linear lifecycle sync for BMad builds.

Replaces brittle multi-step LLM prose in activation_steps_append / on_complete:
- `start`: moves Backlog/Todo linked issue to In Progress (+ @me if unassigned),
  reads back, mirrors into the local ticket tree, and commits the leaf file.
- `finish`: reads {plan_file} frontmatter (`status`, `review`,
  `followup_review_recommended`) and `git status --short`; forces In Review
  whenever `followup_review_recommended: true`, review is `none`, or the working
  tree has uncommitted reviewed changes; never moves an issue to Canceled.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable

from .metrics import parse_simple_frontmatter

TERMINAL_STATES = frozenset({"done", "canceled", "cancelled", "duplicate"})
STARTABLE_STATES = frozenset({"backlog", "todo"})


def default_runner(
    argv: list[str],
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        input=input_text,
        capture_output=True,
        text=True,
        env=env,
    )


def _linear_env() -> dict[str, str]:
    env = dict(os.environ)
    env["LINEAR_IGNORE_ENV_FILE"] = "1"
    return env


def _parse_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _extract_state_name(issue: dict[str, Any]) -> str:
    state = issue.get("state")
    if isinstance(state, dict):
        return str(state.get("name") or "").strip()
    if isinstance(state, str):
        return state.strip()
    return str(issue.get("stateName") or "").strip()


def _extract_assignee_name(issue: dict[str, Any]) -> str | None:
    assignee = issue.get("assignee")
    if isinstance(assignee, dict):
        name = assignee.get("displayName") or assignee.get("name") or assignee.get("email")
        return str(name).strip() if name else None
    if isinstance(assignee, str) and assignee.strip():
        return assignee.strip()
    return None


def _tickets_find(
    root: Path,
    ref: str,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[dict[str, Any] | None, str | None]:
    proc = runner(
        ["uv", "run", str(root / "_bmad/method/scripts/tickets.py"), "--project-root", str(root), "find", ref],
        cwd=root,
    )
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout or f"tickets.py find failed (exit {proc.returncode})").strip()
    data = _parse_json(proc.stdout)
    if not isinstance(data, dict):
        return None, "tickets.py find returned invalid JSON"
    return data, None


def _linear_view(
    root: Path,
    tracker_id: str,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[dict[str, Any] | None, str | None]:
    proc = runner(
        ["linear", "--no-input", "issue", "view", tracker_id, "--json", "--no-download", "--no-comments"],
        cwd=root,
        env=_linear_env(),
    )
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout or f"linear issue view failed (exit {proc.returncode})").strip()
    data = _parse_json(proc.stdout)
    if not isinstance(data, dict):
        return None, "linear issue view returned invalid JSON"
    return data, None


def _mirror_and_commit(
    root: Path,
    folder: str,
    payload: list[dict[str, Any]],
    commit_msg: str,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[bool, str | None]:
    mirror_proc = runner(
        ["uv", "run", str(root / "_bmad/method/scripts/tickets.py"), "--project-root", str(root), "mirror", folder],
        cwd=root,
        input_text=json.dumps(payload, ensure_ascii=False),
    )
    if mirror_proc.returncode != 0:
        return False, (mirror_proc.stderr or mirror_proc.stdout or "tickets.py mirror failed").strip()

    status_proc = runner(["git", "-C", str(root), "status", "--short", "--", folder], cwd=root)
    changed_files: list[str] = []
    for line in (status_proc.stdout or "").splitlines():
        if len(line) >= 4:
            rel = line[3:].strip()
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            if rel:
                changed_files.append(rel)

    if not changed_files:
        return True, None

    add_proc = runner(["git", "-C", str(root), "add", "--", *changed_files], cwd=root)
    if add_proc.returncode != 0:
        return False, (add_proc.stderr or "git add failed").strip()

    commit_proc = runner(["git", "-C", str(root), "commit", "-m", commit_msg, "--", *changed_files], cwd=root)
    if commit_proc.returncode != 0:
        return False, (commit_proc.stderr or commit_proc.stdout or "git commit failed").strip()
    return True, None


def sync_start(
    root: Path,
    ref: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    found, err = _tickets_find(root, ref, runner)
    if err or not found:
        return {"ok": False, "action": "error", "warning": err or "ticket not found"}

    tracker_id = str(found.get("tracker_id") or "").strip()
    ticket_ref = str(found.get("ref") or ref)
    folder = str(found.get("folder") or "").strip()
    if not tracker_id:
        return {"ok": True, "action": "skipped", "reason": "no tracker_id", "ref": ticket_ref}

    issue, err = _linear_view(root, tracker_id, runner)
    if err or not issue:
        return {"ok": False, "action": "linear_error", "tracker_id": tracker_id, "warning": err}

    current_state = _extract_state_name(issue)
    assignee = _extract_assignee_name(issue)
    if current_state.lower() not in STARTABLE_STATES:
        return {
            "ok": True,
            "action": "unchanged",
            "tracker_id": tracker_id,
            "state": current_state,
            "assignee": assignee,
            "summary_line": f"Linear {tracker_id} left at {current_state}.",
        }

    update_cmd = ["linear", "--no-input", "issue", "update", tracker_id, "--state", "In Progress"]
    if not assignee:
        update_cmd.extend(["--assignee", "@me"])
    upd = runner(update_cmd, cwd=root, env=_linear_env())
    if upd.returncode != 0:
        return {
            "ok": False,
            "action": "linear_error",
            "tracker_id": tracker_id,
            "warning": (upd.stderr or upd.stdout or "linear issue update failed").strip(),
        }

    refreshed, err = _linear_view(root, tracker_id, runner)
    if err or not refreshed:
        return {"ok": False, "action": "linear_error", "tracker_id": tracker_id, "warning": err}

    final_state = _extract_state_name(refreshed) or "In Progress"
    final_assignee = _extract_assignee_name(refreshed)
    mirror_entry: dict[str, Any] = {"ref": ticket_ref, "tracker_status": "in-progress"}
    if final_assignee:
        mirror_entry["assignee"] = final_assignee

    mirrored, m_err = _mirror_and_commit(
        root,
        folder,
        [mirror_entry],
        f"chore(tickets): mirror {tracker_id} In Progress",
        runner,
    )
    return {
        "ok": mirrored,
        "action": "updated" if mirrored else "mirror_error",
        "tracker_id": tracker_id,
        "state": final_state,
        "assignee": final_assignee,
        "warning": m_err,
        "summary_line": f"Linear {tracker_id} moved to {final_state}.",
    }


def _has_uncommitted_changes(
    root: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> list[str]:
    proc = runner(["git", "-C", str(root), "status", "--short"], cwd=root)
    dirty: list[str] = []
    for line in (proc.stdout or "").splitlines():
        if line.strip():
            dirty.append(line.strip())
    return dirty


def sync_finish(
    root: Path,
    plan_path: Path,
    *,
    ref_override: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    resolved_plan = plan_path if plan_path.is_absolute() else (root / plan_path)
    if not resolved_plan.is_file():
        return {"ok": False, "action": "error", "warning": f"plan not found: {resolved_plan}"}

    fm = parse_simple_frontmatter(resolved_plan.read_text(encoding="utf-8"))
    plan_status = str(fm.get("status") or "").strip().lower()
    if plan_status != "built":
        return {
            "ok": True,
            "action": "skipped",
            "reason": f"plan status is '{plan_status}', not 'built'",
            "summary_line": f"Linear unchanged (plan status: {plan_status or 'unset'}).",
        }

    lookup_ref = ref_override or str(fm.get("ticket") or "").strip()
    if not lookup_ref:
        stem = resolved_plan.stem
        lookup_ref = stem[:-5] if stem.endswith("-plan") else stem

    found, err = _tickets_find(root, lookup_ref, runner)
    if err or not found:
        return {"ok": False, "action": "error", "warning": err or "ticket not found"}

    tracker_id = str(found.get("tracker_id") or "").strip()
    ticket_ref = str(found.get("ref") or lookup_ref)
    folder = str(found.get("folder") or "").strip()
    if not tracker_id:
        return {"ok": True, "action": "skipped", "reason": "no tracker_id", "ref": ticket_ref}

    review_mode = str(fm.get("review") or "").strip().lower()
    followup_recommended = bool(fm.get("followup_review_recommended", False))
    dirty_lines = _has_uncommitted_changes(root, runner)

    held_by_followup = False
    if followup_recommended:
        target_state = "In Review"
        mirror_status = "review"
        held_by_followup = True
    elif review_mode in ("quick", "thorough") and not dirty_lines:
        target_state = "Done"
        mirror_status = "done"
    else:
        target_state = "In Review"
        mirror_status = "review"

    issue, err = _linear_view(root, tracker_id, runner)
    if err or not issue:
        return {"ok": False, "action": "linear_error", "tracker_id": tracker_id, "warning": err}

    current_state = _extract_state_name(issue)
    cur_lower = current_state.lower()
    if cur_lower in TERMINAL_STATES or (cur_lower == "in review" and target_state == "In Review"):
        note = " (held at In Review: followup_review_recommended is true)" if held_by_followup else ""
        return {
            "ok": True,
            "action": "unchanged",
            "tracker_id": tracker_id,
            "state": current_state,
            "target_state": target_state,
            "held_by_followup_review": held_by_followup,
            "summary_line": f"Linear {tracker_id} left at {current_state}{note}.",
        }

    upd = runner(
        ["linear", "--no-input", "issue", "update", tracker_id, "--state", target_state],
        cwd=root,
        env=_linear_env(),
    )
    if upd.returncode != 0:
        return {
            "ok": False,
            "action": "linear_error",
            "tracker_id": tracker_id,
            "warning": (upd.stderr or upd.stdout or "linear issue update failed").strip(),
        }

    refreshed, err = _linear_view(root, tracker_id, runner)
    if err or not refreshed:
        return {"ok": False, "action": "linear_error", "tracker_id": tracker_id, "warning": err}

    final_state = _extract_state_name(refreshed) or target_state
    mirrored, m_err = _mirror_and_commit(
        root,
        folder,
        [{"ref": ticket_ref, "tracker_status": mirror_status}],
        f"chore(tickets): mirror {tracker_id} {target_state}",
        runner,
    )
    reason_suffix = " (held at In Review: followup_review_recommended is true)" if held_by_followup else ""
    return {
        "ok": mirrored,
        "action": "updated" if mirrored else "mirror_error",
        "tracker_id": tracker_id,
        "state": final_state,
        "held_by_followup_review": held_by_followup,
        "dirty_files": dirty_lines,
        "warning": m_err,
        "summary_line": f"Linear {tracker_id} moved to {final_state}{reason_suffix}.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bmad-herdr linear",
        description="Deterministic Linear start/finish sync for BMad builds.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Move linked Backlog/Todo Linear issue to In Progress and mirror.")
    p_start.add_argument("--ref", required=True, help="Ticket ref or Linear issue ID understood by tickets.py find.")
    p_start.add_argument("--root", type=Path, default=Path("."))
    p_start.add_argument("--strict", action="store_true", help="Exit non-zero on Linear failure.")

    p_finish = sub.add_parser("finish", help="Move linked Linear issue to Done or In Review based on plan state.")
    p_finish.add_argument("--plan", required=True, type=Path, help="Path to the build plan file.")
    p_finish.add_argument("--ref", default=None, help="Optional explicit ticket ref override.")
    p_finish.add_argument("--root", type=Path, default=Path("."))
    p_finish.add_argument("--strict", action="store_true", help="Exit non-zero on Linear failure.")

    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.command == "start":
        res = sync_start(root, args.ref)
    else:
        res = sync_finish(root, args.plan, ref_override=args.ref)

    print(json.dumps(res, indent=2, ensure_ascii=False))
    if args.strict and not res.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
