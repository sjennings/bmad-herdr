#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""BMad agent run and triage metrics ledger under reports/bmad-metrics/.

Records per-agent Herdr/CLI dispatch outcomes and per-pass review triage
verdicts, renders retrospective summaries, and rotates/prunes old JSONL entries
into archive-summary.json without touching any file outside reports/bmad-metrics/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

METRICS_SUBDIR = Path("reports") / "bmad-metrics"
AGENT_RUNS_FILE = "agent-runs.jsonl"
TRIAGE_RUNS_FILE = "triage-runs.jsonl"
ARCHIVE_SUMMARY_FILE = "archive-summary.json"
DEFAULT_KEEP_DAYS = 90
DEFAULT_MAX_LINES = 2000

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
_VERDICTS_LINE_RE = re.compile(
    r"-\s+verdicts:\s*(\d+)\s+findings?\s*[—-]\s*"
    r"high\s+(\d+),\s*medium\s+(\d+),\s*low\s+(\d+),\s*false\s+(\d+),\s*maybe-false\s+(\d+)",
    re.IGNORECASE,
)
_FINDING_ROW_RE = re.compile(
    r"^\s*-\s+`?(high|medium|low|false|maybe-false)`?\s+"
    r"`?(intent_gap|bad_plan|patch|defer|reject)`?\b",
    re.IGNORECASE,
)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(raw: str) -> dt.datetime | None:
    if not raw:
        return None
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def metrics_dir(project_root: Path) -> Path:
    return project_root.resolve() / METRICS_SUBDIR


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    lines = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows]
    _atomic_write_text(path, ("\n".join(lines) + "\n") if lines else "")


