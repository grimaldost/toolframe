# toolframe

Experimental, version 0.x: nothing here is stable, and every interface may change between versions.

toolframe probes how coding-agent harnesses (Claude Code and opencode) run hooks, and builds a uv deny rule (refuse
`pip install` inside a uv project) two ways so the two can be compared. This first part holds the probe harness:
isolated test homes, a local stub model, a pip shim, a typed probe record with its checker, and a refusal runner.

## Layout

| Path | What it is |
|---|---|
| `probes/record.py` | The probe record: its sixteen fields and `validate` |
| `tools/check_probe.py` | Checks record files; exits 1 on any invalid record |
| `probes/homes/` | Test homes, the allow-list environment of every harness process, the smoke (`smoke.py`) and the binary facts (`binaries.py`) |
| `probes/stub_model/` | The stub model, scripted per conversation, which is also the test homes' proxy and logs every request |
| `probes/shims/` | The pip shim: `pip` and `pip.cmd`, which append their arguments to a marker file and do nothing else |
| `probes/refusal.py` | The refusal runner |
| `probes/paths/` | The adapters the runner drives each path through; `__init__.py` holds their Protocols |
| `probes/expected_outcomes.toml` | The pre-registered outcome of each spawn-failure case, per execution form |

## The shared environment

The code reads every machine path from these variables and from none written into it:

| Variable | What it names |
|---|---|
| `TOOLFRAME_CRAFT_COLLECTION` | A clean clone of craft-collection at the pinned commit; its harness-kit stub and kit are read from it |
| `TOOLFRAME_PROBE_ROOT` | The folder the test homes go under; its last segment names the task (`pr01`) |
| `TOOLFRAME_RECORDS` | The folder records go under, `<task>/` per task; records never enter this repository |
| `TOOLFRAME_CLAUDE_BIN`, `TOOLFRAME_OPENCODE_BIN` | The harness copies, invoked by absolute path |
| `TOOLFRAME_PYTHON` | The Python interpreter that runs kit and builds every environment |

## Running

```
uv run python -m pytest -q
uv run python tools/check_probe.py <record.json> [...]
uv run python probes/homes/smoke.py --harness <claude|opencode> --home <test|kit> [--cell <tool>-<agent kind>]
uv run python probes/homes/binaries.py
uv run python probes/refusal.py --harness <claude|opencode> --path <adapter> [--cell <tool>-<agent kind>] [--reps N]
uv run python probes/refusal.py --table-check <probe id>
```

Every harness runs only in a test home under `TOOLFRAME_PROBE_ROOT`, against the stub model, with no provider key,
no git credential and no real pip on its PATH. The runner and the smoke leave the test homes in place when they end;
whoever set the probe root removes it.

## Isolation, as measured

- Git Bash mounts the user's temporary folder as `/tmp`, whatever `TEMP` says, so a path under it prints as `/tmp/...`.
  The shim folder of each session therefore lies under the records folder, never under a temporary folder.
- opencode 2.2.5 reads the user's `~/.claude/skills` whatever `HOME`, `USERPROFILE` and `OPENCODE_TEST_HOME` say, and
  fetches its model list from the network: its test homes set `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` and
  `OPENCODE_DISABLE_MODELS_FETCH`.
- opencode 2.2.5 runs a `bash` call as `shell`, in the first of pwsh, powershell and Git Bash it finds, so a `bash`
  cell runs with no PowerShell folder on its PATH.
- Claude Code 2.1.316 offers its PowerShell tool only with `CLAUDE_CODE_USE_POWERSHELL_TOOL=1`, which the test homes
  set and kit's launcher does not pass.
