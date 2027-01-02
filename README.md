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
| `probes/shims/` | The pip shim: `pip` and `pip.cmd`, committed here, which append their arguments to a marker file and do nothing else; each session gets a byte-for-byte copy |
| `probes/refusal.py` | The refusal runner |
| `probes/paths/` | The adapters the runner drives each path through; `__init__.py` holds their Protocols |
| `probes/expected_outcomes.toml` | The expected-outcomes table: the pre-registered outcome of each spawn-failure case (a row, one way of breaking the rule) per execution form or baseline (a column) |

## The expected-outcomes table

Each cell holds one of these words: `setting` (blocked by the harness's failure setting, such as Claude Code's
`onFailure: "block"` or a throw in an opencode plugin, and attributed to it against a paired control that lets the
call through), `own deny` (blocked by the rule's own process, such as an exit 2, and not attributable to the
setting), `launch` (refused at launch, before any model request), or `n/a` (a breakage the form cannot have). The
refusal runner reads the cell of each breakage it makes; a record that observes another word carries `contradicts`,
and `refusal.py --table-check` lists those. A cell that expects `setting` and is not seen attributed fails.

## Writing an adapter

A path is driven only through its adapter, a module of `probes/paths/`:

- The module's name is the path's `--path` value, and it is the word the table's split cells use for it (a cell
  reading `own deny for the frame, n/a for the bridge` gives `own deny` to the adapter named `frame`).
- The module defines `ADAPTER`, an object holding every member of `PathAdapter` (`probes/paths/__init__.py`); the
  runner loads it by the module's name and names no adapter itself.
- A module whose name starts with `_` or ends in `_setup` is no adapter: `<path>_setup.py` holds the helpers that
  build a path's test homes.
- `all_plugins_home` returns None when the path loads no other plugin; otherwise every case runs in that home.
- `make_breakage` returns a `Breakage` whose `reasons` give the breakage's own text for `setting` and `own deny`;
  a block whose tool result carries none of them is attributed to nothing.
- `launch` reports its entry's hook timeout, in seconds, as `hook_timeout_s` in the facts of the `Launch` it
  returns. The runner stores it in each session record, and refuses a launch in a home that loads a hook (every
  home it runs a case in) that leaves it out.

## The shared environment

The code reads every machine path from these variables and from none written into it:

| Variable | What it names |
|---|---|
| `TOOLFRAME_CRAFT_COLLECTION` | A clean clone of craft-collection at the pinned commit; its harness-kit stub and kit are read from it |
| `TOOLFRAME_CRAFT_PROMPT_ORIGIN` | A craft-collection clone whose session-workflow is 0.33.0 or later; the tests of the prompt's origin with the real owner-acts gate read the gate from it, else from `TOOLFRAME_CRAFT_COLLECTION`, and skip below 0.33.0 (the pin is 0.33.0, so they run against a clone at the pinned commit) |
| `TOOLFRAME_PROBE_ROOT` | The folder the test homes go under; its last segment names the task (`pr01`) |
| `TOOLFRAME_RECORDS` | The folder records go under, `<task>/` per task; records never enter this repository |
| `TOOLFRAME_CLAUDE_BIN`, `TOOLFRAME_OPENCODE_BIN` | The harness copies, invoked by absolute path |
| `TOOLFRAME_PYTHON` | The Python interpreter that runs kit and builds every environment, and that UV_PYTHON names in every session |

## Running

```
uv run python -m pytest -q
uv run python tools/check_probe.py <record.json> [...]
uv run python probes/homes/smoke.py --harness <claude|opencode> --home <test|kit> [--cell <tool>-<agent kind>]
uv run python probes/homes/binaries.py
uv run python probes/refusal.py --harness <claude|opencode> --path <adapter> [--cell <tool>-<agent kind>] [--reps N]
uv run python probes/refusal.py --table-check <probe id>
```

GitHub runs the part of the suite that needs no harness; which part runs where, and what does not run there, is in
[docs/suite.md](docs/suite.md).

The smoke and the refusal runner exit 0 when no record they wrote fails, 1 when one fails (for the runner, when
its run record's verdict is `fail`), and 2 on a setup error.

Every harness runs only in a test home under `TOOLFRAME_PROBE_ROOT`, against the stub model, with no provider key,
no git credential and no real pip on its PATH; a `--version` call gets the same environment. No folder on that PATH
holds a pip, a harness binary or a Python launcher: uv reaches it as a copy of its executables in a folder of the
run, and the Windows folder, which holds `py.exe`, is left out. System32 stays on it, with the WSL launchers it
holds (see "Isolation, as measured"). The runner and the smoke note the size and time of
the real user's opencode database files before and after each run, and fail it when the database or its
write-ahead log changed, which only a write does. A change of the shared-memory file alone, which any reader's open
makes, is written in the records as a note and fails nothing; whether a harness reads the real database is judged
from its environment instead. They leave the test homes in place when they end, with the overlays, the shell roots
and the sessions' work folders built in them; whoever set the probe root removes it.

## Isolation, as measured

- Git Bash mounts the user's temporary folder (`%LOCALAPPDATA%\Temp`) as `/tmp`, whatever `TEMP` says, so a path
  under it prints as `/tmp/...`; the shim check maps `/tmp/` back to that folder. The shim folder of each session
  lies under the records folder.
- opencode 2.2.5 reads the user's `~/.claude/skills` whatever `HOME`, `USERPROFILE` and `OPENCODE_TEST_HOME` say, and
  fetches its model list from the network: its test homes set `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` and
  `OPENCODE_DISABLE_MODELS_FETCH`.
- opencode 2.2.5 runs a `bash` call as `shell`, in the first of pwsh, powershell and Git Bash it finds, so a `bash`
  cell runs with no PowerShell folder on its PATH.
- Claude Code 2.1.316 offers its PowerShell tool only with `CLAUDE_CODE_USE_POWERSHELL_TOOL=1`, which the test homes
  set and kit's launcher does not pass, so under `kit run` its PowerShell cells are recorded as `unavailable`.
- System32 stays on every session PATH, since Windows programs need it, and it holds the WSL launchers `wsl.exe`
  and `bash.exe` where WSL is installed. They stay reachable from a harness's shell tool, and through them a Linux
  environment whose programs and network the allow list does not govern. The isolation does not cover them: only
  the scripted commands run, and none of them calls a WSL launcher.
