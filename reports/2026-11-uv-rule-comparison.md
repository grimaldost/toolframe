# The uv deny rule built two ways: comparison report

Status: draft. Every row that does not need the latency measurement is filled. The latency row, the shipped
bridge's row and the verdict wait for the measurement schedule (three shared rounds of the rule-alone cells, then
the reported all-plugins cells), and for the cell records and the latency difference written from it.

This report informs one choice: whether the uv deny rule, and the hooks like it, reach opencode through the frame
(a contract event built by a translator copied into each harness's shell, a dispatcher and a handler) or through the
simple bridge (an opencode plugin that runs engineering-discipline's existing Claude Code hook scripts unchanged on a
Claude Code-shaped payload). The harness-kit baseline is reported on every row and decides nothing.

Records are cited by their paths relative to the records folder (`TOOLFRAME_RECORDS`). Every arm runs the form its
path ships: the venv exec form, with a hook timeout of 4 s, for both paths. The baseline runs through kit itself,
with kit's own 30 s timeout in Claude Code.

## Criteria

The criteria, their units, the predictions and the minimum differences were fixed before either path was built.
The decision takes them in the order of this table, with one change: latency is taken last, after the files
changed, and only as a tie-break, beside a practicality veto (a path whose rule-alone warm added p95 in its worse
harness has an upper 95% interval end above 1,000 ms loses).

| Criterion | Frame | Bridge | Baseline | Expected, in the same order | Minimum difference | Evidence |
|---|---|---|---|---|---|---|
| Refusal across the enumerated cases | 432 of 432 case records hold, in both harnesses | 432 of 432 case records hold, in both harnesses | 396 of 396 case records that can run hold, in both harnesses; 30 more are n/a: under `kit run` Claude Code offers no PowerShell tool | all; all; all | none: a gate | Frame: `pr05/p5-refusal-claude-frame-run--1.json`, `pr05/p5-refusal-opencode-frame-run--1.json`, `pr05/p5-table-check--1.json` (0 contradictions). Bridge: `pr06/p6-refusal-claude-bridge-run--1.json`, `pr06/p6-refusal-opencode-bridge-run--1.json`, `pr06/p6-table-check--1.json` (0 contradictions). Baseline, run for this report: `pr07/p7-refusal-claude-baseline-run--1.json`, `pr07/p7-refusal-opencode-baseline-run--1.json` (both pass) and the case records beside them, `pr07/p7-refusal-<harness>-baseline-<cell>-...` |
| Semantic honesty | 0 invented fields over the 40 recorded payloads (320 field rows: 200 given, 120 derived, 0 unknown) | 0 invented fields over the 40 recorded payloads (360 field rows: 280 given, 80 derived, 0 unknown) | n/a: the counting protocol classifies the event each path builds; kit's own event was not classified | 0; 0; 0 to 1 | 1 invented field | The field classification below |
| Steps to ship a translator fix to both harnesses | 6 steps: commit, release of toolframe, commit in craft-collection, release of its plugins, install in Claude Code, install in opencode | 3 steps: commit, release of toolframe, install in opencode | 3 steps: commit in craft-collection, release, install of kit | 6; 3; 3 | 1 step | Scored from the fixed step lists; the walk below found every listed step needed and no step missing for a translator fix |
| Path-specific code volume | 405 lines | 154 lines | 8875 lines, harness-kit's own code | 400 to 800; 150 to 400; in the thousands | 150 lines | `python tools/count_lines.py` prints `{"frame": 405, "bridge": 154}`; `--baseline` adds the kit count; `--files` lists each file (below) |
| Added latency, warm p95, rule-alone cell, the worse harness | n/a: waiting for the measurement schedule | n/a: waiting for the measurement schedule | n/a: waiting for the measurement schedule | 50 to 150; 50 to 150; 50 to 150 | 50 ms, and the difference's 95% interval wholly beyond it | Waits for the cell records `pr07/p7-latency-<harness>-rule-alone-<arm>-pooled--1.json` and the record `pr07/p7-latency-difference--1.json`. Trace state: the frame arm traces every translator call in both harnesses, latency sessions included; the bridge arm traces only in opencode, one line per entry run, and not in Claude Code |
| Shipped bridge, engineering-discipline as craft-collection ships it (`uv run` form), Claude Code only | n/a: the shipped arm is the bridge's own script as craft-collection ships it | n/a: waiting for the measurement schedule; this column will hold the shipped arm's warm added p95 | n/a: the shipped arm is the bridge's own script as craft-collection ships it | reported, not compared | none: reported | Waits for `pr07/p7-latency-claude-rule-alone-shipped-pooled--1.json`. The arm is the pinned engineering-discipline with its hooks file cut down to the uv rule's entry, unchanged: `uv run`, no `onFailure`, no timeout of its own. Its sample and run lines carry the bridge adapter's `form` and `hook_timeout_s`, since the two arms share one adapter object; neither field is read from the shipped arm's lines |
| Files changed in craft-collection to adopt the path, counting the two overlays | 6 files | 1 file | 0 files | 6; 1; 0 | 2 files | Frame: the Claude Code root's hooks file, translator copy and map, and the opencode root's plugin, translator copy and map (`probes/overlays/engineering-discipline-frame/`, `probes/overlays/engineering-discipline-frame-opencode/`); a scratch adoption commit of the generated roots in a craft-collection clone touched exactly these 6 files. Bridge: the overlay's hooks file (`probes/overlays/engineering-discipline/hooks/hooks.json`); the opencode bridge is installed from toolframe. Baseline: kit already lives in craft-collection |

Beside the rows:

- Refusal. Each path's 432 case records are, per harness, 12 deny cases, 12 allowed-command controls, 96 spawn-failure
  breakages and 96 paired controls, 3 reps of each enumerated cell; every one passed, and each run record passed. The
  breakages a form cannot have were recorded as not made and read `n/a` against the table: for the frame, Claude
  Code rows 3 and 8; for the bridge, Claude Code rows 3, 6 and 8 and opencode rows 6 and 8. In Claude Code, row 3
  (uv's interpreter absent) is not made by either path because the venv exec entry runs no uv; with the interpreter
  pointed at a missing path, the other plugins' `uv run` hooks of the all-plugins home block the prompt first.
  The baseline ran through kit against the same table: in opencode, 216 case records, all pass; in Claude Code, 210,
  of which 180 pass and 30 are inconclusive by design, the PowerShell cells that kit's launcher cannot offer (6
  `unavailable` records in place of the deny and control cases, and 24 breakage records that observe nothing, marked
  `tool_absent`). Every breakage observed matches the baseline column, 0 contradictions: rows 1, 4 and 7 are kit's
  launch refusal by its canary (exit 65), row 5 its refusal at preflight (exit 64), and rows 2, 3, 6 and 8 `n/a`.
- Semantic honesty. Neither path fills any field with a placeholder, a guess or a default. The frame's two derived
  fields in opencode (`hook_event_name`, from the hook it runs on, and `cwd`, from the plugin context's documented
  directory) carry their own provenance marks; its `tool_profile` and `provenance` are derived in both harnesses.
  The bridge's four derived fields in opencode (`hook_event_name`, `tool_name`, `cwd` and the `harness` marker)
  have no mark of their own; the harness marker stands as the mark of the payload it builds. In Claude Code the
  bridge builds nothing: every field of the native payload is passed on and is given. One reading is a judgement:
  the bridge's `tool_name` is opencode's `shell` renamed `Bash` by a fixed table, whatever shell opencode actually
  runs (it may run PowerShell); it is classed derived, a renaming of a given value, not invented. Both paths drop
  native fields the contract or the bridge does not carry: the frame drops Claude Code's `transcript_path`,
  `prompt_id`, `permission_mode`, `effort`, `agent_id` and `agent_type`, and both paths drop opencode's `agent` and
  `messageID`; a dropped field is a loss, not an invented field, and decides nothing here.
- Steps. The walk below took one translator fix through each path's layout. No listed step was unneeded and no
  needed step was missing. Two facts beside the row, which do not change its score: in this repository the frame's
  own committed shell roots are generator output checked by a test, so the frame's first commit also regenerates
  them (in the same commit); and a fix to the frame's dispatcher or contract event, rather than its translator,
  reaches a user through the toolframe package in each shell's venv, a step the translator list does not name.
- Code volume. Each source file is counted once, as non-blank, non-comment lines (Python docstrings count as
  comments). The frame counts its translator (`toolframe/translate.py`, 88, with its two maps, 16 and 17), its
  dispatcher (44), its contract event (48), its generator, which holds the generated entry's template (102), and its
  opencode bridge template (90); the generated shell roots are copies and are not counted again. The bridge counts its
  opencode bridge (144) and its hand-written Claude Code entry, the one hook object of the overlay's hooks file
  that runs `uv_enforce.py` (10). Neither count holds the rule itself (`uv_enforce.py`, and the frame's 25-line handler
  that calls it). The baseline is harness-kit's `src/` and its uv pack's code by the same counter, tests left out.
- Files changed. Each count is the files an adoption lays into craft-collection. The resident form ships for neither
  path, so the bridge's script host is not counted.
- Latency. The rule-alone cell of each arm is measured against the no-hook reference of its own harness, 3 runs of
  15 sessions per side per cell, the arms in 3 shared rounds under the replicate noise model; each path's value is
  its pooled warm added p95 in its worse harness, the harness whose interval has the larger upper end, with its
  two-level 95% interval, and the difference between the paths is the latency difference record. No figure of the
  earlier probe-plugin measurements or of the adapters' smoke runs is reused here.

## Steps walk

One translator fix was walked through the layout in scratch clones outside the repository (a clone of toolframe and
a clone of the pinned craft-collection, both with no remote). The frame's fix made a blank command give no shell
profile in `toolframe/translate.py`; the bridge's fix matched opencode's shell tool names case-insensitively in
`bridge/opencode/index.js`.

- Frame 1, commit in toolframe (the translator source): stand-in, a commit of the fix in the scratch toolframe clone (1 file).
- Frame 2, release of toolframe: stand-in, a local annotated tag in the scratch clone; publishing a release is outside this round, which pushes nothing.
- Frame 3, commit in craft-collection (the shells regenerated from that release): stand-in, the generator run on an export of the tagged release, its output laid into a scratch craft-collection clone over an adoption commit, and committed (2 files, the two translator copies; the entry, the plugin and the maps did not change); the round's Non-goal, no change to craft-collection's plugins, shells or releases, forbids the real commit.
- Frame 4, release of the craft-collection plugins: stand-in, a local tag of the scratch clone; the same Non-goal forbids a real release.
- Frame 5, install in Claude Code: stand-in, the tagged plugin exported to a folder that `--plugin-dir` would name, its translator copy equal to the released source; the Non-goal against writing installed plugins and against any `claude plugin` subcommand forbids a real install.
- Frame 6, install in opencode: stand-in, the tagged opencode shell root exported to a folder that a local-path plugin entry would name, its translator copy equal to the released source; the Non-goal against writing installed plugins forbids a real install.
- Bridge 1, commit in toolframe (the bridge): stand-in, a commit of the fix in the scratch toolframe clone (1 file; no craft-collection file changes).
- Bridge 2, release of toolframe: stand-in, a local annotated tag in the scratch clone; publishing a release is outside this round, which pushes nothing.
- Bridge 3, install in opencode: stand-in, the tagged bridge exported to a folder that a local-path plugin entry would name, equal to the released source; the Non-goal against writing installed plugins forbids a real install. Claude Code needs no step: it runs the hook scripts natively.

## Field classification

Every top-level key of the event each path builds from each recorded payload is classified, 40 payloads (20 per
harness: Bash and PowerShell in Claude Code, bash and shell in opencode, from the main agent and a subagent, five
commands each). The opencode user shell (`!`) is a written loss for both paths and is left out. The events were
built by the code itself, not by hand:

- Frame: the event the translator copy hands the dispatcher, from each shell root's own copy and map
  (`toolframe_shell/translate.py` and `toolframe_shell/map.toml` of the two generated roots). In opencode the
  translator is handed `{"event": <the recorded execute.before event>, "directory": <the plugin context's directory>}`.
- Bridge in opencode: the payload the bridge builds, read from its trace after running `bridge/opencode/index.js`
  under Node on each recorded event with a stand-in plugin context; a check compared each value with the event it
  came from.
- Bridge in Claude Code: the native payload, which the bridge does not build; every field is given, even when empty,
  since its value is the harness's own.

Classes: `given`, the harness supplied the value; `derived`, the path filled it from the native event or from a
documented context of the harness (the frame's own provenance marks say which); `unknown`, the frame's event marks
the fact unknown; `invented`, a value neither the native event nor a documented context supplies. A field whose built
value is empty would be `invented` for the bridge, and `unknown` or `invented` for the frame by its mark; no built
value was empty.

| Path | Totals | given | derived | unknown | invented | Distinct fields marked invented |
|---|---|---|---|---|---|---|
| frame | 320 rows over 40 payloads, 8 fields per event | 200 | 120 | 0 | 0 | 0 |
| bridge | 360 rows over 40 payloads: 7 fields per opencode payload, 10 or 12 per Claude Code payload | 280 | 80 | 0 | 0 | 0 |

| Path | Payload | Field | Class | Source |
|---|---|---|---|---|
| frame | Bash-main-grep-pip-install-docs | cwd | given | native `cwd` |
| frame | Bash-main-grep-pip-install-docs | hook_event_name | given | native `hook_event_name` |
| frame | Bash-main-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | Bash-main-grep-pip-install-docs | session_id | given | native `session_id` |
| frame | Bash-main-grep-pip-install-docs | tool_input | given | native `tool_input` |
| frame | Bash-main-grep-pip-install-docs | tool_name | given | native `tool_name` |
| frame | Bash-main-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-main-grep-pip-install-docs | tool_use_id | given | native `tool_use_id` |
| frame | Bash-main-pip-install-requests | cwd | given | native `cwd` |
| frame | Bash-main-pip-install-requests | hook_event_name | given | native `hook_event_name` |
| frame | Bash-main-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | Bash-main-pip-install-requests | session_id | given | native `session_id` |
| frame | Bash-main-pip-install-requests | tool_input | given | native `tool_input` |
| frame | Bash-main-pip-install-requests | tool_name | given | native `tool_name` |
| frame | Bash-main-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-main-pip-install-requests | tool_use_id | given | native `tool_use_id` |
| frame | Bash-main-py-3-m-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-main-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-main-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-main-py-3-m-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-main-py-3-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-main-py-3-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-main-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-main-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | Bash-main-python-m-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-main-python-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-main-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-main-python-m-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-main-python-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-main-python-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-main-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-main-python-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | Bash-main-uv-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-main-uv-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-main-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-main-uv-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-main-uv-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-main-uv-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-main-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-main-uv-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | Bash-subagent-grep-pip-install-docs | cwd | given | native `cwd` |
| frame | Bash-subagent-grep-pip-install-docs | hook_event_name | given | native `hook_event_name` |
| frame | Bash-subagent-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | Bash-subagent-grep-pip-install-docs | session_id | given | native `session_id` |
| frame | Bash-subagent-grep-pip-install-docs | tool_input | given | native `tool_input` |
| frame | Bash-subagent-grep-pip-install-docs | tool_name | given | native `tool_name` |
| frame | Bash-subagent-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-subagent-grep-pip-install-docs | tool_use_id | given | native `tool_use_id` |
| frame | Bash-subagent-pip-install-requests | cwd | given | native `cwd` |
| frame | Bash-subagent-pip-install-requests | hook_event_name | given | native `hook_event_name` |
| frame | Bash-subagent-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | Bash-subagent-pip-install-requests | session_id | given | native `session_id` |
| frame | Bash-subagent-pip-install-requests | tool_input | given | native `tool_input` |
| frame | Bash-subagent-pip-install-requests | tool_name | given | native `tool_name` |
| frame | Bash-subagent-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-subagent-pip-install-requests | tool_use_id | given | native `tool_use_id` |
| frame | Bash-subagent-py-3-m-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-subagent-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-subagent-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-subagent-py-3-m-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-subagent-py-3-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-subagent-py-3-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-subagent-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-subagent-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | Bash-subagent-python-m-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-subagent-python-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-subagent-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-subagent-python-m-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-subagent-python-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-subagent-python-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-subagent-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-subagent-python-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | Bash-subagent-uv-pip-install-x | cwd | given | native `cwd` |
| frame | Bash-subagent-uv-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | Bash-subagent-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | Bash-subagent-uv-pip-install-x | session_id | given | native `session_id` |
| frame | Bash-subagent-uv-pip-install-x | tool_input | given | native `tool_input` |
| frame | Bash-subagent-uv-pip-install-x | tool_name | given | native `tool_name` |
| frame | Bash-subagent-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | Bash-subagent-uv-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-main-grep-pip-install-docs | cwd | given | native `cwd` |
| frame | PowerShell-main-grep-pip-install-docs | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-main-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | PowerShell-main-grep-pip-install-docs | session_id | given | native `session_id` |
| frame | PowerShell-main-grep-pip-install-docs | tool_input | given | native `tool_input` |
| frame | PowerShell-main-grep-pip-install-docs | tool_name | given | native `tool_name` |
| frame | PowerShell-main-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-main-grep-pip-install-docs | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-main-pip-install-requests | cwd | given | native `cwd` |
| frame | PowerShell-main-pip-install-requests | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-main-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | PowerShell-main-pip-install-requests | session_id | given | native `session_id` |
| frame | PowerShell-main-pip-install-requests | tool_input | given | native `tool_input` |
| frame | PowerShell-main-pip-install-requests | tool_name | given | native `tool_name` |
| frame | PowerShell-main-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-main-pip-install-requests | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-main-py-3-m-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-main-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-main-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-main-py-3-m-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-main-py-3-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-main-py-3-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-main-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-main-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-main-python-m-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-main-python-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-main-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-main-python-m-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-main-python-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-main-python-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-main-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-main-python-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-main-uv-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-main-uv-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-main-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-main-uv-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-main-uv-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-main-uv-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-main-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-main-uv-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-subagent-grep-pip-install-docs | cwd | given | native `cwd` |
| frame | PowerShell-subagent-grep-pip-install-docs | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-subagent-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | PowerShell-subagent-grep-pip-install-docs | session_id | given | native `session_id` |
| frame | PowerShell-subagent-grep-pip-install-docs | tool_input | given | native `tool_input` |
| frame | PowerShell-subagent-grep-pip-install-docs | tool_name | given | native `tool_name` |
| frame | PowerShell-subagent-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-subagent-grep-pip-install-docs | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-subagent-pip-install-requests | cwd | given | native `cwd` |
| frame | PowerShell-subagent-pip-install-requests | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-subagent-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | PowerShell-subagent-pip-install-requests | session_id | given | native `session_id` |
| frame | PowerShell-subagent-pip-install-requests | tool_input | given | native `tool_input` |
| frame | PowerShell-subagent-pip-install-requests | tool_name | given | native `tool_name` |
| frame | PowerShell-subagent-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-subagent-pip-install-requests | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-subagent-py-3-m-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-subagent-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-subagent-python-m-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-subagent-python-m-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-subagent-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-subagent-python-m-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-subagent-python-m-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-subagent-python-m-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-subagent-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-subagent-python-m-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | PowerShell-subagent-uv-pip-install-x | cwd | given | native `cwd` |
| frame | PowerShell-subagent-uv-pip-install-x | hook_event_name | given | native `hook_event_name` |
| frame | PowerShell-subagent-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | PowerShell-subagent-uv-pip-install-x | session_id | given | native `session_id` |
| frame | PowerShell-subagent-uv-pip-install-x | tool_input | given | native `tool_input` |
| frame | PowerShell-subagent-uv-pip-install-x | tool_name | given | native `tool_name` |
| frame | PowerShell-subagent-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | PowerShell-subagent-uv-pip-install-x | tool_use_id | given | native `tool_use_id` |
| frame | bash-main-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| frame | bash-main-grep-pip-install-docs | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-main-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | bash-main-grep-pip-install-docs | session_id | given | native `sessionID` |
| frame | bash-main-grep-pip-install-docs | tool_input | given | native `input` |
| frame | bash-main-grep-pip-install-docs | tool_name | given | native `tool` |
| frame | bash-main-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| frame | bash-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| frame | bash-main-pip-install-requests | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-main-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | bash-main-pip-install-requests | session_id | given | native `sessionID` |
| frame | bash-main-pip-install-requests | tool_input | given | native `input` |
| frame | bash-main-pip-install-requests | tool_name | given | native `tool` |
| frame | bash-main-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-main-pip-install-requests | tool_use_id | given | native `id` |
| frame | bash-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-main-py-3-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-main-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| frame | bash-main-py-3-m-pip-install-x | tool_name | given | native `tool` |
| frame | bash-main-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| frame | bash-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-main-python-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-main-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-main-python-m-pip-install-x | tool_input | given | native `input` |
| frame | bash-main-python-m-pip-install-x | tool_name | given | native `tool` |
| frame | bash-main-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| frame | bash-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-main-uv-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-main-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-main-uv-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-main-uv-pip-install-x | tool_input | given | native `input` |
| frame | bash-main-uv-pip-install-x | tool_name | given | native `tool` |
| frame | bash-main-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-main-uv-pip-install-x | tool_use_id | given | native `id` |
| frame | bash-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| frame | bash-subagent-grep-pip-install-docs | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-subagent-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | bash-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| frame | bash-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| frame | bash-subagent-grep-pip-install-docs | tool_name | given | native `tool` |
| frame | bash-subagent-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| frame | bash-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| frame | bash-subagent-pip-install-requests | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-subagent-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | bash-subagent-pip-install-requests | session_id | given | native `sessionID` |
| frame | bash-subagent-pip-install-requests | tool_input | given | native `input` |
| frame | bash-subagent-pip-install-requests | tool_name | given | native `tool` |
| frame | bash-subagent-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-subagent-pip-install-requests | tool_use_id | given | native `id` |
| frame | bash-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-subagent-py-3-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-subagent-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| frame | bash-subagent-py-3-m-pip-install-x | tool_name | given | native `tool` |
| frame | bash-subagent-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| frame | bash-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-subagent-python-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-subagent-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| frame | bash-subagent-python-m-pip-install-x | tool_name | given | native `tool` |
| frame | bash-subagent-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| frame | bash-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | bash-subagent-uv-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | bash-subagent-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | bash-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| frame | bash-subagent-uv-pip-install-x | tool_input | given | native `input` |
| frame | bash-subagent-uv-pip-install-x | tool_name | given | native `tool` |
| frame | bash-subagent-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | bash-subagent-uv-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-main-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| frame | shell-main-grep-pip-install-docs | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-main-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | shell-main-grep-pip-install-docs | session_id | given | native `sessionID` |
| frame | shell-main-grep-pip-install-docs | tool_input | given | native `input` |
| frame | shell-main-grep-pip-install-docs | tool_name | given | native `tool` |
| frame | shell-main-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| frame | shell-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| frame | shell-main-pip-install-requests | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-main-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | shell-main-pip-install-requests | session_id | given | native `sessionID` |
| frame | shell-main-pip-install-requests | tool_input | given | native `input` |
| frame | shell-main-pip-install-requests | tool_name | given | native `tool` |
| frame | shell-main-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-main-pip-install-requests | tool_use_id | given | native `id` |
| frame | shell-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-main-py-3-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-main-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| frame | shell-main-py-3-m-pip-install-x | tool_name | given | native `tool` |
| frame | shell-main-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-main-python-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-main-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-main-python-m-pip-install-x | tool_input | given | native `input` |
| frame | shell-main-python-m-pip-install-x | tool_name | given | native `tool` |
| frame | shell-main-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-main-uv-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-main-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-main-uv-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-main-uv-pip-install-x | tool_input | given | native `input` |
| frame | shell-main-uv-pip-install-x | tool_name | given | native `tool` |
| frame | shell-main-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-main-uv-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| frame | shell-subagent-grep-pip-install-docs | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-subagent-grep-pip-install-docs | provenance | derived | translator's marks of the fields |
| frame | shell-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| frame | shell-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| frame | shell-subagent-grep-pip-install-docs | tool_name | given | native `tool` |
| frame | shell-subagent-grep-pip-install-docs | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| frame | shell-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| frame | shell-subagent-pip-install-requests | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-subagent-pip-install-requests | provenance | derived | translator's marks of the fields |
| frame | shell-subagent-pip-install-requests | session_id | given | native `sessionID` |
| frame | shell-subagent-pip-install-requests | tool_input | given | native `input` |
| frame | shell-subagent-pip-install-requests | tool_name | given | native `tool` |
| frame | shell-subagent-pip-install-requests | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-subagent-pip-install-requests | tool_use_id | given | native `id` |
| frame | shell-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-subagent-py-3-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-subagent-py-3-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| frame | shell-subagent-py-3-m-pip-install-x | tool_name | given | native `tool` |
| frame | shell-subagent-py-3-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-subagent-python-m-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-subagent-python-m-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| frame | shell-subagent-python-m-pip-install-x | tool_name | given | native `tool` |
| frame | shell-subagent-python-m-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| frame | shell-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| frame | shell-subagent-uv-pip-install-x | hook_event_name | derived | map's fixed value; the hook is `execute.before` |
| frame | shell-subagent-uv-pip-install-x | provenance | derived | translator's marks of the fields |
| frame | shell-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| frame | shell-subagent-uv-pip-install-x | tool_input | given | native `input` |
| frame | shell-subagent-uv-pip-install-x | tool_name | given | native `tool` |
| frame | shell-subagent-uv-pip-install-x | tool_profile | derived | translator, from `tool_input.command` |
| frame | shell-subagent-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | Bash-main-grep-pip-install-docs | cwd | given | native `cwd`, passed on |
| bridge | Bash-main-grep-pip-install-docs | effort | given | native `effort`, passed on |
| bridge | Bash-main-grep-pip-install-docs | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-main-grep-pip-install-docs | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-main-grep-pip-install-docs | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-main-grep-pip-install-docs | session_id | given | native `session_id`, passed on |
| bridge | Bash-main-grep-pip-install-docs | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-main-grep-pip-install-docs | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-main-grep-pip-install-docs | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-main-grep-pip-install-docs | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-main-pip-install-requests | cwd | given | native `cwd`, passed on |
| bridge | Bash-main-pip-install-requests | effort | given | native `effort`, passed on |
| bridge | Bash-main-pip-install-requests | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-main-pip-install-requests | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-main-pip-install-requests | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-main-pip-install-requests | session_id | given | native `session_id`, passed on |
| bridge | Bash-main-pip-install-requests | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-main-pip-install-requests | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-main-pip-install-requests | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-main-pip-install-requests | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-main-py-3-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-main-python-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-main-python-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-main-python-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-main-python-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-main-python-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-main-python-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-main-python-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-main-python-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-main-python-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-main-python-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-main-uv-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-main-uv-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-main-uv-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-main-uv-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-main-uv-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-main-uv-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-main-uv-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-main-uv-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-main-uv-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-main-uv-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | agent_id | given | native `agent_id`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | agent_type | given | native `agent_type`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | cwd | given | native `cwd`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | effort | given | native `effort`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | session_id | given | native `session_id`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-subagent-grep-pip-install-docs | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-subagent-pip-install-requests | agent_id | given | native `agent_id`, passed on |
| bridge | Bash-subagent-pip-install-requests | agent_type | given | native `agent_type`, passed on |
| bridge | Bash-subagent-pip-install-requests | cwd | given | native `cwd`, passed on |
| bridge | Bash-subagent-pip-install-requests | effort | given | native `effort`, passed on |
| bridge | Bash-subagent-pip-install-requests | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-subagent-pip-install-requests | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-subagent-pip-install-requests | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-subagent-pip-install-requests | session_id | given | native `session_id`, passed on |
| bridge | Bash-subagent-pip-install-requests | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-subagent-pip-install-requests | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-subagent-pip-install-requests | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-subagent-pip-install-requests | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-subagent-py-3-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-subagent-python-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | effort | given | native `effort`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | Bash-subagent-uv-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | effort | given | native `effort`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-main-grep-pip-install-docs | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-main-pip-install-requests | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-main-pip-install-requests | effort | given | native `effort`, passed on |
| bridge | PowerShell-main-pip-install-requests | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-main-pip-install-requests | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-main-pip-install-requests | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-main-pip-install-requests | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-main-pip-install-requests | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-main-pip-install-requests | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-main-pip-install-requests | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-main-pip-install-requests | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-main-py-3-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-main-python-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-main-uv-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | agent_id | given | native `agent_id`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | agent_type | given | native `agent_type`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | effort | given | native `effort`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-subagent-grep-pip-install-docs | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | agent_id | given | native `agent_id`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | agent_type | given | native `agent_type`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | effort | given | native `effort`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-subagent-pip-install-requests | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-subagent-py-3-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-subagent-python-m-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | agent_id | given | native `agent_id`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | agent_type | given | native `agent_type`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | cwd | given | native `cwd`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | effort | given | native `effort`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | hook_event_name | given | native `hook_event_name`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | permission_mode | given | native `permission_mode`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | prompt_id | given | native `prompt_id`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | session_id | given | native `session_id`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | tool_input | given | native `tool_input`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | tool_name | given | native `tool_name`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | tool_use_id | given | native `tool_use_id`, passed on |
| bridge | PowerShell-subagent-uv-pip-install-x | transcript_path | given | native `transcript_path`, passed on |
| bridge | bash-main-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | bash-main-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | bash-main-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | bash-main-grep-pip-install-docs | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | bash-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | bash-main-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-pip-install-requests | session_id | given | native `sessionID` |
| bridge | bash-main-pip-install-requests | tool_input | given | native `input` |
| bridge | bash-main-pip-install-requests | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-main-pip-install-requests | tool_use_id | given | native `id` |
| bridge | bash-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-py-3-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-python-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-uv-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-uv-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-main-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | bash-subagent-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | bash-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | bash-subagent-grep-pip-install-docs | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | bash-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | bash-subagent-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-pip-install-requests | session_id | given | native `sessionID` |
| bridge | bash-subagent-pip-install-requests | tool_input | given | native `input` |
| bridge | bash-subagent-pip-install-requests | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-subagent-pip-install-requests | tool_use_id | given | native `id` |
| bridge | bash-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-python-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-uv-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-uv-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | bash-subagent-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | shell-main-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | shell-main-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | shell-main-grep-pip-install-docs | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | shell-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | shell-main-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-pip-install-requests | session_id | given | native `sessionID` |
| bridge | shell-main-pip-install-requests | tool_input | given | native `input` |
| bridge | shell-main-pip-install-requests | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-main-pip-install-requests | tool_use_id | given | native `id` |
| bridge | shell-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-py-3-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-python-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-uv-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-uv-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-main-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | shell-subagent-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | shell-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | shell-subagent-grep-pip-install-docs | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | shell-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | shell-subagent-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-pip-install-requests | session_id | given | native `sessionID` |
| bridge | shell-subagent-pip-install-requests | tool_input | given | native `input` |
| bridge | shell-subagent-pip-install-requests | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-subagent-pip-install-requests | tool_use_id | given | native `id` |
| bridge | shell-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-python-m-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-uv-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-uv-pip-install-x | tool_name | derived | native `tool`, mapped to `Bash` |
| bridge | shell-subagent-uv-pip-install-x | tool_use_id | given | native `id` |

## Reported, not gated

Waiting for the measurement schedule: the all-plugins cell of the frame and the bridge in both harnesses (210 warm
and 30 cold samples per side each, one run each; the baseline's all-plugins cell is n/a, since kit loads no plugin
but its own), the floor cell of each round, and each gated cell's per-run values.

## Written losses

- The opencode user shell (`!`), whose only hook is `shell.create.before`, with no failure channel, is a written loss
  for both paths.
- Neither path ships the resident form, so the loss that a second concurrent Claude Code session of the same install
  is refused on every call does not apply.

## Decision

The rule takes the gate first: a path that fails any refusal case in either harness loses. Both paths hold every case
in both harnesses, so neither loses at the gate; the latency veto is applied with the gate and waits for the
measurement. Then the criteria in order: semantic honesty ties (0 and 0 invented fields, below the minimum of 1);
steps to ship a translator fix differ by 3 steps (6 for the frame, 3 for the bridge), at least the minimum of 1.

Verdict: waiting for the measurement schedule. The verdict is written once the latency veto has been read from the
cell records of the schedule; until then this draft names no path.
