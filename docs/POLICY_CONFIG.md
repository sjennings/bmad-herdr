# Repository Configuration (`.bmad-herdr.json`)

`bmad-herdr` works out of the box with zero configuration. To add project-specific policy guardrails or custom build-lock patterns, create `.bmad-herdr.json` at the root of your repository.

## Example `.bmad-herdr.json`

```json
{
  "policy": {
    "protected_paths": [
      "docs/design/"
    ],
    "forbidden_paths": [
      "secrets/",
      "build_keys/"
    ],
    "installer_owned_prefixes": [
      ".agents/skills/bmad",
      ".agents/skills/bmod-",
      "_bmad/scripts/",
      "_bmad/method/"
    ],
    "installer_owned_files": [
      "skills-lock.json"
    ],
    "forbidden_patterns": [
      {
        "rule": "no-framework-in-core",
        "path_prefixes": ["src/core/"],
        "extensions": [".ts", ".cs"],
        "regex": "^\\s*import\\s+.*framework-ui",
        "message": "Core domain layer must not import UI framework modules"
      }
    ],
    "check_commands": [
      {
        "rule": "portable-paths",
        "argv": ["python3", "{root}/tools/check_portable_paths.py"],
        "pass_changed_nul": true
      }
    ]
  },
  "verify": {
    "build_lock_patterns": [
      "run-engine-tests\\.sh\\b"
    ]
  }
}
```

## Fields

### `policy`

Evaluated by `bmad-herdr dispatch policy-check --root <root> --baseline <rev>`:

- `protected_paths`: Path prefixes that cannot be edited without `--allow-protected-edits`.
- `forbidden_paths`: Path prefixes that must never be modified by autonomous agents.
- `installer_owned_prefixes` / `installer_owned_files`: Defaults to BMad's installer-owned paths (`.agents/skills/bmad*`, `_bmad/scripts/`, `_bmad/method/`, `skills-lock.json`).
- `forbidden_patterns`: Regex checks run on changed files matching `path_prefixes` and/or `extensions`.
- `check_commands`: External validator commands (`{root}` is expanded to the resolved repository path). When `pass_changed_nul` is `true`, NUL-delimited changed file paths are passed on stdin.

### `verify`

Evaluated by `bmad-herdr verify`:

- `build_lock_patterns`: Additional regex patterns (appended to the built-in defaults for `dotnet`, `cargo`, `npm`/`pnpm`/`yarn`/`bun`, `make`/`cmake`/`gradle`/`mvn`, and `pytest`) marking commands that must run serially instead of in parallel.
