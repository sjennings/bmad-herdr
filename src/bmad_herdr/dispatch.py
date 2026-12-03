#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Deterministic Herdr + model-runway agent dispatcher for BMad builds and reviews.

Replaces fragile LLM-executed shell plumbing with testable Python logic:
- `pick`: selects models via `model-runway select --json`, resolves CLI model IDs
  (`agy models`, `pi --list-models`, `codex --no-daemon`), excludes the author's
  provider family for reviewers, and cycles providers across multiple roles.
- `run` / `launch` / `watch`: prepares isolated temp workdirs, overrides
  reviewer output-channel instructions so findings land in `<work dir>/findings.md`,
  launches `hc run --bg` directly (or falls back to non-interactive CLI mode when
  `$HC_TERMINAL_ID` is unset), hashes 40-line pane tails across check-ins to
  detect stalls deterministically, returns immediately on `reason: message` or
  interactive `blocked`, closes finished reviewers right away, verifies clean
  `git status` after read-only reviews, and appends structured metrics to
  `reports/bmad-metrics/agent-runs.jsonl`.
- `send-patch` / `close`: re-engages or tears down a live `impl-*` pane cleanly
  (including teardown before `bad_plan` re-derivation).
- `policy-check`: enforces AGENTS.md red lines after autonomous implementation.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

from .config import (
    DEFAULT_INSTALLER_OWNED_EXACT,
    DEFAULT_INSTALLER_OWNED_PREFIXES,
    load_repo_config,
)
from .metrics import append_agent_run

ROLE_SHORTCUTS = {
    "cr-intent-alignment": "cr-intent",
    "cr-verification-gap": "cr-vgap",
    "cr-edge-case-hunter": "cr-edge",
    "cr-blind-hunter": "cr-blind",
    "cr-deferral-skeptic": "cr-defer",
    "cr-external": "cr-ext",
}

PI_PROVIDER_ALIASES = {
    "kimi": "kimi-coding",
}

PI_MODEL_ALIASES = {
    "kimi-k3.1": "k3.1-pro",
    "deepseek-4.1-flash": "deepseek-v4.1-flash",
}


