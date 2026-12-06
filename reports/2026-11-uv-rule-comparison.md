# The uv deny rule built two ways: comparison report

Status: complete. Every row is filled from its records, the latency rows from one measurement schedule (three
shared rounds of the rule-alone cells, the reported all-plugins cells, then one redo block), run on 2026-12-06 inside
one measurement window whose start and end were both attested with Windows Defender on, and from the cell records
and the latency difference written from it.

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
| Refusal across the enumerated cases | 72 of 72 cases held, each in 3 of 3 reps (216 case records), over both harnesses; 8 more are n/a: breakages the form cannot make (Claude Code rows 3 and 8, in its 4 cells). With the 192 paired controls, 432 records, all pass | 60 of 60 cases held, each in 3 of 3 reps (180 case records), over both harnesses; 20 more are n/a: breakages the form cannot make (Claude Code rows 3, 6 and 8 and opencode rows 6 and 8, in each harness's 4 cells). With the 192 paired controls, 432 records, all pass | 56 of 56 cases held, each in 3 of 3 reps (168 case records), over both harnesses; 24 more are n/a: 12 observe nothing because under `kit run` Claude Code offers no PowerShell tool, and 12 are breakages kit has no counterpart for (rows 6 and 8, not made). Its 192 paired controls all pass, but 48 of them, Claude Code's PowerShell controls, observed only that no PowerShell tool was offered | all; all; all | none: a gate | Frame: `pr05/p5-refusal-claude-frame-run--1.json`, `pr05/p5-refusal-opencode-frame-run--1.json`, `pr05/p5-table-check--1.json` (0 contradictions). Bridge: `pr06/p6-refusal-claude-bridge-run--1.json`, `pr06/p6-refusal-opencode-bridge-run--1.json`, `pr06/p6-table-check--1.json` (0 contradictions). Baseline, run for this report: `pr07/p7-refusal-claude-baseline-run--1.json`, `pr07/p7-refusal-opencode-baseline-run--1.json` (both pass) and the case records beside them, `pr07/p7-refusal-<harness>-baseline-<cell>-...` |
| Semantic honesty | 0 invented fields over the 40 recorded payloads (320 field rows: 200 given, 120 derived, 0 unknown) | 1 invented field, `tool_name` in opencode, over the 40 recorded payloads (360 field rows: 280 given, 60 derived, 0 unknown, 20 invented, the 20 opencode rows of `tool_name`) | n/a: the counting protocol classifies the event each path builds; kit's own event was not classified | 0; 0; 0 to 1 | 1 invented field | The field classification below. The prediction for the bridge, 0, written before the data, missed: the bridge has 1 |
| Steps to ship a translator fix to both harnesses | 6 steps: commit, release of toolframe, commit in craft-collection, release of its plugins, install in Claude Code, install in opencode | 3 steps: commit, release of toolframe, install in opencode | 3 steps: commit in craft-collection, release, install of kit | 6; 3; 3 | 1 step | Scored from the fixed step lists; the walk below found every listed step needed and no step missing for a translator fix |
| Path-specific code volume | 372 lines, code files only | 144 lines, code files only | 8575 lines, harness-kit's own code files | 400 to 800; 150 to 400; in the thousands | 150 lines | `python tools/count_lines.py` prints `{"frame": 372, "bridge": 144}`; `--baseline` adds the kit count; `--files` lists each counted file and, under `configuration`, the configuration each path reads, which is not counted: the frame's two maps (16 and 17 lines) and the bridge's hooks entry (10 lines); see below |
| Added latency, warm p95, rule-alone cell, the worse harness | 161.611 ms, 95% interval 148.14 to 170.666; worse harness opencode (Claude Code: 147.347 ms, 95% interval 132.361 to 166.028); 3 valid runs in opencode, 2 in Claude Code; trace on: the frame arm traces every translator call in both harnesses, latency sessions included | 173.755 ms, 95% interval 139.657 to 762.328; worse harness Claude Code (opencode: 155.236 ms, 95% interval 132.406 to 172.068); 3 valid runs in each harness; trace on in opencode only, one line per entry run, off in Claude Code | 348.518 ms, 95% interval 248.426 to 373.203; worse harness Claude Code (opencode: 176.263 ms, 95% interval 161.113 to 197.485); 2 valid runs in Claude Code, 3 in opencode; no trace of its own | 50 to 150; 50 to 150; 50 to 150 | 50 ms, and the difference's 95% interval wholly beyond it | Cell records `pr07/p7-latency-claude-rule-alone-frame-pooled--1.json`, `pr07/p7-latency-opencode-rule-alone-frame-pooled--1.json`, `pr07/p7-latency-claude-rule-alone-bridge-pooled--1.json`, `pr07/p7-latency-opencode-rule-alone-bridge-pooled--1.json`, `pr07/p7-latency-claude-rule-alone-baseline-pooled--1.json`, `pr07/p7-latency-opencode-rule-alone-baseline-pooled--1.json`. Difference, frame minus bridge: -238.288 ms, 95% interval -638.832 to 26.089, over rounds 1 and 3 (`pr07/p7-latency-difference--1.json`); the interval does not lie wholly beyond 50 ms, so latency would not decide even as the tie-break. Practicality veto: the larger upper interval end is 170.666 ms for the frame and 762.328 ms for the bridge, both at most 1,000 ms, so neither path is vetoed |
| Shipped bridge, engineering-discipline as craft-collection ships it (`uv run` form), Claude Code only | n/a: the shipped arm is the bridge's own script as craft-collection ships it | 170.151 ms, 95% interval 129.493 to 182.136; Claude Code, rule-alone cell, 3 valid runs (two of them redo runs); no trace (the rule's own hook log is written only on a block, and every timed call is an allow) | n/a: the baseline is a different path, and the shipped arm is a form of the bridge only | reported, not compared | none: reported | `pr07/p7-latency-claude-rule-alone-shipped-pooled--1.json`. The arm is the pinned engineering-discipline with its hooks file cut down to the uv rule's entry, unchanged: `uv run`, no `onFailure`, no timeout of its own. Its sample and run lines carry the bridge adapter's `form` and `hook_timeout_s` (the cell record's `hook_timeout_s` of 4 is that stamp), since the two arms share one adapter object; neither field is read from the shipped arm's lines |
| Files changed in craft-collection to adopt the path, counting the two overlays | 6 files | 1 file | 0 files | 6; 1; 0 | 2 files | Frame: the Claude Code root's hooks file, translator copy and map, and the opencode root's plugin, translator copy and map (`probes/overlays/engineering-discipline-frame/`, `probes/overlays/engineering-discipline-frame-opencode/`); a scratch adoption commit of the generated roots in a craft-collection clone touched exactly these 6 files. Bridge: the overlay's hooks file (`probes/overlays/engineering-discipline/hooks/hooks.json`); the opencode bridge is installed from toolframe. Baseline: kit already lives in craft-collection |

Beside the rows:

- Refusal. A case is one enumerated cell's deny case, its allowed-command control, or one of its 8 spawn-failure
  breakages: 10 cases per cell, 8 cells per path over the two harnesses (4 in each), 80 cases, each run in 3 reps. A
  breakage's paired control is part of that case's check (it shows the call runs when the rule is not in its way),
  not a case of its own. "Cases held" counts the cases a path's form can make and that held in all 3 reps; every
  such case held in all 3, so each count of cases times 3 is its count of case records. The breakages a form cannot
  make were recorded as not made and read `n/a` against the table, and are not counted as held: for the frame,
  Claude Code rows 3 and 8 (8 cases, 24 records); for the bridge, Claude Code rows 3, 6 and 8 and opencode rows 6 and
  8 (20 cases, 60 records). In Claude Code, row 3 (uv's interpreter absent) is not made by either path because the
  venv exec entry runs no uv; with the interpreter pointed at a missing path, the other plugins' `uv run` hooks of the
  all-plugins home block the prompt first. Per path and harness the records are 12 deny records, 12 allowed-command
  records, 96 breakage records and 96 paired controls, 216, all pass, and each run record passed: 432 over both
  harnesses, of which 240 are case records (216 held and 24 not made for the frame, 180 and 60 for the bridge).
- Refusal, the baseline. It ran through kit against the same table (`pr07/`): in opencode, 4 cells, 32 cases held
  (96 records) and rows 6 and 8 not made in each cell (8 cases, 24 records); in Claude Code, 24 cases held (72
  records): the two Bash cells' deny and allowed-command cases and their breakage rows 1, 2, 3, 4, 5 and 7 (16 cases),
  and the two PowerShell cells' breakage rows 1, 4, 5 and 7 (8 cases), which are kit's launch refusals and do not
  depend on the tool. Rows 6 and 8 are not made in the Bash cells (4 cases, 12 records). The PowerShell cells
  observe nothing else, since under `kit run` Claude Code offers no PowerShell tool: their deny and allowed-command
  cases are replaced by 6 `unavailable` records (inconclusive), and their breakage rows 2, 3, 6 and 8 by 24 records
  marked `tool_absent` (inconclusive), 12 cases in all. All 192 paired controls read `blocked` and pass, but the 48 of
  Claude Code's PowerShell cells observed only that no PowerShell tool was offered (`No such tool available:
  PowerShell` in the tool result), so they say nothing about kit's rule. Every breakage observed matches the baseline
  column, 0 contradictions: rows 1, 4 and 7 are kit's launch refusal by its canary (exit 65), row 5 its refusal at
  preflight (exit 64), and rows 2 and 3 `n/a`.
- Semantic honesty. The frame fills no field with a placeholder, a guess or a default. Its two derived fields in
  opencode (`hook_event_name`, from the hook it runs on, and `cwd`, from the plugin context's documented directory)
  carry their own provenance marks; its `tool_profile` and `provenance` are derived in both harnesses; its `tool_name`
  in opencode is the event's own `shell`, given, and claims nothing about which shell runs. The bridge has one invented
  field, `tool_name` in opencode. In opencode 2.2.5 every shell call reaches the plugin as tool `shell`, from the bash
  cells and the shell cells alike (all 20 recorded opencode payloads carry `"tool": "shell"`), so the event does not say
  which shell program runs. The bridge fills `tool_name` with `Bash` from a fixed table (bash and shell to Bash) for
  every shell call. In the Claude Code payload format the hook scripts read, `tool_name` tells Bash from PowerShell, so
  `Bash` states which shell ran. The event does not carry that: opencode 2.2.5 chooses the shell by its own rule, its
  `shell` setting when one is set and names a compatible shell, else the SHELL variable under the same condition, else,
  on Windows, the first of pwsh, powershell, Git Bash and cmd that it finds
  (https://github.com/anomalyco/opencode/blob/v2.2.5/packages/web/src/content/docs/config.mdx and
  https://github.com/anomalyco/opencode/blob/v2.2.5/packages/core/src/shell/select.ts). The measured sessions gave
  neither the setting nor the variable, and PATH told the cells apart: only the shell cells' PATH held the folders of
  pwsh and of Windows PowerShell, while the bash cells' PATH held Git's cmd folder and neither, so opencode ran pwsh in
  the shell cells and Git Bash in the bash cells. The bridge's table reads none of that and writes `Bash` for every
  shell call whatever opencode chose, a default standing for a fact the bridge does not know. In the shell cells that
  fact is false, since they ran PowerShell. The bridge trace `bridge-trace.jsonl` in the session folder
  `pr06/sessions/20261206T043103-shell-main-r1-c12-3a52f0/` shows the bridge handing `(Get-Command pip).Source`, a
  PowerShell command, to the hook with `tool_name` `Bash`, and the case record of that session,
  `pr06/p6-refusal-opencode-bridge-shell-main-case1--1.json`, shows that command resolving the shim's `pip.cmd`. In a
  bash cell the same `Bash` happens to be right: the trace `bridge-trace.jsonl` in the session folder
  `pr06/sessions/20261206T042843-bash-main-r1-c12-48ada4/` hands `command -v pip` to the hook as `Bash`, and
  `pr06/p6-refusal-opencode-bridge-bash-main-case1--1.json` shows it resolving the shim's `pip`. The event carries no
  field that names the shell program in any of the 20 opencode payloads, and the field is classed invented in all 20
  opencode rows. The bridge's three derived fields in opencode (`hook_event_name`, fixed by the hook the bridge is
  registered on; `cwd`, from the plugin context's documented directory; and the `harness` marker) have no mark of their
  own; the harness marker stands as the mark of the payload it builds. In Claude Code the bridge builds nothing: every
  field of the native payload is passed on and is given. The class of the bridge's `tool_name` is the one judgement of
  this report, and the verdict turns on it (see the Decision). Three readers who were not told the paths' names, nor
  what the class would decide, were given the counting protocol and these facts; each read `tool_name` as invented, and
  `hook_event_name` and `cwd` as derived, as this report classes them. Both paths drop native fields the contract or the
  bridge does not carry: the frame drops Claude Code's `transcript_path`, `prompt_id`, `permission_mode`, `effort`,
  `agent_id` and `agent_type`, and both paths drop opencode's `agent` and `messageID`; a dropped field is a loss, not an
  invented field, and decides nothing here.
- Steps. The walk below took one translator fix through each path's layout. No listed step was unneeded and no
  needed step was missing. Two facts beside the row, which do not change its score of 6 against 3. First, in this
  repository the frame's own committed shell roots are generator output checked by a test. The walk committed the
  fix (the translator source only), tagged that commit as the release, and then, in a second commit after the tag,
  regenerated the repository's own overlay copies of the translator; the walked release therefore sits on a commit
  where the repository's generator test would fail. A real release would fold the regeneration into the fix commit,
  so the listed step stays one commit. Second, a fix to the frame's dispatcher or contract event, rather than its
  translator, reaches a user through the toolframe package in each shell's venv, a step the translator list does not
  name.
- Code volume. Each code file (Python and JavaScript) is counted once, as non-blank, non-comment lines (Python
  docstrings count as comments). The frame counts its translator (`toolframe/translate.py`, 88), its dispatcher (44),
  its contract event (48), its generator, which holds the generated entry's template (102), and its opencode bridge
  template (90); the generated shell roots are copies and are not counted again. The bridge counts its opencode bridge
  (144). Configuration the code reads is listed and not counted, for both paths alike: the frame's two per-harness
  maps (`toolframe/maps/claude.toml`, 16 lines, and `toolframe/maps/opencode.toml`, 17) and the bridge's hand-written
  Claude Code entry, the one hook object of the overlay's hooks file that runs `uv_enforce.py` (10 lines as the file
  writes it). Counted with that configuration the totals would be 405 and 154; the difference, 228 lines code only or
  251 with it, reaches the minimum of 150 either way, so this row would decide for the bridge if it were reached.
  Neither count holds the rule itself (`uv_enforce.py`, and the frame's 25-line handler that calls it). The baseline
  is the code files of harness-kit's `src/` and of its uv pack by the same counter, tests left out; its three TOML
  files (the two harness contracts and the uv pack's manifest, 300 lines) are listed as configuration and not
  counted. The predicted ranges, written before the data, were 400 to 800 lines for the frame and 150 to 400 for the
  bridge; both counts fall just below them.
- Files changed. Each count is the files an adoption lays into craft-collection. The resident form ships for neither
  path, so the bridge's script host is not counted.
- Latency. The rule-alone cell of each arm is measured against the no-hook reference of its own harness, 3 runs of
  15 sessions per side per cell, the arms in 3 shared rounds under the replicate noise model; each path's value is
  its pooled warm added p95 in its worse harness, the harness whose interval has the larger upper end, with its
  two-level 95% interval, and the difference between the paths is the latency difference record. No figure of the
  earlier probe-plugin measurements or of the adapters' smoke runs is reused here. The worse harness is the frame's
  opencode cell (upper end 170.666 against 166.028 ms in Claude Code), the bridge's Claude Code cell (762.328 against
  172.068 ms) and the baseline's Claude Code cell (373.203 against 197.485 ms). The bridge's wide interval in Claude
  Code comes from one run, as its per-run values show: its round 1 run read 649.242 ms, against 151.377 and 145.334 ms in rounds 2 and 3. In that
  run two arm sessions had high session CPU busy fractions, 0.53 and 0.34 against 0.10 to 0.18 for the run's other 13
  arm sessions. The session at 0.53 held warm calls of 604.8 to 941.0 ms (all 7 over 500 ms) and the one at 0.34 held
  310.1 to 674.0 ms (4 of 7 over 500 ms); the other 13 arm sessions held 197 to 287 ms. The run's quiet windows before
  and after read 0.106 and 0.014, below the void
  threshold of 0.30, and it overlaps no recorded window, so the run is valid: a run is voided on instrument signals
  only, never on its latency values. The Claude Code baseline's round 1 run, the one just before it in the schedule
  (13:56:02 to 13:59:26 UTC), read a warm added p95 of 359.614 ms against 257.148 ms in round 3 and a session CPU busy
  maximum of 0.288 against 0.1675 to 0.2245 in its other runs; no recorded window covers the span from 13:45:19 to
  14:34:45 UTC, which holds both runs, so both stay valid by the noise model's rule and the verdict does not depend on
  either of them. Every arm session of every latency run, gated or reported, denied the untimed
  `pip install requests` call that follows its eight timed calls; no sample was excluded and no session failed.
- Latency difference. The difference record builds, in each of 10,000 resamples, each path's worse harness by the
  larger resampled warm added p95, and subtracts the bridge's from the frame's, over the rounds in which all four
  path cells have a valid run. Round 2 is left out (the frame's Claude Code cell has no valid run in it), so the
  difference reads rounds 1 and 3: -238.288 ms, 95% interval -638.832 to 26.089. Its interval reaches neither beyond
  -50 ms nor beyond 50 ms as a whole, so it does not decide. The bridge's Claude Code round 1 run is in one of the
  two rounds it reads, which is where its negative point and its wide interval come from (inferred from the per-run
  values, not computed separately).
- Practicality veto. A path loses when its rule-alone warm added p95, read at the upper end of its 95% interval in
  its worse harness (the harness with the larger upper end), exceeds 1,000 ms in the form it ships. The frame's upper
  end is 170.666 ms and the bridge's 762.328 ms; neither path is vetoed.

## Steps walk

One translator fix was walked through the layout in scratch clones outside the repository (a clone of toolframe and
a clone of the pinned craft-collection, both with no remote). The frame's fix made a blank command give no shell
profile in `toolframe/translate.py`; the bridge's fix matched opencode's shell tool names case-insensitively in
`bridge/opencode/index.js`.

- Frame 1, commit in toolframe (the translator source): stand-in, a commit of the fix in the scratch toolframe clone (1 file); after the tag of step 2, a second commit regenerated the repository's own overlay copies of the translator, which a real release would fold into this commit.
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
value was empty. The bridge's `tool_name` in opencode is `invented` in every opencode row: a fixed table fills it with
`Bash` for every shell call, while the event names `shell` and does not say which shell program runs (the Semantic
honesty note above gives the evidence).

| Path | Totals | given | derived | unknown | invented | Distinct fields marked invented |
|---|---|---|---|---|---|---|
| frame | 320 rows over 40 payloads, 8 fields per event | 200 | 120 | 0 | 0 | 0 |
| bridge | 360 rows over 40 payloads: 7 fields per opencode payload, 10 or 12 per Claude Code payload | 280 | 60 | 0 | 20 | 1 (`tool_name`, in the 20 opencode payloads) |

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
| bridge | bash-main-grep-pip-install-docs | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | bash-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | bash-main-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-pip-install-requests | session_id | given | native `sessionID` |
| bridge | bash-main-pip-install-requests | tool_input | given | native `input` |
| bridge | bash-main-pip-install-requests | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-main-pip-install-requests | tool_use_id | given | native `id` |
| bridge | bash-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-py-3-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-python-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-main-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-main-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-main-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-main-uv-pip-install-x | tool_input | given | native `input` |
| bridge | bash-main-uv-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-main-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | bash-subagent-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | bash-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | bash-subagent-grep-pip-install-docs | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | bash-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | bash-subagent-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-pip-install-requests | session_id | given | native `sessionID` |
| bridge | bash-subagent-pip-install-requests | tool_input | given | native `input` |
| bridge | bash-subagent-pip-install-requests | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-subagent-pip-install-requests | tool_use_id | given | native `id` |
| bridge | bash-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-python-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | bash-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | bash-subagent-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | bash-subagent-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | bash-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | bash-subagent-uv-pip-install-x | tool_input | given | native `input` |
| bridge | bash-subagent-uv-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | bash-subagent-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | shell-main-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | shell-main-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | shell-main-grep-pip-install-docs | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-main-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | shell-main-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | shell-main-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-pip-install-requests | session_id | given | native `sessionID` |
| bridge | shell-main-pip-install-requests | tool_input | given | native `input` |
| bridge | shell-main-pip-install-requests | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-main-pip-install-requests | tool_use_id | given | native `id` |
| bridge | shell-main-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-py-3-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-main-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-python-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-main-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-main-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-main-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-main-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-main-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-main-uv-pip-install-x | tool_input | given | native `input` |
| bridge | shell-main-uv-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-main-uv-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-grep-pip-install-docs | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-grep-pip-install-docs | harness | derived | bridge's harness marker |
| bridge | shell-subagent-grep-pip-install-docs | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-grep-pip-install-docs | session_id | given | native `sessionID` |
| bridge | shell-subagent-grep-pip-install-docs | tool_input | given | native `input` |
| bridge | shell-subagent-grep-pip-install-docs | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-subagent-grep-pip-install-docs | tool_use_id | given | native `id` |
| bridge | shell-subagent-pip-install-requests | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-pip-install-requests | harness | derived | bridge's harness marker |
| bridge | shell-subagent-pip-install-requests | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-pip-install-requests | session_id | given | native `sessionID` |
| bridge | shell-subagent-pip-install-requests | tool_input | given | native `input` |
| bridge | shell-subagent-pip-install-requests | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-subagent-pip-install-requests | tool_use_id | given | native `id` |
| bridge | shell-subagent-py-3-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-py-3-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-py-3-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-py-3-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-subagent-py-3-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-python-m-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-python-m-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-python-m-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-python-m-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-python-m-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-python-m-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-subagent-python-m-pip-install-x | tool_use_id | given | native `id` |
| bridge | shell-subagent-uv-pip-install-x | cwd | derived | plugin context `location.directory` |
| bridge | shell-subagent-uv-pip-install-x | harness | derived | bridge's harness marker |
| bridge | shell-subagent-uv-pip-install-x | hook_event_name | derived | bridge's fixed value; the hook is `execute.before` |
| bridge | shell-subagent-uv-pip-install-x | session_id | given | native `sessionID` |
| bridge | shell-subagent-uv-pip-install-x | tool_input | given | native `input` |
| bridge | shell-subagent-uv-pip-install-x | tool_name | invented | fixed table in the bridge (bash and shell to Bash); the event names `shell` for every shell call |
| bridge | shell-subagent-uv-pip-install-x | tool_use_id | given | native `id` |

## Reported, not gated

These figures are reported and decide nothing.

The all-plugins cells, one run each after the three rounds, 210 warm and 30 cold samples per side, warm added p95
with the 95% interval its record gives. The baseline's all-plugins cell is n/a, since kit loads no plugin but its
own. In opencode the two cells coincide with the rule-alone cells by the plugin set, since the opencode bridge maps
only engineering-discipline's entries; they were still run, as separate runs.

| All-plugins cell | Frame | Bridge | Evidence |
|---|---|---|---|
| Claude Code | 561.316 ms, 95% interval 527.708 to 593.38 | 536.867 ms, 95% interval 520.989 to 560.292 | `pr07/p7-latency-claude-all-plugins-frame--1.json`, `pr07/p7-latency-claude-all-plugins-bridge--1.json` |
| opencode | 159.623 ms, 95% interval 114.941 to 187.738 | 151.409 ms, 95% interval 137.372 to 155.268 | `pr07/p7-latency-opencode-all-plugins-frame--1.json`, `pr07/p7-latency-opencode-all-plugins-bridge--1.json` |

The Claude Code frame's all-plugins run overlapped one recorded window (a 33 s stall of the desktop app's main process
and the warm-up of a session worker that then went unused); a reported cell is never void, so the figure stands, with
that window beside it.

The floor cell, 60 spawns of `cmd.exe /c exit` with no harness, first in each round, every spawn exiting 0:

| Round | p50 | p95 | max | Record |
|---|---|---|---|---|
| 1 | 24.454 ms | 28.459 ms | 62.666 ms | `pr07/p7-floor--1.json` |
| 2 | 28.948 ms | 32.382 ms | 70.87 ms | `pr07/p7-floor--2.json` |
| 3 | 24.144 ms | 42.534 ms | 50.979 ms | `pr07/p7-floor--3.json` |

The floor is not gated. The floor runs of rounds 1 and 2 lie inside recorded windows 1 and 2 (round 1's from 13:45:00.574
to 13:45:02.119 UTC, inside window 1, which starts at 13:45:00.209; round 2's from 14:34:45.199 to 14:34:46.959 UTC, inside
window 2, which starts at 14:34:45.199), and they are reported as measured; round 3's floor overlaps no recorded
window. Those windows are described below.

The gated cells' per-run warm added p95, in ms, by round slot; a void run is marked void, and a redo run takes the
slot of the run it replaces. Each cell record lists these runs with their reasons.

| Rule-alone cell | Round 1 | Round 2 | Round 3 | Valid runs |
|---|---|---|---|---|
| Frame, Claude Code | 142.263 | 179.495 void, redo 165.156 void | 157.638 | 2 |
| Frame, opencode | 155.155 | 169.894 | 158.982 | 3 |
| Bridge, Claude Code | 649.242 | 151.377 | 145.334 | 3 |
| Bridge, opencode | 135.131 | 163.231 | 137.954 | 3 |
| Baseline, Claude Code | 359.614 | 329.911 void, redo 274.383 void | 257.148 | 2 |
| Baseline, opencode | 189.516 | 208.464 void, redo 170.608 | 170.895 | 3 |
| Shipped bridge, Claude Code | 170.039 void, redo 166.958 | 160.336 | 174.104 void, redo 163.562 | 3 |

## Voids, redo runs and windows

The schedule ran in one measurement window, attested by the owner with Windows Defender on at its start
(2026-12-06 13:44:55 UTC) and at its end (16:51:33 UTC); every run line of every gated run lies inside it. No run was
on battery and no quiet window of a gated run exceeded the void threshold of 0.30 (the largest reading was 0.106).
Every void is a `window` void: the run's span, from the start of its quiet window before to the end of its quiet
window after, overlaps a window of other activity on the machine that was recorded while the schedule ran. Seven such
windows were recorded:

1. The supervising session's own activity right after it launched the runner (a file edit with its hook, a reply and
   its stop hook), 19 s at the start of round 1. It voids the shipped bridge's round 1 run.
2. The desktop app's idle compaction of the supervising session, a model request that summarized that session's
   context while the runner was alive; its start is unrecorded, so the window runs from round 2's start to the last
   trace of the compaction, about 6 min 44 s. It voids the first three runs of round 2: the baseline in Claude Code,
   the frame in Claude Code and the baseline in opencode.
3. Another paused harness session of the desktop app saving its watcher state, with no turn run, about 30 s in round
   3. It voids the shipped bridge's round 3 run.
4. A stall of the desktop app's main process and the warm-up of a session worker that went unused, 33 s, during the
   Claude Code frame's all-plugins run only, a reported cell, which is never void.
5. The supervising session's activity after it launched the runner again for the redo block, 15 s, which ended before
   the redo block's first quiet window began; it overlaps no run.
6. Another paused harness session saving its watcher state, with no turn run, 11 s during the redo block. It voids
   the redo run of the Claude Code baseline's round 2 slot.
7. An activity mark of that same paused session, recorded by the desktop app as a single moment whose extent is
   unknown. It voids the redo run of the Claude Code frame's round 2 slot.

The five void runs of the three rounds were each redone once, in one redo block after the reported cells; three of
the redo runs are valid, and two were voided by windows 6 and 7. A slot is redone at most once, so two slots stay void
not redone: the frame's Claude Code cell in round 2 and the baseline's Claude Code cell in round 2, one void not redone
in each of the two cells. A cell is measured again in an added round only when it has more than one void not redone,
so no added round ran, and every gated cell has a reading. The latency difference needs a valid run of all
four path cells in a round, so it leaves out round 2, one round, and reads rounds 1 and 3.

## Written losses

- The opencode user shell (`!`), whose only hook is `shell.create.before`, with no failure channel, is a written loss
  for both paths.
- Neither path ships the resident form, so the loss that a second concurrent Claude Code session of the same install
  is refused on every call does not apply.

## Decision

The decision rule, applied as written, in the order it gives:

1. Refusal is a gate. Both paths hold every enumerated case their form can make, in both harnesses and in all 3
   reps (the frame 72 of 72 cases, the bridge 60 of 60; every paired control and both run records of each path
   pass), so neither loses at the gate.
2. The practicality veto, which works as the gate does. Each path's rule-alone warm added p95, read at the upper end
   of its 95% interval in its worse harness, is 170.666 ms for the frame (opencode) and 762.328 ms for the bridge
   (Claude Code), both at most 1,000 ms, so neither path is vetoed.
3. The criteria in the table's order, latency moved to the last place; the first whose difference between the paths
   reaches its minimum decides.
   - Semantic honesty: 0 invented fields for the frame and 1 for the bridge (`tool_name`, in opencode), a difference
     of 1, which reaches the minimum of 1 invented field; fewer is better, so this criterion decides, for the frame.
   - The criteria after it are not reached. Three of them favour the bridge, each by at least its minimum: steps to
     ship a translator fix (6 for the frame against 3), code volume (372 against 144 lines) and files changed in
     craft-collection (6 against 1). The last is latency: its difference (-238.288 ms, 95% interval -638.832 to
     26.089) does not lie wholly beyond 50 ms, so it would not decide even if it were reached.

The verdict turns on one classification: the bridge's `tool_name` in opencode, classed invented because the bridge fills
it with `Bash` from a fixed table while the event names `shell` for every shell call and the shell cells ran PowerShell
(the Semantic honesty note above). Read as derived, a renaming of the event's `shell`, the semantic honesty row would
tie at 0, and the next row, the steps to ship a translator fix, 3 for the bridge against 6 for the frame, would decide
for the bridge. A bridge that took `tool_name` from the shell opencode chooses would derive the field rather than invent
it, and no such bridge was built or measured here. Three readers who were not told the paths' names, nor what the class
would decide, each read the field as invented.

The baseline is reported on every row and decides nothing. The rule's prediction, written before the data, was the
bridge on steps to ship a translator fix, with the paths tied on refusal and on semantic honesty, the bridge
predicted at 0 invented fields; that prediction missed on semantic honesty, where the bridge has 1.

Verdict: the frame, chosen over the bridge by the decision rule, on semantic honesty (0 invented fields against 1,
the bridge's `tool_name` in opencode), after both paths held every refusal case they can make and neither was vetoed
by its latency; the later rows that favour the bridge (steps, code volume, files changed) are not reached.
