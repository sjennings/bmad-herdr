#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Deterministic verification runner for BMad builds.

Parses commands from a plan's `## Verification` section (or explicit `--cmd`
arguments), serializes build-mutating commands that share build outputs, runs
independent checks in parallel, executes under Herdr when `$HC_TERMINAL_ID` is
set (inline otherwise), kills any verification program that blocks waiting for
input, and reports a compact JSON verdict.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Any, Callable

from .config import DEFAULT_BUILD_LOCK_PATTERNS, load_repo_config

BUILD_LOCK_PATTERNS = tuple(re.compile(p) for p in DEFAULT_BUILD_LOCK_PATTERNS)
_RESULT_VERDICT_RE = re.compile(r"^\s*RESULT:\s*(PASS|FAIL)\b", re.IGNORECASE | re.MULTILINE)
_FENCED_BLOCK_RE = re.compile(r"```(?:bash|sh|zsh|shell)?\r?\n(.*?)\r?\n```", re.DOTALL)
_INLINE_CMD_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+`([^`]+)`")


CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def default_runner(argv: list[str], *, cwd: Path | None = None, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def sanitize_slug(raw: str, max_len: int = 16) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.lower()).strip("-_")
    return (cleaned or "check")[:max_len].rstrip("-_") or "check"


def make_verify_name(slug: str) -> str:
    # hc --name allows 1-32 of a-z 0-9 - _
    suffix = secrets.token_hex(3)
    prefix = f"verify-{sanitize_slug(slug, max_len=18)}-"
    return (prefix[: 32 - len(suffix)] + suffix).lower()


def _compile_lock_patterns(extra_patterns: list[str] | None = None) -> tuple[re.Pattern[str], ...]:
    if not extra_patterns:
        return BUILD_LOCK_PATTERNS
    return BUILD_LOCK_PATTERNS + tuple(re.compile(p) for p in extra_patterns)


def requires_build_lock(
    command: str,
    patterns: tuple[re.Pattern[str], ...] = BUILD_LOCK_PATTERNS,
) -> bool:
    return any(pat.search(command) for pat in patterns)


def extract_verification_commands(plan_text: str) -> list[str]:
    """Extract executable commands from a plan's `## Verification` section."""
    lines = plan_text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if line.strip().lower() == "## verification":
            start_idx = idx + 1
            break
    if start_idx is None:
        return []

    section_lines: list[str] = []
    for line in lines[start_idx:]:
        if line.startswith("## ") and not line.startswith("### "):
            break
        section_lines.append(line)
    section = "\n".join(section_lines)

    commands: list[str] = []
    seen: set[str] = set()

    for block in _FENCED_BLOCK_RE.findall(section):
        for raw_line in block.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped not in seen:
                commands.append(stripped)
                seen.add(stripped)

    # Also capture bulleted inline-backtick commands outside fenced blocks.
    without_fences = _FENCED_BLOCK_RE.sub("", section)
    for raw_line in without_fences.splitlines():
        m = _INLINE_CMD_RE.match(raw_line)
        if not m:
            continue
        cmd = m.group(1).strip()
        if cmd and cmd not in seen:
            commands.append(cmd)
            seen.add(cmd)

    return commands


def evaluate_verdict(exit_code: int | None, output_text: str) -> tuple[bool, str]:
    matches = _RESULT_VERDICT_RE.findall(output_text or "")
    verdict_line = matches[-1].upper() if matches else ""
    if verdict_line == "FAIL":
        return False, "RESULT: FAIL"
    if exit_code is None:
        return False, "no exit code"
    if exit_code != 0:
        return False, f"exit {exit_code}"
    if verdict_line == "PASS":
        return True, "RESULT: PASS"
    return True, "exit 0"


