"""Unified CLI entrypoint for `bmad-herdr`."""
from __future__ import annotations

import sys

from . import __version__, dispatch, install, linear, metrics, verify

HELP = f"""usage: bmad-herdr <command> [args...]

bmad-herdr {__version__} — deterministic Herdr + model-runway orchestration for BMad 7.x

commands:
  dispatch    Pick models via model-runway, launch/watch Herdr agents, run policy checks
  verify      Execute plan verification commands with build-lock serialization
  linear      Sync linked Linear ticket states on build start/finish
  metrics     Record and summarize agent run & triage telemetry
  install     Install BMad `_bmad/custom/` overlay templates into a repository

flags:
  -h, --help      Show this help message
  -v, --version   Show version

Run `bmad-herdr <command> --help` for command-specific flags.
"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)
        return 0
    if args[0] in ("-v", "--version"):
        sys.stdout.write(f"{__version__}\n")
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == "dispatch":
        return dispatch.main(rest)
    if cmd == "verify":
        return verify.main(rest)
    if cmd == "linear":
        return linear.main(rest)
    if cmd == "metrics":
        return metrics.main(rest)
    if cmd == "install":
        return install.main(rest)

    sys.stderr.write(f"bmad-herdr: unknown command '{cmd}'. Run `bmad-herdr --help`.\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
