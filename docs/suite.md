# The suite, and where each part runs

`.github/workflows/ci.yml` runs the suite on every pull request and on every push to `main`. It uses no coding-agent
harness, no credential and no live record; the network is used only before the tests, to fetch the interpreter, pytest,
ruff, the build backend and a clone of craft-collection at the commit the committed list was recorded on.

| Part | Linux | Windows | What it holds |
|---|---|---|---|
| `bridge` | yes | yes | The opencode adapter: its runner, its plugin under Node, payloads, session events |
| `parity` | yes | yes | The parity replay's own parts, and its controls |
| `replay-rest`, `replay-uv-1` to `-3` | no | yes | The committed list against a whole replay without cache: every row's calls, run both ways. The uv rule's 4,444 calls, most of the time, are divided in three |
| `replay-partial` | no | yes | The other tests marked `committed_list`: replays of one entry, and runs that must fail |
| `guard` | no | yes | The shell guard |
| `launcher` | yes | yes | The launcher: policy, rendered home, refusals, relay |
| `probes` | no | yes | The probes, their records and the checkers |

`python -m tools.suite_part <part>` runs one part. Together the parts hold every test of the suite and every call of a
whole replay, which `tests/test_suite_workflow.py` and `tests/parity/test_replay_parts.py` check.

The shell guard and the probes are Windows programs: they read Windows paths, Git Bash's mounts and the Windows process
interface. Their tests are not run on Linux. In `bridge`, the file calls recorded on Windows are skipped on Linux. So are,
in `launcher`, the cases of a form only Windows has (a planted `.exe` or `.cmd`, the current folder before PATH), and the
four of a plugin's own Python environment, which holds links there that a start refuses for now. The suite says that the
launcher's parts hold on Linux, and not that a session runs there: `toolframe setup` still installs on Windows only.

## What does not run on GitHub

- **Live sessions.** The cells of `probes/guard_cells.py`, `probes/e2e_session.py` and the tests that open opencode or
  Claude Code need the harness binaries (`TOOLFRAME_OPENCODE_BIN`, `TOOLFRAME_CLAUDE_BIN`).
- **Tests that compare with the removed harness-kit** (`TOOLFRAME_KIT_REFERENCE`), which is in no public branch.
- **The check of the live records** beside the list (`TOOLFRAME_RECORDS`), which never enter this repository. One row,
  `ruff_format`, is accepted only beside one: on GitHub its calls are compared like every other row's, and the replay
  must refuse the row for the missing record and for nothing else.

Each of these tests skips and says which variable it needs; the job's log lists them. Before a release, run the whole
suite on a machine that has them:

```
uv run python -m pytest -q
```

## When a pin changes

`CRAFT_COLLECTION_SHA` in the workflow is the commit the parity records in `toolframe/bridge/allowed/parity/` name. A new
list and the new pin go in the same pull request: `tests/test_suite_workflow.py` fails when they differ.