def _parse_json_maybe(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _run_one_inline(command: str, root: Path, timeout_s: int) -> dict[str, Any]:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        passed, verdict = evaluate_verdict(proc.returncode, combined)
        tail_lines = combined.splitlines()[-60:]
        return {
            "command": command,
            "mode": "inline",
            "build_locked": requires_build_lock(command),
            "exit_code": proc.returncode,
            "verdict": verdict,
            "passed": passed,
            "duration_s": round(time.monotonic() - started, 2),
            "tail": "\n".join(tail_lines) if not passed else "",
        }
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return {
            "command": command,
            "mode": "inline",
            "build_locked": requires_build_lock(command),
            "exit_code": None,
            "verdict": f"timeout after {timeout_s}s",
            "passed": False,
            "duration_s": round(time.monotonic() - started, 2),
            "tail": "\n".join(out.splitlines()[-60:]),
        }


def _run_one_herdr(
    command: str,
    root: Path,
    slug: str,
    *,
    checkin_s: int = 180,
    max_s: int = 1800,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    started = time.monotonic()
    name = make_verify_name(slug)
    launch = runner(
        ["hc", "run", "--bg", "--json", "--no-notify", "--name", name, "--cwd", str(root), command],
    )
    if launch.returncode != 0:
        return {
            "command": command,
            "mode": "herdr",
            "name": name,
            "build_locked": requires_build_lock(command),
            "exit_code": launch.returncode,
            "verdict": "hc launch failed",
            "passed": False,
            "duration_s": round(time.monotonic() - started, 2),
            "tail": (launch.stderr or launch.stdout or "").strip(),
        }

    blocked = False
    timed_out = False
    try:
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= max_s:
                timed_out = True
                runner(["hc", "kill", name])
                break
            wait_sec = max(1, min(checkin_s, int(max_s - elapsed)))
            wait_res = runner(["hc", "wait", name, "--timeout", str(wait_sec), "--json"])
            wait_data = _parse_json_maybe(wait_res.stdout)
            reason = str(wait_data.get("reason") or "").lower()

            info_res = runner(["hc", "get", name, "--json"])
            info = _parse_json_maybe(info_res.stdout)
            state = str(info.get("state") or "").lower()
            raw_status = info.get("status")
            if isinstance(raw_status, dict):
                raw_status = raw_status.get("state")
            status = str(raw_status or "").lower()

            if status == "blocked":
                blocked = True
                runner(["hc", "kill", name])
                break
            if state == "finished":
                break
            if reason == "timeout":
                continue
            # Non-timeout wakeup while still live: re-check briefly on next wait.
            if wait_res.returncode not in (0, 124) and state != "live":
                break

        info_res = runner(["hc", "get", name, "--json"])
        info = _parse_json_maybe(info_res.stdout)
        exit_code = info.get("exit_code")
        if exit_code is None and isinstance(info.get("exit"), dict):
            exit_code = info["exit"].get("code")

        read_res = runner(["hc", "read", "--lines", "200", name])
        screen_text = read_res.stdout or ""

        if blocked:
            passed, verdict = False, "blocked waiting for input"
        elif timed_out:
            passed, verdict = False, f"timeout after {max_s}s"
        else:
            passed, verdict = evaluate_verdict(exit_code if isinstance(exit_code, int) else None, screen_text)

        return {
            "command": command,
            "mode": "herdr",
            "name": name,
            "build_locked": requires_build_lock(command),
            "exit_code": exit_code if isinstance(exit_code, int) else None,
            "verdict": verdict,
            "passed": passed,
            "duration_s": round(time.monotonic() - started, 2),
            "tail": "\n".join(screen_text.splitlines()[-80:]) if not passed else "",
        }
    finally:
        # Never leave a verification pane alive after reading its verdict.
        runner(["hc", "kill", name])
        runner(["hc", "rm", name])


def run_verification(
    commands: list[str],
    *,
    root: Path,
    slug: str = "verify",
    use_herdr: bool | None = None,
    checkin_s: int = 180,
    max_s: int = 1800,
    runner: Callable[..., subprocess.CompletedProcess[str]] = default_runner,
) -> dict[str, Any]:
    if use_herdr is None:
        use_herdr = bool(os.environ.get("HC_TERMINAL_ID"))

    cfg = load_repo_config(root)
    verify_cfg = cfg.get("verify") if isinstance(cfg.get("verify"), dict) else {}
    lock_patterns = _compile_lock_patterns(verify_cfg.get("build_lock_patterns"))

    locked_cmds = [c for c in commands if requires_build_lock(c, lock_patterns)]
    free_cmds = [c for c in commands if not requires_build_lock(c, lock_patterns)]

    results_by_cmd: dict[str, dict[str, Any]] = {}

    def _exec(cmd: str, idx: int) -> dict[str, Any]:
        cmd_slug = f"{slug}-{idx}"
        if use_herdr:
            return _run_one_herdr(cmd, root, cmd_slug, checkin_s=checkin_s, max_s=max_s, runner=runner)
        return _run_one_inline(cmd, root, max_s)

    # Independent read-only checks run in parallel.
    if free_cmds:
        with ThreadPoolExecutor(max_workers=min(4, len(free_cmds))) as pool:
            futures = {pool.submit(_exec, cmd, i): cmd for i, cmd in enumerate(free_cmds, start=1)}
            for fut in as_completed(futures):
                cmd = futures[fut]
                results_by_cmd[cmd] = fut.result()

    # Build/test-wrapper checks share build artifacts and MUST run serially.
    for i, cmd in enumerate(locked_cmds, start=len(free_cmds) + 1):
        results_by_cmd[cmd] = _exec(cmd, i)

    ordered = [results_by_cmd[c] for c in commands]
    all_ok = all(item["passed"] for item in ordered)
    return {
        "ok": all_ok,
        "mode": "herdr" if use_herdr else "inline",
        "total": len(ordered),
        "failed": sum(1 for item in ordered if not item["passed"]),
        "checks": ordered,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bmad-herdr verify",
        description="Run BMad verification commands safely under Herdr or inline.",
    )
    parser.add_argument("--plan", type=Path, help="Plan file containing a ## Verification section.")
    parser.add_argument("--cmd", action="append", default=[], help="Explicit command to run (repeatable).")
    parser.add_argument("--slug", default="check", help="Short label used in Herdr pane names.")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--inline", action="store_true", help="Force inline execution even under Herdr.")
    parser.add_argument("--herdr", action="store_true", help="Force Herdr execution.")
    parser.add_argument("--checkin-seconds", type=int, default=180)
    parser.add_argument("--max-seconds", type=int, default=1800)
    args = parser.parse_args(argv)

    root = args.root.resolve()
    commands: list[str] = list(args.cmd)
    slug = args.slug

    if args.plan:
        plan_path = args.plan if args.plan.is_absolute() else (root / args.plan)
        if not plan_path.is_file():
            print(json.dumps({"ok": False, "error": f"plan not found: {plan_path}"}))
            return 2
        if slug == "check":
            slug = plan_path.stem
        commands.extend(extract_verification_commands(plan_path.read_text(encoding="utf-8")))

    if not commands:
        print(json.dumps({"ok": True, "total": 0, "failed": 0, "checks": [], "note": "no verification commands"}))
        return 0

    use_herdr: bool | None = None
    if args.inline:
        use_herdr = False
    elif args.herdr:
        use_herdr = True

    result = run_verification(
        commands,
        root=root,
        slug=slug,
        use_herdr=use_herdr,
        checkin_s=args.checkin_seconds,
        max_s=args.max_seconds,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