def default_runner(
    argv: list[str],
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        input=input_text,
        stdin=subprocess.DEVNULL if input_text is None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _parse_json_dict(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def sanitize_herdr_name(role: str, provider: str, suffix: str | None = None) -> str:
    """Build a valid Herdr terminal name: 1-32 chars of [a-z0-9_-]."""
    short_role = ROLE_SHORTCUTS.get(role.lower(), role.lower())
    short_role = re.sub(r"[^a-z0-9_-]+", "-", short_role).strip("-_") or "agent"
    short_prov = re.sub(r"[^a-z0-9_-]+", "-", provider.lower()).strip("-_") or "cli"
    hex_suffix = (suffix or secrets.token_hex(3)).lower()[:6]

    # Reserve "-<prov>-<hex>" and trim role first so provider + unique suffix stay intact.
    tail = f"-{short_prov[:10]}-{hex_suffix}"
    max_role = max(1, 32 - len(tail))
    name = f"{short_role[:max_role].rstrip('-_') or 'a'}{tail}"
    return name[:32]


def map_agy_model_id(benchmark_id: str) -> str:
    if benchmark_id.startswith("gemini-4-"):
        if benchmark_id.endswith(("-high", "-medium", "-low")):
            return benchmark_id
        return f"{benchmark_id}-high"
    if benchmark_id.startswith("gemini-"):
        return f"gemini-4-{benchmark_id[len('gemini-'):]}-high"
    return benchmark_id


def map_pi_model_spec(provider: str, benchmark_id: str) -> tuple[str, str]:
    pi_provider = PI_PROVIDER_ALIASES.get(provider, provider)
    pi_id = PI_MODEL_ALIASES.get(benchmark_id, benchmark_id)
    return pi_provider, pi_id


def _validate_cli_model(
    provider: str,
    benchmark_id: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    cache: dict[str, str],
) -> tuple[str | None, str | None]:
    """Return `(resolved_cli_model, skip_reason)` for a candidate."""
    if provider in ("claude", "codex"):
        return benchmark_id, None

    if provider == "agy":
        agy_model = map_agy_model_id(benchmark_id)
        if "agy_models" not in cache:
            proc = runner(["agy", "models"])
            cache["agy_models"] = proc.stdout if proc.returncode == 0 else ""
        listing = cache["agy_models"]
        if not listing or agy_model not in listing:
            return None, f"agy models does not list '{agy_model}'"
        return agy_model, None

    pi_provider, pi_id = map_pi_model_spec(provider, benchmark_id)
    cache_key = f"pi:{pi_id}"
    if cache_key not in cache:
        proc = runner(["pi", "--list-models", pi_id])
        cache[cache_key] = proc.stdout if proc.returncode == 0 else ""
    listing = cache[cache_key]
    if not listing or pi_id not in listing:
        return None, f"pi --list-models does not list '{pi_id}'"
    return f"{pi_provider}/{pi_id}", None


def build_cli_argv(
    provider: str,
    cli_model: str,
    prompt_text: str,
    *,
    is_implementer: bool,
    interactive: bool,
) -> list[str]:
    """Build exact argv for launching a model in its native CLI (no shell interpolation)."""
    if provider == "claude":
        if interactive:
            argv = ["claude", "--model", cli_model, "--effort", "high"]
            if is_implementer:
                argv.append("--dangerously-skip-permissions")
            argv.append(prompt_text)
            return argv
        return ["claude", "-p", "--model", cli_model, "--effort", "high", prompt_text]

    if provider == "codex":
        if interactive:
            # hc --skill: Codex MUST run with --no-daemon or its commands execute outside hc.
            argv = ["codex", "--no-daemon", "-m", cli_model, "-c", "model_reasoning_effort=high"]
            if is_implementer:
                argv.append("--dangerously-bypass-approvals-and-sandbox")
            else:
                argv.extend(["--sandbox", "read-only"])
            argv.append(prompt_text)
            return argv
        argv = ["codex", "exec", "-m", cli_model, "-c", "model_reasoning_effort=high"]
        if is_implementer:
            argv.append("--dangerously-bypass-approvals-and-sandbox")
        else:
            argv.extend(["--sandbox", "read-only"])
        argv.append(prompt_text)
        return argv

    if provider == "agy":
        if interactive:
            argv = ["agy", "--model", cli_model]
            if is_implementer:
                argv.append("--dangerously-skip-permissions")
            argv.extend(["-i", prompt_text])
            return argv
        return ["agy", "-p", "--model", cli_model, prompt_text]

    # pi handles all other providers.
    if interactive:
        argv = ["pi", "--model", cli_model, "--thinking", "high"]
        if is_implementer:
            argv.append("--approve")
        argv.append(prompt_text)
        return argv
    return ["pi", "-p", "--model", cli_model, "--thinking", "high", prompt_text]


def _format_pick_line(role: str, cand: dict[str, Any], cli_model: str) -> str:
    eff = cand.get("effective") or {}
    pct = eff.get("effectivePercentRemaining")
    pct_str = f"{pct}%" if pct is not None else "n/a"
    runway = (eff.get("runway") or {}).get("status") or "unknown"
    band = cand.get("band") or "unknown"
    return f"{role}: {cand['provider']} / {cli_model} (band={band}, remaining={pct_str}, runway={runway})"


def select_candidates(
    *,
    capability: str = "coding",
    difficulty: str = "medium",
    roles: list[str],
    exclude_provider: str | None = None,
    explicit_models: list[str] | None = None,
    skip_model_validation: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    """Select validated (provider, cli_model) picks for each requested role."""
    skipped: list[dict[str, str]] = []
    downgraded = False
    cache: dict[str, str] = {}

    if explicit_models:
        raw_candidates: list[dict[str, Any]] = []
        for spec in explicit_models:
            if ":" in spec:
                prov, mid = spec.split(":", 1)
            else:
                prov, mid = "claude", spec
            raw_candidates.append(
                {
                    "provider": prov.strip(),
                    "id": mid.strip(),
                    "band": "explicit",
                    "effective": {"effectivePercentRemaining": None, "runway": {"status": "explicit"}},
                }
            )
    else:
        cmd = ["model-runway", "select", "--capability", capability, "--difficulty", difficulty, "--max-age", "5m", "--json"]
        proc = runner(cmd)
        data = _parse_json_dict(proc.stdout)
        if not data.get("selected"):
            downgraded = True
            proc = runner([*cmd, "--allow-downgrade"])
            data = _parse_json_dict(proc.stdout)
        raw_candidates = []
        if isinstance(data.get("selected"), dict):
            raw_candidates.append(data["selected"])
        for fb in data.get("fallbacks") or []:
            if isinstance(fb, dict):
                raw_candidates.append(fb)

    validated: list[tuple[dict[str, Any], str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for cand in raw_candidates:
        prov = str(cand.get("provider") or "").strip()
        mid = str(cand.get("id") or "").strip()
        if not prov or not mid or (prov, mid) in seen_pairs:
            continue
        seen_pairs.add((prov, mid))
        if skip_model_validation:
            cli_model = (
                map_agy_model_id(mid)
                if prov == "agy"
                else (f"{map_pi_model_spec(prov, mid)[0]}/{map_pi_model_spec(prov, mid)[1]}" if prov not in ("claude", "codex") else mid)
            )
            reason = None
        else:
            cli_model, reason = _validate_cli_model(prov, mid, runner=runner, cache=cache)
        if not cli_model:
            skipped.append({"provider": prov, "id": mid, "reason": reason or "unavailable"})
            continue
        validated.append((cand, cli_model))

    if exclude_provider and len(validated) > 1:
        non_author = [pair for pair in validated if pair[0]["provider"] != exclude_provider]
        if non_author:
            validated = non_author

    if not validated:
        return {
            "ok": False,
            "downgraded": downgraded,
            "picks": [],
            "skipped": skipped,
            "error": "no usable model candidates available from model-runway",
        }

    # Spread roles across distinct providers first before cycling.
    ordered: list[tuple[dict[str, Any], str]] = []
    seen_provs: set[str] = set()
    deferred: list[tuple[dict[str, Any], str]] = []
    for pair in validated:
        prov = pair[0]["provider"]
        if prov not in seen_provs:
            seen_provs.add(prov)
            ordered.append(pair)
        else:
            deferred.append(pair)
    ordered.extend(deferred)

    picks: list[dict[str, Any]] = []
    for idx, role in enumerate(roles):
        cand, cli_model = ordered[idx % len(ordered)]
        picks.append(
            {
                "role": role,
                "provider": cand["provider"],
                "benchmark_id": cand["id"],
                "cli_model": cli_model,
                "band": cand.get("band") or "unknown",
                "remaining_pct": (cand.get("effective") or {}).get("effectivePercentRemaining"),
                "runway": ((cand.get("effective") or {}).get("runway") or {}).get("status") or "unknown",
                "report_line": _format_pick_line(role, cand, cli_model),
            }
        )

    return {
        "ok": True,
        "downgraded": downgraded,
        "picks": picks,
        "skipped": skipped,
    }


def _git_status_snapshot(
    root: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> dict[str, list[str]]:
    main_st = runner(["git", "-C", str(root), "status", "--short"]).stdout or ""
    tmp_st = runner(["git", "-C", str(root), "status", "--short", "--ignored", "tmp/"]).stdout or ""
    return {
        "main": sorted(line for line in main_st.splitlines() if line.strip()),
        "tmp": sorted(line for line in tmp_st.splitlines() if line.strip()),
    }


def _diff_snapshots(before: dict[str, list[str]], after: dict[str, list[str]]) -> list[str]:
    changed: list[str] = []
    for key in ("main", "tmp"):
        b_set = set(before.get(key) or [])
        for line in after.get(key) or []:
            if line not in b_set:
                changed.append(line)
    return sorted(set(changed))


def _compose_prompt(
    raw_prompt: str,
    *,
    root: Path,
    work_dir: Path,
    parent: str,
    agent_name: str,
    output_file: Path,
    is_implementer: bool,
    mode: str,
    use_herdr: bool,
) -> str:
    text = (
        raw_prompt.replace("<root>", str(root))
        .replace("<work dir>", str(work_dir))
        .replace("<parent>", parent)
    )
    additions: list[str] = []
    if not is_implementer:
        additions.append(
            "OUTPUT CONTRACT (overrides any earlier instruction to return findings only in your final message): "
            f"Write your complete findings to `{output_file}` as a Markdown list with no severity or ranking; "
            "write nothing else anywhere."
        )
    if use_herdr:
        if is_implementer:
            additions.append(
                f"When your report is written to `{output_file}`, notify the main agent with "
                f"`hc send {parent} \"report ready {agent_name}\"`."
            )
        else:
            additions.append(
                f"After writing `{output_file}`, notify the main agent with "
                f"`hc send {parent} \"done {agent_name}\"` and stop."
            )
        if mode == "unattended":
            additions.append(
                "UNATTENDED MODE: No human operator is available. Never stop to wait for operator input or ask "
                f"the user. If an unresolvable ambiguity blocks you, write `BLOCKED: <reason>` to `{output_file}` "
                f"and notify `hc send {parent} \"blocked {agent_name}\"`."
            )
        else:
            additions.append(
                f"If you need any input, a decision or a permission, ask the main agent with "
                f"`hc send {parent} \"<question>\"` and wait for its reply; never stop to wait for the operator "
                "at your own prompt."
            )
    return text.rstrip() + "\n\n" + "\n\n".join(additions) + "\n"


def _screen_hash(text: str) -> str:
    normalized = "\n".join(line.rstrip() for line in (text or "").splitlines()).strip()
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def _reap_agent_result(
    agent: dict[str, Any],
    *,
    outcome_override: str | None,
    error_reason: str | None,
    screen_tail: str,
    close_pane: bool,
    root: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    out_path = Path(agent["output_file"])
    has_output = out_path.is_file() and out_path.stat().st_size > 0
    output_bytes = out_path.stat().st_size if out_path.is_file() else 0
    duration_s = round(max(0.0, time.time() - float(agent["started_at"])), 2)

    if outcome_override:
        outcome = outcome_override
    elif has_output:
        outcome = "ok"
    else:
        outcome = "empty"
        error_reason = error_reason or f"output file missing or empty: {out_path}"

    agent["finished"] = True
    agent["outcome"] = outcome
    agent["duration_s"] = duration_s
    agent["output_bytes"] = output_bytes
    agent["error"] = error_reason
    if outcome != "ok":
        agent["screen_tail"] = "\n".join((screen_tail or "").splitlines()[-40:])

    if close_pane and agent.get("herdr_name") and not agent.get("pane_closed"):
        runner(["hc", "kill", agent["herdr_name"]])
        runner(["hc", "rm", agent["herdr_name"]])
        agent["pane_closed"] = True

    append_agent_run(
        root,
        {
            "run_id": agent.get("run_id"),
            "ticket": agent.get("ticket") or "",
            "epic": agent.get("epic") or "",
            "risk": agent.get("risk") or "medium",
            "route": agent.get("route") or "",
            "pass_num": int(agent.get("pass_num") or 1),
            "role": agent.get("role"),
            "lens_id": agent.get("lens_id") or agent.get("role"),
            "provider": agent.get("provider"),
            "model": agent.get("cli_model"),
            "duration_s": duration_s,
            "outcome": outcome,
            "output_bytes": output_bytes,
            "error": error_reason or "",
        },
    )


def launch_batch(
    *,
    root: Path,
    specs: list[dict[str, Any]],
    capability: str = "coding",
    difficulty: str = "medium",
    exclude_provider: str | None = None,
    explicit_models: list[str] | None = None,
    mode: str = "interactive",
    ticket: str = "",
    epic: str = "",
    route: str = "",
    pass_num: int = 1,
    use_herdr: bool | None = None,
    parent: str | None = None,
    skip_model_validation: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    """Pick models, prepare workdirs, launch agents, and persist dispatch state."""
    if use_herdr is None:
        use_herdr = bool(os.environ.get("HC_TERMINAL_ID"))
    parent_id = parent or os.environ.get("HC_TERMINAL_ID") or ""
    run_id = secrets.token_hex(4)

    roles = [str(s.get("role") or "agent") for s in specs]
    selection = select_candidates(
        capability=capability,
        difficulty=difficulty,
        roles=roles,
        exclude_provider=exclude_provider,
        explicit_models=explicit_models,
        skip_model_validation=skip_model_validation,
        runner=runner,
    )
    if not selection["ok"]:
        return {"ok": False, "run_id": run_id, "error": selection.get("error"), "skipped": selection.get("skipped")}

    has_reviewer = any(not bool(s.get("is_implementer")) for s in specs)
    pre_snapshot = _git_status_snapshot(root, runner) if has_reviewer else None

    state_dir = Path(tempfile.mkdtemp(prefix=f"bmad-dispatch-{run_id}-"))
    state_file = state_dir / "state.json"

    agents: list[dict[str, Any]] = []
    for spec, pick in zip(specs, selection["picks"]):
        is_impl = bool(spec.get("is_implementer"))
        role = str(spec.get("role") or pick["role"])
        lens_id = str(spec.get("lens_id") or role)
        work_dir = Path(tempfile.mkdtemp(prefix=f"bmad-{sanitize_herdr_name(role, pick['provider'])[:18]}-"))
        default_out = "report.md" if is_impl else "findings.md"
        output_file = work_dir / str(spec.get("output_filename") or default_out)

        if spec.get("prompt_file"):
            raw_prompt = Path(spec["prompt_file"]).read_text(encoding="utf-8")
        else:
            raw_prompt = str(spec.get("prompt") or "")

        herdr_name = sanitize_herdr_name(role, pick["provider"])
        composed = _compose_prompt(
            raw_prompt,
            root=root,
            work_dir=work_dir,
            parent=parent_id,
            agent_name=herdr_name,
            output_file=output_file,
            is_implementer=is_impl,
            mode=mode,
            use_herdr=use_herdr,
        )
        prompt_path = work_dir / "prompt.md"
        prompt_path.write_text(composed, encoding="utf-8")

        agent_rec: dict[str, Any] = {
            "run_id": run_id,
            "role": role,
            "lens_id": lens_id,
            "is_implementer": is_impl,
            "provider": pick["provider"],
            "benchmark_id": pick["benchmark_id"],
            "cli_model": pick["cli_model"],
            "report_line": pick["report_line"],
            "herdr_name": herdr_name if use_herdr else None,
            "work_dir": str(work_dir),
            "prompt_file": str(prompt_path),
            "output_file": str(output_file),
            "started_at": time.time(),
            "last_screen_hash": None,
            "finished": False,
            "pane_closed": False,
            "outcome": None,
            "error": None,
            "ticket": ticket,
            "epic": epic,
            "risk": difficulty,
            "route": route,
            "pass_num": pass_num,
        }

        if use_herdr:
            cli_argv = build_cli_argv(
                pick["provider"],
                pick["cli_model"],
                composed,
                is_implementer=is_impl,
                interactive=True,
            )
            hc_argv = [
                "hc",
                "run",
                "--bg",
                "--json",
                "--name",
                herdr_name,
                "--cwd",
                str(root),
                "--label",
                f"bmad-run={run_id}",
                "--label",
                f"bmad-role={role}",
                "--",
                *cli_argv,
            ]
            launch_res = runner(hc_argv)
            launch_json = _parse_json_dict(launch_res.stdout)
            first_msg = launch_json.get("first_message")
            sent_failed = isinstance(first_msg, dict) and first_msg.get("sent") is False
            if launch_res.returncode != 0 or sent_failed:
                tail = ""
                if sent_failed:
                    tail = (runner(["hc", "read", "--lines", "40", herdr_name]).stdout or "").strip()
                else:
                    tail = (launch_res.stderr or launch_res.stdout or "").strip()
                reason = (
                    f"first_message.sent is false ({first_msg.get('reason', 'unknown')})"
                    if sent_failed
                    else f"hc run failed (exit {launch_res.returncode})"
                )
                _reap_agent_result(
                    agent_rec,
                    outcome_override="launch_failed",
                    error_reason=reason,
                    screen_tail=tail,
                    close_pane=True,
                    root=root,
                    runner=runner,
                )
        agents.append(agent_rec)

    state = {
        "run_id": run_id,
        "root": str(root),
        "mode": mode,
        "use_herdr": use_herdr,
        "parent": parent_id,
        "downgraded": selection["downgraded"],
        "skipped_candidates": selection["skipped"],
        "pre_git_status": pre_snapshot,
        "dirty_files": [],
        "agents": agents,
    }
    state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "run_id": run_id,
        "state_file": str(state_file),
        "pick_report": [a["report_line"] for a in agents],
        "agents": agents,
    }


def _run_batch_non_herdr(
    state: dict[str, Any],
    *,
    max_s: int = 1800,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    root = Path(state["root"])

    def _run_one(agent: dict[str, Any]) -> None:
        if agent.get("finished"):
            return
        prompt_text = Path(agent["prompt_file"]).read_text(encoding="utf-8")
        cli_argv = build_cli_argv(
            agent["provider"],
            agent["cli_model"],
            prompt_text,
            is_implementer=bool(agent.get("is_implementer")),
            interactive=False,
        )
        try:
            proc = runner(cli_argv, cwd=root, timeout=max_s)
            out_path = Path(agent["output_file"])
            if (not out_path.is_file() or out_path.stat().st_size == 0) and (proc.stdout or "").strip():
                out_path.write_text(proc.stdout, encoding="utf-8")
            if proc.returncode != 0 and (not out_path.is_file() or out_path.stat().st_size == 0):
                _reap_agent_result(
                    agent,
                    outcome_override="failed",
                    error_reason=f"CLI exited {proc.returncode}",
                    screen_tail=(proc.stderr or proc.stdout or ""),
                    close_pane=False,
                    root=root,
                    runner=runner,
                )
            else:
                _reap_agent_result(
                    agent,
                    outcome_override=None,
                    error_reason=None,
                    screen_tail=(proc.stderr or ""),
                    close_pane=False,
                    root=root,
                    runner=runner,
                )
        except subprocess.TimeoutExpired:
            _reap_agent_result(
                agent,
                outcome_override="timeout",
                error_reason=f"timed out after {max_s}s",
                screen_tail="",
                close_pane=False,
                root=root,
                runner=runner,
            )

    pending = [a for a in state["agents"] if not a.get("finished")]
    with ThreadPoolExecutor(max_workers=max(1, len(pending))) as pool:
        futs = [pool.submit(_run_one, a) for a in pending]
        for f in as_completed(futs):
            f.result()

    if state.get("pre_git_status") is not None:
        post_snapshot = _git_status_snapshot(root, runner)
        state["dirty_files"] = _diff_snapshots(state["pre_git_status"], post_snapshot)

    return {
        "ok": True,
        "status": "completed",
        "run_id": state["run_id"],
        "pick_report": [a["report_line"] for a in state["agents"]],
        "dirty_files": state["dirty_files"],
        "agents": state["agents"],
    }


def _terminal_status(info: dict[str, Any]) -> str:
    """The agent's own state from `hc get --json`: Herdr reports `status` as {"app", "state", "msg"}."""
    raw = info.get("status")
    if isinstance(raw, dict):
        raw = raw.get("state")
    return str(raw or "").lower()


def watch_batch(
    state_file: Path,
    *,
    checkin_s: int | None = None,
    max_s: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
    now_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Wait on a launched batch until completion, child message, or interactive block."""
    state = json.loads(state_file.read_text(encoding="utf-8"))
    root = Path(state["root"])
    mode = str(state.get("mode") or "interactive")

    if not state.get("use_herdr"):
        result = _run_batch_non_herdr(state, max_s=max_s or 1800, runner=runner)
        state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return result

    all_impl = all(bool(a.get("is_implementer")) for a in state["agents"])
    eff_checkin = checkin_s if checkin_s is not None else (600 if all_impl else 300)
    eff_max = max_s if max_s is not None else (0 if all_impl else 1800)

    def _save() -> None:
        state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    while True:
        open_agents = [a for a in state["agents"] if not a.get("finished")]
        if not open_agents:
            break

        wait_res = runner(["hc", "wait", "--children", "any", "--timeout", str(eff_checkin), "--json"])
        wait_data = _parse_json_dict(wait_res.stdout)
        reason = str(wait_data.get("reason") or "").lower()

        blocked_agents: list[dict[str, Any]] = []
        still_working: list[str] = []

        for agent in open_agents:
            name = agent["herdr_name"]
            info_res = runner(["hc", "get", name, "--json"])
            info = _parse_json_dict(info_res.stdout)
            t_state = str(info.get("state") or "").lower()
            t_status = _terminal_status(info)
            elapsed = now_fn() - float(agent["started_at"])
            is_impl = bool(agent.get("is_implementer"))

            if t_state == "finished" or t_status in ("done", "error"):
                tail = ""
                out_path = Path(agent["output_file"])
                if not out_path.is_file() or out_path.stat().st_size == 0 or t_status == "error":
                    tail = runner(["hc", "read", "--lines", "40", name]).stdout or ""
                exit_code = info.get("exit_code")
                err = f"status={t_status}, exit_code={exit_code}" if t_status == "error" else None
                _reap_agent_result(
                    agent,
                    outcome_override="failed" if t_status == "error" and (not out_path.is_file() or out_path.stat().st_size == 0) else None,
                    error_reason=err,
                    screen_tail=tail,
                    close_pane=not is_impl,
                    root=root,
                    runner=runner,
                )
                continue

            if t_status == "blocked":
                tail = runner(["hc", "read", "--lines", "40", name]).stdout or ""
                if mode == "unattended":
                    _reap_agent_result(
                        agent,
                        outcome_override="blocked",
                        error_reason="blocked waiting for input in unattended mode",
                        screen_tail=tail,
                        close_pane=True,
                        root=root,
                        runner=runner,
                    )
                else:
                    blocked_agents.append(
                        {
                            "herdr_name": name,
                            "role": agent["role"],
                            "provider": agent["provider"],
                            "screen_tail": "\n".join(tail.splitlines()[-40:]),
                        }
                    )
                continue

            if eff_max > 0 and elapsed >= eff_max:
                tail = runner(["hc", "read", "--lines", "40", name]).stdout or ""
                _reap_agent_result(
                    agent,
                    outcome_override="timeout",
                    error_reason=f"timed out after {eff_max}s",
                    screen_tail=tail,
                    close_pane=True,
                    root=root,
                    runner=runner,
                )
                continue

            if reason == "timeout":
                tail = runner(["hc", "read", "--lines", "40", name]).stdout or ""
                h = _screen_hash(tail)
                prev_h = agent.get("last_screen_hash")
                if prev_h is not None and h == prev_h:
                    _reap_agent_result(
                        agent,
                        outcome_override="stall",
                        error_reason="screen unchanged between check-ins",
                        screen_tail=tail,
                        close_pane=True,
                        root=root,
                        runner=runner,
                    )
                    continue
                agent["last_screen_hash"] = h
                still_working.append(name)
            else:
                still_working.append(name)

        _save()

        if blocked_agents:
            return {
                "ok": True,
                "status": "needs_input",
                "reason": "blocked",
                "state_file": str(state_file),
                "blocked": blocked_agents,
                "still_working": still_working,
            }

        # hc --skill: messages arrive only after the tool call ends. Return immediately!
        if reason == "message" and any(not a.get("finished") for a in state["agents"]):
            return {
                "ok": True,
                "status": "needs_input",
                "reason": "message",
                "state_file": str(state_file),
                "still_working": still_working,
            }

        if reason == "timeout" and still_working:
            sys.stderr.write(f"[herdr check-in] working: {', '.join(still_working)}\n")
            sys.stderr.flush()

    if state.get("pre_git_status") is not None:
        post_snapshot = _git_status_snapshot(root, runner)
        state["dirty_files"] = _diff_snapshots(state["pre_git_status"], post_snapshot)
        if state["dirty_files"]:
            for agent in state["agents"]:
                if not agent.get("is_implementer"):
                    agent["dirty_files_detected"] = state["dirty_files"]
    _save()

    return {
        "ok": True,
        "status": "completed",
        "run_id": state["run_id"],
        "state_file": str(state_file),
        "pick_report": [a["report_line"] for a in state["agents"]],
        "dirty_files": state["dirty_files"],
        "agents": state["agents"],
    }


def close_agents(
    *,
    state_file: Path | None = None,
    names: list[str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    closed: list[str] = []
    if state_file and state_file.is_file():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        for agent in state.get("agents") or []:
            hname = agent.get("herdr_name")
            if hname and not agent.get("pane_closed"):
                runner(["hc", "kill", hname])
                runner(["hc", "rm", hname])
                agent["pane_closed"] = True
                closed.append(hname)
        state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for name in names or []:
        runner(["hc", "kill", name])
        runner(["hc", "rm", name])
        closed.append(name)

    return {"ok": True, "closed": closed}


def send_patch(
    state_file: Path,
    message: str,
    *,
    checkin_s: int = 600,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    """Re-engage the live implementer pane for review patches and wait for its updated report."""
    state = json.loads(state_file.read_text(encoding="utf-8"))
    impl_agents = [a for a in state.get("agents") or [] if a.get("is_implementer")]
    if not impl_agents:
        return {"ok": False, "error": "no implementer agent in state file"}

    impl = impl_agents[0]
    hname = impl.get("herdr_name")
    if not hname or impl.get("pane_closed"):
        return {"ok": False, "error": "implementer pane is not open"}

    out_path = Path(impl["output_file"])
    if out_path.is_file():
        out_path.unlink()

    send_res = runner(["hc", "send", hname, message])
    if send_res.returncode != 0:
        return {"ok": False, "error": (send_res.stderr or send_res.stdout or "hc send failed").strip()}

    impl["finished"] = False
    impl["outcome"] = None
    impl["error"] = None
    impl["started_at"] = time.time()
    impl["last_screen_hash"] = None
    state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return watch_batch(state_file, checkin_s=checkin_s, max_s=0, runner=runner)


def run_policy_check(
    root: Path,
    *,
    baseline: str | None = None,
    allow_protected_edits: bool = False,
    config_path: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    """Deterministic post-implementer policy guardrails configured via `.bmad-herdr.json`."""
    violations: list[dict[str, str]] = []
    cfg = load_repo_config(root, config_path=config_path)
    policy = cfg.get("policy") if isinstance(cfg.get("policy"), dict) else {}

    protected_prefixes = tuple(policy.get("protected_paths") or ())
    forbidden_prefixes = tuple(policy.get("forbidden_paths") or ())
    installer_prefixes = tuple(
        policy.get("installer_owned_prefixes", DEFAULT_INSTALLER_OWNED_PREFIXES)
    )
    installer_exact = frozenset(
        policy.get("installer_owned_files", DEFAULT_INSTALLER_OWNED_EXACT)
    )
    forbidden_patterns = policy.get("forbidden_patterns") or []
    check_commands = policy.get("check_commands") or []

    diff_cmd = ["git", "-C", str(root), "diff", "--name-only"]
    if baseline and baseline != "NO_VCS":
        diff_cmd.append(baseline)
    diff_out = runner(diff_cmd).stdout or ""
    untracked_out = runner(["git", "-C", str(root), "ls-files", "--others", "--exclude-standard"]).stdout or ""
    changed = sorted({p.strip() for p in (diff_out.splitlines() + untracked_out.splitlines()) if p.strip()})

    for rel in changed:
        if not allow_protected_edits and any(rel.startswith(p) for p in protected_prefixes):
            violations.append({"rule": "protected-path", "path": rel, "detail": "Protected path modified without approval"})
        if any(rel.startswith(p) for p in forbidden_prefixes):
            violations.append({"rule": "forbidden-path", "path": rel, "detail": "Forbidden private/secret path touched"})
        if rel in installer_exact or any(rel.startswith(p) for p in installer_prefixes):
            violations.append({"rule": "installer-owned-bmad", "path": rel, "detail": "Installer-owned BMad file modified"})

        abs_p = root / rel
        if abs_p.is_file() and forbidden_patterns:
            content: str | None = None
            for spec in forbidden_patterns:
                if not isinstance(spec, dict):
                    continue
                prefixes = spec.get("path_prefixes") or ([spec["path_prefix"]] if spec.get("path_prefix") else [])
                exts = spec.get("extensions") or ([spec["extension"]] if spec.get("extension") else [])
                if prefixes and not any(rel.startswith(p) for p in prefixes):
                    continue
                if exts and not any(rel.endswith(e) for e in exts):
                    continue
                regex = spec.get("regex")
                if not regex:
                    continue
                if content is None:
                    content = abs_p.read_text(encoding="utf-8", errors="replace")
                if re.search(str(regex), content, re.MULTILINE):
                    violations.append(
                        {
                            "rule": str(spec.get("rule") or "forbidden-pattern"),
                            "path": rel,
                            "detail": str(spec.get("message") or f"Matched forbidden pattern `{regex}`"),
                        }
                    )

    for cmd_spec in check_commands:
        if not isinstance(cmd_spec, dict) or not cmd_spec.get("argv"):
            continue
        argv = [str(a).replace("{root}", str(root)) for a in cmd_spec["argv"]]
        pass_changed = bool(cmd_spec.get("pass_changed_nul"))
        if pass_changed and not changed:
            continue
        res = runner(argv, input_text=("\0".join(changed) + "\0") if pass_changed else None)
        if res.returncode != 0:
            violations.append(
                {
                    "rule": str(cmd_spec.get("rule") or "check-command"),
                    "path": argv[0],
                    "detail": (res.stderr or res.stdout or f"command exited {res.returncode}").strip(),
                }
            )

    return {
        "ok": len(violations) == 0,
        "checked_files": len(changed),
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bmad-herdr dispatch",
        description="Deterministic Herdr + model-runway agent dispatcher for BMad.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pick = sub.add_parser("pick", help="Select quota-picked models for one or more roles.")
    p_pick.add_argument("--capability", default="coding")
    p_pick.add_argument("--difficulty", default="medium", choices=("low", "medium", "high"))
    p_pick.add_argument("--roles", required=True, help="Comma-separated roles, e.g. cr-ext,cr-edge")
    p_pick.add_argument("--exclude-provider", default=None)
    p_pick.add_argument("--models", default=None, help="Comma-separated explicit provider:id overrides")

    p_run = sub.add_parser("run", help="Pick, launch, and watch a single agent or batch manifest.")
    p_run.add_argument("--root", type=Path, default=Path("."))
    p_run.add_argument("--manifest", type=Path, help="JSON file listing agent specs.")
    p_run.add_argument("--role", default=None, help="Single-agent role (when --manifest is omitted).")
    p_run.add_argument("--prompt-file", type=Path, default=None, help="Prompt file for single-agent run.")
    p_run.add_argument("--implementer", action="store_true", help="Mark single agent as implementer.")
    p_run.add_argument("--capability", default="coding")
    p_run.add_argument("--difficulty", default="medium", choices=("low", "medium", "high"))
    p_run.add_argument("--exclude-provider", default=None)
    p_run.add_argument("--models", default=None)
    p_run.add_argument("--mode", default="interactive", choices=("interactive", "unattended"))
    p_run.add_argument("--ticket", default="")
    p_run.add_argument("--epic", default="")
    p_run.add_argument("--route", default="")
    p_run.add_argument("--pass-num", type=int, default=1)
    p_run.add_argument("--no-herdr", action="store_true")
    p_run.add_argument("--checkin-seconds", type=int, default=None)
    p_run.add_argument("--max-seconds", type=int, default=None)

    p_watch = sub.add_parser("watch", help="Resume watching an existing dispatch state file.")
    p_watch.add_argument("--state", required=True, type=Path)
    p_watch.add_argument("--checkin-seconds", type=int, default=None)
    p_watch.add_argument("--max-seconds", type=int, default=None)

    p_patch = sub.add_parser("send-patch", help="Send review patch instructions to a live implementer pane.")
    p_patch.add_argument("--state", required=True, type=Path)
    p_patch.add_argument("--message-file", required=True, type=Path)
    p_patch.add_argument("--checkin-seconds", type=int, default=600)

    p_close = sub.add_parser("close", help="Kill and remove tracked Herdr panes.")
    p_close.add_argument("--state", type=Path, default=None)
    p_close.add_argument("--name", action="append", default=[])

    p_policy = sub.add_parser("policy-check", help="Check repository policy guardrails against current diff.")
    p_policy.add_argument("--root", type=Path, default=Path("."))
    p_policy.add_argument("--baseline", default=None)
    p_policy.add_argument("--config", type=Path, default=None, help="Optional path to .bmad-herdr.json.")
    p_policy.add_argument("--allow-protected-edits", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "pick":
        roles = [r.strip() for r in args.roles.split(",") if r.strip()]
        explicit = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
        res = select_candidates(
            capability=args.capability,
            difficulty=args.difficulty,
            roles=roles,
            exclude_provider=args.exclude_provider,
            explicit_models=explicit,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1

    if args.command == "run":
        root = args.root.resolve()
        if args.manifest:
            specs = json.loads(args.manifest.read_text(encoding="utf-8"))
        else:
            if not args.role or not args.prompt_file:
                parser.error("--role and --prompt-file are required when --manifest is omitted")
            specs = [
                {
                    "role": args.role,
                    "lens_id": args.role,
                    "prompt_file": str(args.prompt_file),
                    "is_implementer": args.implementer,
                }
            ]
        explicit = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
        launched = launch_batch(
            root=root,
            specs=specs,
            capability=args.capability,
            difficulty=args.difficulty,
            exclude_provider=args.exclude_provider,
            explicit_models=explicit,
            mode=args.mode,
            ticket=args.ticket,
            epic=args.epic,
            route=args.route,
            pass_num=args.pass_num,
            use_herdr=False if args.no_herdr else None,
        )
        if not launched["ok"]:
            print(json.dumps(launched, indent=2, ensure_ascii=False))
            return 1
        result = watch_batch(
            Path(launched["state_file"]),
            checkin_s=args.checkin_seconds,
            max_s=args.max_seconds,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "watch":
        result = watch_batch(args.state, checkin_s=args.checkin_seconds, max_s=args.max_seconds)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "send-patch":
        msg = args.message_file.read_text(encoding="utf-8")
        result = send_patch(args.state, msg, checkin_s=args.checkin_seconds)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result.get("ok") else 1

    if args.command == "close":
        result = close_agents(state_file=args.state, names=args.name)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "policy-check":
        result = run_policy_check(
            args.root.resolve(),
            baseline=args.baseline,
            allow_protected_edits=args.allow_protected_edits,
            config_path=args.config,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