def _load_archive(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "updated_at": None,
            "pruned_agent_runs": 0,
            "pruned_triage_runs": 0,
            "by_provider": {},
            "by_role": {},
            "triage_totals": {
                "passes": 0,
                "total": 0,
                "high": 0,
                "medium": 0,
                "low": 0,
                "false": 0,
                "maybe_false": 0,
                "routes": {},
            },
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return _load_archive(Path("/nonexistent"))


def _fold_agent_row(archive: dict[str, Any], row: dict[str, Any]) -> None:
    archive["pruned_agent_runs"] = int(archive.get("pruned_agent_runs", 0)) + 1
    provider = str(row.get("provider") or "unknown")
    role = str(row.get("role") or "unknown")
    outcome = str(row.get("outcome") or "unknown")
    duration = float(row.get("duration_s") or 0.0)

    for bucket_name, key in (("by_provider", provider), ("by_role", role)):
        bucket = archive.setdefault(bucket_name, {})
        entry = bucket.setdefault(key, {"runs": 0, "duration_s": 0.0, "outcomes": {}})
        entry["runs"] = int(entry.get("runs", 0)) + 1
        entry["duration_s"] = round(float(entry.get("duration_s", 0.0)) + duration, 2)
        outcomes = entry.setdefault("outcomes", {})
        outcomes[outcome] = int(outcomes.get(outcome, 0)) + 1


def _fold_triage_row(archive: dict[str, Any], row: dict[str, Any]) -> None:
    archive["pruned_triage_runs"] = int(archive.get("pruned_triage_runs", 0)) + 1
    totals = archive.setdefault(
        "triage_totals",
        {"passes": 0, "total": 0, "high": 0, "medium": 0, "low": 0, "false": 0, "maybe_false": 0, "routes": {}},
    )
    totals["passes"] = int(totals.get("passes", 0)) + 1
    verdicts = row.get("verdicts") or {}
    for key in ("total", "high", "medium", "low", "false", "maybe_false"):
        totals[key] = int(totals.get(key, 0)) + int(verdicts.get(key, 0))
    routes = totals.setdefault("routes", {})
    for route_key, count in (row.get("routes") or {}).items():
        routes[route_key] = int(routes.get(route_key, 0)) + int(count)


def prune_metrics(
    project_root: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,
    max_lines: int = DEFAULT_MAX_LINES,
    now: dt.datetime | None = None,
) -> dict[str, int]:
    """Rotate entries older than keep_days or beyond max_lines into archive-summary.json.

    Scoped strictly to reports/bmad-metrics/ owned files.
    """
    mdir = metrics_dir(project_root)
    if not mdir.is_dir():
        return {"pruned_agent_runs": 0, "pruned_triage_runs": 0, "kept_agent_runs": 0, "kept_triage_runs": 0}

    cutoff = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=max(keep_days, 0))
    archive_path = mdir / ARCHIVE_SUMMARY_FILE
    archive = _load_archive(archive_path)

    def _split(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        kept: list[dict[str, Any]] = []
        pruned: list[dict[str, Any]] = []
        for row in rows:
            ts = parse_iso_utc(str(row.get("timestamp") or ""))
            if ts is not None and ts < cutoff:
                pruned.append(row)
            else:
                kept.append(row)
        if max_lines > 0 and len(kept) > max_lines:
            overflow = len(kept) - max_lines
            pruned.extend(kept[:overflow])
            kept = kept[overflow:]
        return kept, pruned

    agent_path = mdir / AGENT_RUNS_FILE
    triage_path = mdir / TRIAGE_RUNS_FILE
    agent_rows = _read_jsonl(agent_path)
    triage_rows = _read_jsonl(triage_path)

    kept_agents, pruned_agents = _split(agent_rows)
    kept_triage, pruned_triage = _split(triage_rows)

    for row in pruned_agents:
        _fold_agent_row(archive, row)
    for row in pruned_triage:
        _fold_triage_row(archive, row)

    if pruned_agents or pruned_triage:
        archive["updated_at"] = utc_now_iso()
        _atomic_write_text(archive_path, json.dumps(archive, indent=2, ensure_ascii=False) + "\n")
        if agent_path.is_file() or kept_agents:
            _write_jsonl(agent_path, kept_agents)
        if triage_path.is_file() or kept_triage:
            _write_jsonl(triage_path, kept_triage)

    return {
        "pruned_agent_runs": len(pruned_agents),
        "pruned_triage_runs": len(pruned_triage),
        "kept_agent_runs": len(kept_agents),
        "kept_triage_runs": len(kept_triage),
    }


def append_agent_run(
    project_root: Path,
    record: dict[str, Any],
    *,
    max_lines: int = DEFAULT_MAX_LINES,
    keep_days: int = DEFAULT_KEEP_DAYS,
) -> Path:
    mdir = metrics_dir(project_root)
    mdir.mkdir(parents=True, exist_ok=True)
    path = mdir / AGENT_RUNS_FILE
    entry = dict(record)
    entry.setdefault("timestamp", utc_now_iso())
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
    # Trigger bounded rotation only when file grows past max_lines.
    try:
        with path.open("r", encoding="utf-8", errors="replace") as rf:
            line_count = sum(1 for _ in rf)
        if max_lines > 0 and line_count > max_lines:
            prune_metrics(project_root, keep_days=keep_days, max_lines=max_lines)
    except OSError:
        pass
    return path


def parse_simple_frontmatter(text: str) -> dict[str, Any]:
    """Minimal YAML frontmatter parser for scalar & inline-list plan fields."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}
    result: dict[str, Any] = {}
    block = match.group(1)
    for raw_line in block.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line[0].isspace():
            continue
        if ":" not in raw_line:
            continue
        key, raw_val = raw_line.split(":", 1)
        key = key.strip()
        val = raw_val.strip()
        if not val:
            result[key] = ""
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            if not inner:
                result[key] = []
            else:
                result[key] = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
            continue
        lower = val.lower()
        if lower == "true":
            result[key] = True
        elif lower == "false":
            result[key] = False
        elif lower in ("null", "~"):
            result[key] = None
        elif re.fullmatch(r"-?\d+", val):
            result[key] = int(val)
        else:
            result[key] = val.strip("'\"")
    return result


def parse_triage_passes(plan_text: str) -> list[dict[str, Any]]:
    """Extract all Review Triage Log passes from a BMad plan file."""
    lines = plan_text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if line.strip().lower() == "## review triage log":
            start_idx = idx + 1
            break
    if start_idx is None:
        return []

    section_lines: list[str] = []
    for line in lines[start_idx:]:
        if line.startswith("## ") and not line.startswith("### "):
            break
        section_lines.append(line)

    passes: list[dict[str, Any]] = []
    current_header = "Review pass"
    current_lines: list[str] = []

    def _flush() -> None:
        if not current_lines:
            return
        verdicts = {"total": 0, "high": 0, "medium": 0, "low": 0, "false": 0, "maybe_false": 0}
        routes: dict[str, int] = {}
        matched_summary = False
        for ln in current_lines:
            m = _VERDICTS_LINE_RE.search(ln)
            if m:
                matched_summary = True
                verdicts = {
                    "total": int(m.group(1)),
                    "high": int(m.group(2)),
                    "medium": int(m.group(3)),
                    "low": int(m.group(4)),
                    "false": int(m.group(5)),
                    "maybe_false": int(m.group(6)),
                }
                continue
            rm = _FINDING_ROW_RE.match(ln)
            if rm:
                v_key = rm.group(1).lower().replace("-", "_")
                r_key = rm.group(2).lower()
                routes[r_key] = routes.get(r_key, 0) + 1
                if not matched_summary:
                    verdicts["total"] += 1
                    verdicts[v_key] = verdicts.get(v_key, 0) + 1
        if verdicts["total"] > 0 or routes or matched_summary:
            digest = hashlib.sha256("\n".join(current_lines).encode("utf-8")).hexdigest()[:12]
            passes.append(
                {
                    "header": current_header,
                    "pass_hash": digest,
                    "verdicts": verdicts,
                    "routes": routes,
                }
            )

    for line in section_lines:
        if line.startswith("### "):
            _flush()
            current_header = line[4:].strip()
            current_lines = []
        else:
            current_lines.append(line)
    _flush()
    return passes


def record_triage_from_plan(
    project_root: Path,
    plan_path: Path,
    *,
    ticket: str | None = None,
    epic: str | None = None,
) -> dict[str, Any]:
    resolved_plan = plan_path if plan_path.is_absolute() else (project_root / plan_path)
    text = resolved_plan.read_text(encoding="utf-8")
    fm = parse_simple_frontmatter(text)
    passes = parse_triage_passes(text)
    if not passes:
        return {"recorded": 0, "reason": "no review triage passes found"}

    mdir = metrics_dir(project_root)
    mdir.mkdir(parents=True, exist_ok=True)
    triage_path = mdir / TRIAGE_RUNS_FILE
    existing = _read_jsonl(triage_path)
    seen_hashes = {str(r.get("pass_hash")) for r in existing if r.get("pass_hash")}

    rel_plan = str(resolved_plan)
    try:
        rel_plan = str(resolved_plan.resolve().relative_to(project_root.resolve()))
    except ValueError:
        pass

    derived_epic = epic or ""
    if not derived_epic:
        for part in Path(rel_plan).parts:
            if part.startswith("epic-"):
                derived_epic = part
                break

    derived_ticket = ticket or str(fm.get("ticket") or resolved_plan.stem)
    recorded = 0
    with triage_path.open("a", encoding="utf-8") as fh:
        for idx, p in enumerate(passes, start=1):
            if p["pass_hash"] in seen_hashes:
                continue
            row = {
                "timestamp": utc_now_iso(),
                "ticket": derived_ticket,
                "epic": derived_epic,
                "plan_file": rel_plan,
                "pass_num": idx,
                "pass_hash": p["pass_hash"],
                "header": p["header"],
                "risk": str(fm.get("risk") or "unknown"),
                "route": str(fm.get("route") or "unknown"),
                "review": str(fm.get("review") or "unknown"),
                "lenses_ran": fm.get("lenses_ran") if isinstance(fm.get("lenses_ran"), list) else [],
                "followup_review_recommended": bool(fm.get("followup_review_recommended", False)),
                "verdicts": p["verdicts"],
                "routes": p["routes"],
            }
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            seen_hashes.add(p["pass_hash"])
            recorded += 1

    return {"recorded": recorded, "total_passes_in_plan": len(passes), "triage_file": str(triage_path)}


def build_report(
    project_root: Path,
    *,
    epic: str | None = None,
    since_days: int | None = None,
) -> dict[str, Any]:
    mdir = metrics_dir(project_root)
    agent_rows = _read_jsonl(mdir / AGENT_RUNS_FILE)
    triage_rows = _read_jsonl(mdir / TRIAGE_RUNS_FILE)
    archive = _load_archive(mdir / ARCHIVE_SUMMARY_FILE)

    cutoff = None
    if since_days is not None:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(since_days, 0))

    def _keep(row: dict[str, Any]) -> bool:
        if epic:
            row_epic = str(row.get("epic") or "")
            plan_file = str(row.get("plan_file") or "")
            if epic not in row_epic and epic not in plan_file:
                return False
        if cutoff is not None:
            ts = parse_iso_utc(str(row.get("timestamp") or ""))
            if ts is not None and ts < cutoff:
                return False
        return True

    agents = [r for r in agent_rows if _keep(r)]
    triages = [r for r in triage_rows if _keep(r)]

    by_provider: dict[str, dict[str, Any]] = {}
    by_role: dict[str, dict[str, Any]] = {}
    for row in agents:
        prov = str(row.get("provider") or "unknown")
        role = str(row.get("lens_id") or row.get("role") or "unknown")
        outcome = str(row.get("outcome") or "unknown")
        dur = float(row.get("duration_s") or 0.0)
        for container, key in ((by_provider, prov), (by_role, role)):
            entry = container.setdefault(
                key,
                {"runs": 0, "ok": 0, "stall": 0, "timeout": 0, "empty": 0, "dirty_tree": 0, "failed": 0, "total_s": 0.0},
            )
            entry["runs"] += 1
            entry["total_s"] += dur
            if outcome in entry:
                entry[outcome] += 1
            else:
                entry["failed"] += 1

    for container in (by_provider, by_role):
        for entry in container.values():
            runs = entry["runs"] or 1
            entry["avg_s"] = round(entry["total_s"] / runs, 1)
            entry["ok_rate_pct"] = round(100.0 * entry["ok"] / runs, 1)

    triage_totals = {"passes": len(triages), "total": 0, "high": 0, "medium": 0, "low": 0, "false": 0, "maybe_false": 0}
    route_totals: dict[str, int] = {}
    by_risk: dict[str, dict[str, Any]] = {}
    for row in triages:
        v = row.get("verdicts") or {}
        for k in ("total", "high", "medium", "low", "false", "maybe_false"):
            triage_totals[k] += int(v.get(k, 0))
        for rk, rv in (row.get("routes") or {}).items():
            route_totals[rk] = route_totals.get(rk, 0) + int(rv)
        risk = str(row.get("risk") or "unknown")
        rb = by_risk.setdefault(risk, {"passes": 0, "tickets": set(), "verified": 0, "false": 0})
        rb["passes"] += 1
        rb["tickets"].add(str(row.get("ticket") or ""))
        rb["verified"] += int(v.get("high", 0)) + int(v.get("medium", 0)) + int(v.get("low", 0))
        rb["false"] += int(v.get("false", 0))

    risk_summary = {
        risk: {
            "tickets": len(data["tickets"]),
            "passes": data["passes"],
            "avg_passes_per_ticket": round(data["passes"] / max(len(data["tickets"]), 1), 2),
            "verified": data["verified"],
            "false": data["false"],
        }
        for risk, data in sorted(by_risk.items())
    }

    verified_total = triage_totals["high"] + triage_totals["medium"] + triage_totals["low"]
    decided_total = verified_total + triage_totals["false"]
    precision_pct = round(100.0 * verified_total / decided_total, 1) if decided_total else None

    return {
        "metrics_dir": str(mdir),
        "filter": {"epic": epic, "since_days": since_days},
        "agent_runs_count": len(agents),
        "triage_passes_count": len(triages),
        "by_provider": dict(sorted(by_provider.items())),
        "by_role": dict(sorted(by_role.items())),
        "triage_totals": triage_totals,
        "precision_pct": precision_pct,
        "route_totals": dict(sorted(route_totals.items())),
        "by_risk": risk_summary,
        "archived_counts": {
            "agent_runs": int(archive.get("pruned_agent_runs", 0)),
            "triage_runs": int(archive.get("pruned_triage_runs", 0)),
        },
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    lines: list[str] = ["# BMad Agent & Review Metrics"]
    if report["agent_runs_count"] == 0 and report["triage_passes_count"] == 0:
        lines.append("")
        lines.append("No metrics recorded yet for the requested scope.")
        return "\n".join(lines) + "\n"

    lines.append("")
    lines.append(
        f"Recorded runs: **{report['agent_runs_count']}** agent dispatches, "
        f"**{report['triage_passes_count']}** triage passes "
        f"(archived: {report['archived_counts']['agent_runs']} agents, {report['archived_counts']['triage_runs']} triage)."
    )

    if report["by_provider"]:
        lines.extend(
            [
                "",
                "## Provider / CLI Reliability",
                "",
                "| Provider | Runs | OK | Stall | Timeout | Empty | Dirty | Avg (s) | OK % |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for prov, stats in report["by_provider"].items():
            lines.append(
                f"| `{prov}` | {stats['runs']} | {stats['ok']} | {stats['stall']} | "
                f"{stats['timeout']} | {stats['empty']} | {stats['dirty_tree']} | "
                f"{stats['avg_s']} | {stats['ok_rate_pct']}% |"
            )

    if report["by_role"]:
        lines.extend(
            [
                "",
                "## Role / Lens Execution",
                "",
                "| Role / Lens | Runs | OK | Stall | Timeout | Empty | Avg (s) | OK % |",
                "|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for role, stats in report["by_role"].items():
            lines.append(
                f"| `{role}` | {stats['runs']} | {stats['ok']} | {stats['stall']} | "
                f"{stats['timeout']} | {stats['empty']} | {stats['avg_s']} | {stats['ok_rate_pct']}% |"
            )

    if report["triage_passes_count"] > 0:
        tt = report["triage_totals"]
        prec = f"{report['precision_pct']}%" if report["precision_pct"] is not None else "n/a"
        lines.extend(
            [
                "",
                "## Review Triage Summary",
                "",
                f"- Findings: **{tt['total']}** (high {tt['high']}, medium {tt['medium']}, low {tt['low']}, "
                f"false {tt['false']}, maybe-false {tt['maybe_false']}); precision (verified / decided): **{prec}**",
            ]
        )
        if report["route_totals"]:
            route_bits = ", ".join(f"{k}: {v}" for k, v in report["route_totals"].items())
            lines.append(f"- Routes: {route_bits}")
        if report["by_risk"]:
            lines.extend(
                [
                    "",
                    "| Risk | Tickets | Passes | Avg Passes | Verified | False |",
                    "|---|---:|---:|---:|---:|---:|",
                ]
            )
            for risk, rs in report["by_risk"].items():
                lines.append(
                    f"| `{risk}` | {rs['tickets']} | {rs['passes']} | {rs['avg_passes_per_ticket']} | "
                    f"{rs['verified']} | {rs['false']} |"
                )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BMad metrics ledger under reports/bmad-metrics/.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_triage = sub.add_parser("record-triage", help="Parse Review Triage Log from a plan file and record it.")
    p_triage.add_argument("--plan", required=True, type=Path)
    p_triage.add_argument("--ticket", default=None)
    p_triage.add_argument("--epic", default=None)
    p_triage.add_argument("--root", type=Path, default=Path("."))

    p_prune = sub.add_parser("prune", help="Rotate old entries into archive-summary.json.")
    p_prune.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    p_prune.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    p_prune.add_argument("--root", type=Path, default=Path("."))

    p_report = sub.add_parser("report", help="Render metrics report for retrospectives.")
    p_report.add_argument("--epic", default=None)
    p_report.add_argument("--since-days", type=int, default=None)
    p_report.add_argument("--json", action="store_true", dest="as_json")
    p_report.add_argument("--root", type=Path, default=Path("."))

    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.command == "record-triage":
        res = record_triage_from_plan(root, args.plan, ticket=args.ticket, epic=args.epic)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "prune":
        res = prune_metrics(root, keep_days=args.keep_days, max_lines=args.max_lines)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "report":
        report = build_report(root, epic=args.epic, since_days=args.since_days)
        if args.as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(format_markdown_report(report))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
