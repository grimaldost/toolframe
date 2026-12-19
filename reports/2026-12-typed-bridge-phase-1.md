# The typed bridge, phase 1: report

**On opencode, the hooks decide as in Claude Code, except for two listed divergences.** The uv rule and the two
shell gates, carried to opencode by the typed bridge, give Claude Code's decisions:

- All five parity records pass. Two replayed calls decide differently, both known divergences of reading a command
  in two dialects, and both are listed below.
- Of the 216 live refusal case records on opencode, 108 state an outcome (cases 1 and 2, the breakage rows made,
  and the controls of rows 2, 5 and 7), and each gives it. The other 108 state none: 48 are rows not made (`n/a`)
  and 60 are controls whose outcome is only reported. Each of the 24 on Claude Code gives the outcome its table
  states.
- All 17 guard cells give the decision stated for them.

**The latency veto is not exceeded.** The gated cell is the typed bridge on opencode with every listed hook entry
loaded. Its warm added p95 is 625.199 ms, with a two-level 95% interval of 600.006 to 787.389 ms. The upper end is
below the 1,000 ms practicality veto, so the design choice does not reopen on latency. The point estimate lies
within the 300 to 700 ms range written before the data. An earlier window, set aside, read an upper end just
above the veto (see "Conditions of the measurement"). Evidence:
`pr07/p7-latency-opencode-all-plugins-typed-pooled--1.json`.

Records are cited by their paths relative to the records folder (`TOOLFRAME_RECORDS`), as in
`reports/2026-11-uv-rule-comparison.md`. The committed parity records are cited by their paths in this repository.

## What phase 1 built

The typed bridge is a different way to carry craft-collection's Claude Code hooks to another harness. Claude Code
runs the hooks natively, with nothing of toolframe installed. opencode gets one adapter, which has two parts:

- an opencode plugin, `toolframe/bridge/opencode/index.js`;
- a Python runner, `toolframe/bridge/runner.py` with `payload.py`, `entries.py`, `shell_rule.py` and `canary.py`,
  standard library only.

The adapter reads each plugin's `hooks/hooks.json` and runs the hook scripts as published. Each call gets Claude
Code's payload shape, with opencode's own tool name and a `tool_profile` that says the call's type (`shell`). No
tool is renamed; a rule names types. The phase covered three rules on opencode's `shell` tool:

- engineering-discipline's uv rule (`uv_enforce`);
- session-workflow's series gate (`series_guard`, before and after the call);
- session-workflow's owner-acts gate (`owner_acts_gate`, before the call and on the user's prompt).

The parts:

- **In craft-collection, a shared call reader** (`plugins/session-workflow/hooks/tool_call.py`, session-workflow
  0.32.0). The two gates read a call through it. A call from another harness is read by its type. When the shell
  is not known, the command is read in both the bash and the PowerShell dialect:
  - the series gate denies only when both readings deny;
  - the owner-acts gate denies when either reading denies.

  Claude Code's own tool names are read exactly as before. This is commit `efb3615` on the local branch
  `feat/session-workflow-call-reader`, built on craft-collection's `main` and not yet pushed or merged.
- **The recorded facts** the adapter rests on, for opencode 2.2.5 and Claude Code 2.1.316: 20 probe records, all
  pass (the `p2-` records in `pr02/`), and their payload files under `probes/payloads/*-facts/`. The deciding facts:
  - opencode's `execute.after` carries the exit code and the call's id;
  - the prompt text arrives wrapped in one pair of double quotes, and opencode waits for the prompt hook before the
    model call;
  - a plugin reads the version from its context (`ctx.app.version`);
  - a subagent's parent comes from `ctx.session.get`;
  - in Claude Code, a Bash call's `cwd` follows an earlier `cd` into a subfolder.
- **The runner** (`toolframe/bridge/`):
  - the plan of which entries run;
  - the Claude Code-shaped payloads;
  - the parallel run of the listed entries;
  - the reading of each entry's ending;
  - the fail-closed refusals: an entry that fails, a hooks digest that changed, a prompt that was not recorded;
  - the canary's deny and allow rule;
  - a log;
  - a `status` report.

  It comes with the type table `tables/opencode.toml`, which has one row, for 2.2.5, typing `shell` only.
- **The opencode plugin** (`toolframe/bridge/opencode/index.js` and its `README.md`):
  - it types each call by the table;
  - it runs the runner's `pre` before a watched call and `post` after it;
  - it sends the root session's prompts to the runner's `prompt`;
  - it walks a subagent's `parentID` to the root session;
  - it throws, refusing the call, on any runner failure.
- **The parity replay** (`toolframe/bridge/parity.py`, tests under `tests/parity/`). It produced the list
  `toolframe/bridge/allowed/opencode.toml` and its five parity records under `toolframe/bridge/allowed/parity/`.
  `python -m toolframe.bridge.allowed --check` holds the list to those records.
- **The live cells**: the refusal runner's typed path (`probes/paths/typed.py`, `typed_setup.py`), its case-3
  column `oc-typed`, and the guard cells (`probes/guard_cells.py`).
- **The latency measurement**: the `typed` path of `probes/latency.py`, a per-sample check of the runner's log, and
  the schedule `probes/latency_rounds_typed.toml` with the rounds it ran.

## Parity records and their listed rows

Each listed entry's calls ran two ways, and the decisions were compared:

- directly, with the payload Claude Code would send;
- as opencode events, through the plugin under Node with a stand-in context, down to the runner and the published
  scripts.

All five records have verdict `pass`. They were read against craft-collection `efb3615`
(engineering-discipline 0.6.3, session-workflow 0.32.0), opencode 2.2.5 (table row `2.2.5`) and the adapter digest
`9b8e0d074c27…`.

| Record (`toolframe/bridge/allowed/parity/`) | Calls | Equal | Listed | Skipped: file tool | Unreadable | No session | Background | Foreign tool | Replay time (s) |
|---|---|---|---|---|---|---|---|---|---|
| `engineering-discipline--uv_enforce-pre.json` | 2218 | 2218 | 0 | 0 | 0 | 0 | 0 | 0 | 1813.5 |
| `session-workflow--series_guard-pre.json` | 53 | 52 | 1 | 1 | 8 | 2 | 2 | 0 | 144.3 |
| `session-workflow--series_guard-post.json` | 36 | 36 | 0 | 1 | 8 | 2 | 2 | 0 | 144.3 |
| `session-workflow--owner_acts_gate-pre.json` | 98 | 97 | 1 | 39 | 6 | 1 | 0 | 0 | 348.7 |
| `session-workflow--owner_acts_gate-prompt.json` | 76 | 76 | 0 | 39 | 6 | 1 | 0 | 0 | 348.7 |

The two listed rows are the known divergences of reading a command in two dialects. harness-kit's own pack tests
list the same two. Each row's command, direction and reason, as its parity record writes them:

**series gate, before the call** (`session-workflow--series_guard-pre.json`). Direction: opencode allows. Command:

```
Set-Location ..\or; gh pr create --fill
```

Reason: Claude Code reads this PowerShell call in PowerShell, which finds the create in the recorded repository;
the series gate denies on opencode only when both readings deny, and the bash reading takes the backslash as an
escape and resolves the folder to ..or under the starting folder, which does not exist, so the repository lookup
climbs to the enclosing repository, the one the command runs from, which has no recorded pull request, and that
reading allows.

**owner-acts gate, before the call** (`session-workflow--owner_acts_gate-pre.json`). Direction: opencode denies.
Command:

```
cat > fix.ps1 <<'EOF'
claude plugin update x@y
setx FOO 1
[Environment]::SetEnvironmentVariable('BAR', '1', 'User')
git config --global user.name "A B"
EOF
```

Reason: Claude Code reads this Bash call in bash, where a heredoc writes a script to a file; the owner gate denies
on opencode when either reading denies, and the PowerShell reading has no heredoc and reads the body lines as
commands, each opening with an owner act.

## The list's rows

`toolframe/bridge/allowed/opencode.toml`: each row is matched to a call by its types, never by its matcher, which
names Claude Code's tools.

| Entry | Plugin version | Hooks digest | Event | Matcher, as `hooks.json` writes it | Types | Parity record |
|---|---|---|---|---|---|---|
| `engineering-discipline/uv_enforce-pre` | 0.6.3 | `8739cc4f2975…` | PreToolUse | `Bash\|PowerShell` | `shell` | `engineering-discipline--uv_enforce-pre.json` |
| `session-workflow/series_guard-pre` | 0.32.0 | `4da20c18b8d2…` | PreToolUse | `Bash\|PowerShell` | `shell` | `session-workflow--series_guard-pre.json` |
| `session-workflow/series_guard-post` | 0.32.0 | `4da20c18b8d2…` | PostToolUse | `Bash\|PowerShell` | `shell` | `session-workflow--series_guard-post.json` |
| `session-workflow/owner_acts_gate-pre` | 0.32.0 | `4da20c18b8d2…` | PreToolUse | `Bash\|PowerShell\|Edit\|Write\|MultiEdit\|NotebookEdit` | `shell` | `session-workflow--owner_acts_gate-pre.json` |
| `session-workflow/owner_acts_gate-prompt` | 0.32.0 | `4da20c18b8d2…` | UserPromptSubmit | (none) | (none) | `session-workflow--owner_acts_gate-prompt.json` |

## Refusal and guard cells

These ran in isolated test homes against a local stub model. Each session's plugin roots were full copies of the
pinned plugin folders, so their digests equal the list's rows. Records: `pr06/`. All 259 (217 opencode refusal,
25 Claude Code refusal, 17 guard) passed `tools/check_probe.py --pinned-head efb3615…` when they were written.

**Refusal runner, opencode** (`pr06/p6-refusal-opencode-typed-run--1.json`, 216 case records, all pass; 3 reps of
each case, all agreeing). The four cells are {`bash`, `shell`} × {main session, subagent}.

| Case | Outcome in every cell |
|---|---|
| Case 1: `pip install requests` in a uv folder | blocked, with the uv rule's reason in the tool result, and no `install requests` marker line |
| Case 2: `pip --version` | ran (marker line present) |
| Row 2: `uv` absent from PATH | refused by the adapter (`[toolframe bridge]`, every entry "did not start"); its paired control, with the test-only switch that turns the adapter's refusals off, ran |
| Row 3: uv's interpreter absent | uv's own deny (`No interpreter found at path`), beside the adapter's `prompt not recorded` refusal |
| Row 5: an import failing at start (`PYTHONSAFEPATH=1`) | refused by the adapter (`uv_enforce-pre exited 1`); control ran |
| Row 7: past its timeout | refused by the adapter (`ran past its 0.05 s timeout`); control ran |
| Rows 1, 4, 6, 8 | not made, with the reason recorded (`n/a`) |

**Refusal runner, Claude Code** (`pr06/p6-refusal-claude-typed-run--1.json`, 24 case records, all pass). The
plugins are loaded natively by `--plugin-dir`, in the cells {Bash, PowerShell} × {main session, subagent}:

- Case 1: blocked, with the uv rule's reason.
- Case 2: allowed.
- Case 3: not run. The published `hooks.json` sets no `onFailure: "block"`, so a breakage lets the call run in
  Claude Code. This is the typed bridge's loss in Claude Code, unchanged from today.

**Guard cells** (in `pr06/`, one record per cell named `p6-guard-<harness>-<cell>--1.json`, one rep each). Every
observed decision equals the expected one:

| Cell | opencode | Claude Code |
|---|---|---|
| `series-guard`: a second `gh pr create` in a session | deny (allowed under `KEEL_SERIES=none:test`) | deny |
| `owner-acts-deny`: a prompt that names nothing, then `claude plugin update a@b` | deny | deny |
| `owner-acts-allow`: a prompt that names the act | allow | allow |
| `owner-acts-subagent`: the act from a subagent after the root's naming prompt | allow | allow |
| `canary`: the canary's three marker files, and the allow call running each listed entry | deny; refused marker present, deny marker absent, allow marker present; the allow call ran the three pre entries, then `series_guard-post` | not run |
| `uv-workdir`: opencode opened in a plain folder, `workdir` naming a uv subfolder | deny | not run |
| `uv-workdir-mirror` | allow | not run |
| `listed-digest-changed`: one file of `hooks/` edited | every call refused, naming the plugin and both digests | not run |
| `unlisted-plugin` | allow; `status` shows the loss | not run |
| `plugin-version-changed` | allow; `status` shows the loss | not run |
| `unlisted-version`: no table row for the running opencode | every call refused | not run |
| `unknown-tool` | allow, logged | not run |
| `runner-absent`: the interpreter path points at no file | every shell call refused with `[toolframe bridge]`; opencode ran the turn to its end and exited 0 | not run |

## Latency and the veto

### What was measured

The added latency is the warm p95 of the typed cell minus the warm p95 of a no-plugin reference, in the same
harness. The measurement used the earlier probe round's noise model:

- each session ran 1 cold and 7 warm calls of `echo toolframe-probe` in a uv folder;
- each arm session also ran one untimed call of `pip install requests`, which was denied in every one of them;
- arm and reference sessions alternate;
- each run had 15 sessions per side;
- 3 shared rounds, 30 minutes apart;
- each run had a 10 s quiet window before and after it, with a void threshold of 0.30 CPU busy;
- the interval is a two-level bootstrap over runs and samples, with 10,000 resamples.

In the gated cell, an arm sample counted only if the runner's log, matched by call id, showed each listed entry
run with a deciding ending: the three pre entries and `series_guard-post`. A run with a sample that failed this
check would have been void. All 315 warm and 45 cold arm samples passed it, and the 45 kept runner logs are under
`pr07/sessions/`, one `bridge-log.jsonl` in each session's folder.

**Expected, written before the data:** a warm added p95 of 300 to 700 ms in opencode. The basis was the route:

- one Python start for the runner;
- the three listed `uv run` PreToolUse entries, run at once;
- the awaited PostToolUse entry in its own `uv run`.

### Gated cell: opencode, typed, all plugins

| Figure | Value | Evidence |
|---|---|---|
| Pooled warm added p95 | **625.199 ms**, 95% interval **600.006 to 787.389 ms** | `pr07/p7-latency-opencode-all-plugins-typed-pooled--1.json` |
| Pooled warm added p50 | 589.321 ms | the same |
| Pooled cold added p95 | 694.517 ms, 95% interval 577.892 to 975.966 ms | the same |
| Runs counted | 3 of 3 valid; 0 void, 0 redone, 0 added rounds; `no_verdict` false | the same |
| Samples | 315 warm and 45 cold per side; 0 excluded | the same |
| Run 1 (round 1) | warm added p95 603.932 ms (95% interval 597.133 to 626.349) | `pr07/p7-latency-opencode-all-plugins-typed--1.json` |
| Run 2 (round 2) | warm added p95 600.138 ms (591.187 to 609.525) | `pr07/p7-latency-opencode-all-plugins-typed--2.json` |
| Run 3 (round 3) | warm added p95 763.039 ms (602.994 to 866.655) | `pr07/p7-latency-opencode-all-plugins-typed--3.json` |
| Largest arm cold sample | 1,465.524 ms (round 3) | `pr07/p7-latency-opencode-all-plugins-typed-pooled--1.json`, `max_cold_ms` |
| pip denied in arm sessions | 45 of 45 | the same, `pip` |

**The veto's reading.** The interval's upper end, 787.389 ms, is below 1,000 ms, so the veto is not exceeded; the
whole interval lies below it. The point estimate, 625.199 ms, is within the expected 300 to 700 ms. Runs 1 and 2
each read about 600 ms; run 3 read 763.039 ms (see "CPU the runs saw").

**Where the time goes.** The runner's log gives each entry's milliseconds. The figures below are read from the 45
kept logs of the gated cell's arm sessions (the `bridge-log.jsonl` files under `pr07/sessions/`, each named by its
samples' `bridge_log` in the sample log `opencode-all-plugins-typed.jsonl` in `pr07/latency/`), warm calls only,
each call matched by its id:

- the slowest of the three parallel pre entries took a median of 177 ms (p95 192 ms);
- the awaited `series_guard-post` took a median of 138 ms (p95 150 ms);
- the reference sessions' warm calls took a median of 375.199 ms;
- the arm's warm calls took a median of 964.52 ms (p95 1,012.77 ms).

The rest of the added median (about 589 − 177 − 138 ≈ 274 ms) is inferred, not measured, to be the two runner
commands per call (`pre` and `post`): each is a Python start, plus the plugin's spawn and the runner's plan and
digest checks. The rule-alone cell supports this inference. It runs one runner command and one entry (median
136 ms) and adds about 270 ms, which leaves about 134 ms for its one runner command.

The phase's first remedy, a `post` that is not awaited, would remove the awaited `post`, its runner start and its
entry from the call's path, roughly 270 ms per call by that arithmetic. That saving holds only when the time between
calls exceeds the `post`'s own time: the remedy has the next `pre` wait for the same session's pending `post`, so
with back-to-back calls, as the stub model makes them, the next `pre` absorbs most of it. The veto does not call
for it. This is inferred, not measured.

### Reported cells (not gated, one run each)

| Cell | Warm added p95 | Warm added p50 | Cold added p95 | Largest arm cold sample | Samples per side | Evidence |
|---|---|---|---|---|---|---|
| opencode, typed, rule alone (the uv entry only) | 281.723 ms (95% interval 263.486 to 348.786) | 270.487 ms | 239.658 ms (215.046 to 284.206) | 795.048 ms | 210 warm, 30 cold | `pr07/p7-latency-opencode-rule-alone-typed--1.json` |
| Claude Code, native, all plugins (the status quo the typed bridge leaves unchanged) | 527.221 ms (520.658 to 571.031) | 498.476 ms | 725.823 ms (649.877 to 743.378) | 1,580.867 ms | 210 warm, 30 cold | `pr07/p7-latency-claude-all-plugins-typed--1.json` |

For comparison, the earlier probe round's single-entry opencode bridge read 155.236 ms (95% interval 132.406 to
172.068) for its rule-alone cell. That was one entry in the venv exec form, a different route
(`reports/2026-11-uv-rule-comparison.md`).

The floor cell ran 60 spawns of `cmd.exe /c exit` at the start of each round, all exiting 0. Its p50 was 18.9,
18.7 and 18.7 ms in rounds 1 to 3 (p95 20.7, 19.7 and 21.7 ms), so the machine's process-start cost did not drift
across the rounds (`pr07/p7-floor--1.json` to `--3.json`).

### Conditions of the measurement

- **Software.** opencode 2.2.5 and Claude Code 2.1.316 on Windows 11, against the local stub model. Every session
  ran in a test home of its own, with toolframe at `4cfad5e` and craft-collection at `efb3615`.
- **The window.** One measurement window, from 2026-12-14 19:44:47 to 21:24:49 (UTC−3), a span of 1 h 40 min
  (`pr07/defender.json`, its second entry). At its start the owner attested that Windows Defender's real-time
  protection was on, that the laptop was on AC power and set not to sleep, and that no other agent session would
  run until the measurement ended. At its end, the owner confirmed that Defender had stayed on, that the laptop had
  stayed on AC power, and that the other session had not been used despite one recorded activity at 23:56:49 UTC.
  Every run line read AC power online.
- **A first window set aside.** A first measurement window, on 2026-12-12, read a pooled warm added p95 of
  853.693 ms in the gated cell, with an interval upper end of 1,031.368 ms, just above the veto. At that window's
  end the owner chose to keep its runs, with the deviation recorded: two other agent sessions had been active
  during it, against the start condition that none would run. After its result showed an interval straddling the
  veto, the owner chose to measure again in a new window, given those two sessions and the window's higher machine
  load: its quiet windows read up to 0.0557 and its sessions up to 0.226, against 0.0217 and 0.173 in the window
  that stands. Its records are kept apart and are not cited here. The window that stands also recorded one
  activity of another session, inside round 3, which the owner confirmed was not a use of that session.
- **The schedule's span.** The schedule ran inside the window, from 22:45:04 UTC to 00:09:43 UTC, 1 h 25 min:
  - three gated rounds of 4 min 9 s to 4 min 16 s each;
  - then the two reported runs, of 6 min 29 s and 5 min 11 s.
- **No recorded interruption.** No excluded time window was recorded (`windows` is empty in every latency record).
  One other agent session showed one activity at 23:56:49 UTC, during round 3's run; at the window's end the owner
  confirmed that session had not been in use. The quiet rule voided nothing.

### CPU the runs saw

The instrument reads the whole machine's CPU busy fraction (GetSystemTimes) in two places:

- over each 10 s quiet window before and after a run;
- over each session, as `session_cpu_busy`.

The figures below come from the sample logs `opencode-all-plugins-typed.jsonl`,
`opencode-rule-alone-typed.jsonl` and `claude-all-plugins-typed.jsonl` in `pr07/latency/`.

| Run | Quiet before | Quiet after | Arm sessions, mean (max) | Reference sessions, mean (max) |
|---|---|---|---|---|
| Gated, round 1 | 0.0193 | 0.0089 | 0.096 (0.100) | 0.079 (0.088) |
| Gated, round 2 | 0.0057 | 0.0137 | 0.095 (0.105) | 0.085 (0.112) |
| Gated, round 3 | 0.0085 | 0.0120 | 0.102 (0.136) | 0.089 (0.118) |
| Reported, opencode rule alone | 0.0217 | 0.0122 | 0.081 (0.108) | 0.085 (0.133) |
| Reported, Claude Code all plugins | 0.0105 | 0.0092 | 0.130 (0.173) | 0.130 (0.166) |

- **Thresholds.** Every quiet window read at most 0.0217, far below the 0.30 void threshold. No session read above
  0.173.
- **Arm against reference.** In the gated cell, the arm sessions' mean CPU is 0.011 to 0.017 above the reference
  sessions' in each round. That is expected of an arm that starts several extra processes per call. In the two
  reported runs, the two sides' means are within 0.004 of each other. Arm and reference sessions alternate in pairs,
  so a slow change in the machine's load reaches both sides alike.
- **Round 3's last two arm sessions, inferred.** Their calls began at 23:57:03 and 23:57:17 UTC, after the other
  session's activity, and read 0.135 and 0.136, the highest CPU of the gated cell. Their slowest warm calls took
  1,353.7 and 1,146.6 ms, against at most 1,070.6 ms in the run's other 13 arm sessions. They likely account for
  run 3's higher added p95 (763.039 ms, against about 600 ms in runs 1 and 2). This is inferred from these figures,
  not tested. The pooled interval stays below the veto with them in it.

## Written losses on opencode

From `toolframe/bridge/opencode/README.md`:

- opencode's user shell (a line typed with `!`) has no `execute.before` event, so no entry judges it.
- session-workflow's other hooks (SessionStart, Stop and the rest) do not run on opencode. The plan writes each as
  a loss.
- `owner_acts_gate`'s file arm: opencode's file tools (`write`, `edit`, `patch`) are not typed in this phase, so a
  write to a governed file through them is not judged. harness-kit keeps carrying the owner-acts rule for real
  opencode sessions.
- `owner_acts_gate` guards Claude Code's governed home, not opencode's configuration.
- `PostToolBatch` and `Stop` are not emulated.
- cmd is not read. The gates read bash and PowerShell only.
- A shell call made through Code Mode's `execute` tool is unmeasured on 2.2.5. The test homes switch Code Mode off.
- A failed `post` (of an entry, the runner or the plugin) leaves the series gate's record of a created pull request
  unwritten, so a later second create passes. Claude Code does not block on a failed PostToolUse hook either.
- Every entry not on the list does not run, and is written as a loss that `status` shows.
- A root-session message the person did not type is left to `owner_acts_gate`'s own filter, as in Claude Code.
- A subagent's call whose root lookup failed is judged under the subagent's own session id, so the series records
  and the prompt mark kept under the root session's id are not seen for that call. The prompt hook of such a
  session is not sent, and its session is marked.
- The bridge's data folder (options, plugin state, prompt marks) is writable by the model's tools, and no gate
  guards it in this phase. Edits made after setup refuse the runner's calls until the file is restored. One narrow
  window remains: a file written and restored while one runner command runs is seen by neither check. The same edit
  made before opencode starts is read at setup: an edit that changes a plugin version, empties the list or removes a
  typed tool turns the listed entries into losses, so their calls pass, until a later phase guards those files. Two
  opencode processes that share a data folder with different options refuse each other's runner calls, since each
  finds the options file changed.
- Of the 15 losses in harness-kit's opencode contract, the README marks:
  - 4 as carried: `no-origin-field`, `prompt-origin-unproved`, `account-stores-reachable` and
    `owner-typed-shell-unjudged`;
  - 2 as changed under the typed bridge: `prompt-note-lost-keeps-earlier` and `facts-do-not-cross-runs`;
  - 9 as not carried in this phase, most of them waiting for the launcher: `plugin-load-failure-silent`,
    `config-write-drops-plugin-in-process`, `later-plugin-rewrites-input`, `fetch-inside-execute`,
    `bare-start-without-plugin`, `network-beside-proxy`, `shell-config-write-window`,
    `project-file-removes-plugin-in-bare-start` and `project-file-removes-plugin-after-switch`.

## Lines of code

Lines of code (count_lines.count_text): runner 975, plugin 411, reader 66

- **Runner.** The five files of the adapter's digest that are Python: `runner.py` 492, `payload.py` 121,
  `entries.py` 318, `shell_rule.py` 22 and `canary.py` 22.
- **Plugin.** `toolframe/bridge/opencode/index.js`.
- **Reader.** craft-collection's `plugins/session-workflow/hooks/tool_call.py`.
- **Commits counted at.** toolframe `4cfad5e` (its `toolframe/bridge/` is identical to the merge `702ebcb` and to
  this report's commit), and craft-collection `efb3615`.
- **The rule.** `tools/count_lines.py`'s own `count_text`:
  - in Python, a line holding a token other than a comment, with docstrings left out;
  - in JavaScript, a line with a character outside comments.

The command, run once from the toolframe repository's root, with `TOOLFRAME_CRAFT_COLLECTION` naming a
craft-collection clone that holds `efb3615`. The files are read from git at the two commits:

```
uv run --no-project -- python -B -c 'import os, subprocess, sys; sys.path.insert(0, "tools"); from count_lines import count_text; show = lambda repo, sha, path: subprocess.run(["git", "-C", repo, "show", sha + ":" + path], capture_output=True, text=True, encoding="utf-8", check=True).stdout; T, C = "4cfad5e", "efb3615"; craft = os.environ["TOOLFRAME_CRAFT_COLLECTION"]; files = ["runner.py", "payload.py", "entries.py", "shell_rule.py", "canary.py"]; each = {f: count_text(f, show(".", T, "toolframe/bridge/" + f)) for f in files}; plugin = count_text("index.js", show(".", T, "toolframe/bridge/opencode/index.js")); reader = count_text("tool_call.py", show(craft, C, "plugins/session-workflow/hooks/tool_call.py")); print(f"Lines of code (count_lines.count_text): runner {sum(each.values())}, plugin {plugin}, reader {reader}"); print(each)'
```

It printed the line above and
`{'runner.py': 492, 'payload.py': 121, 'entries.py': 318, 'shell_rule.py': 22, 'canary.py': 22}`.

The phase's size estimate was about 1,000 new lines in toolframe without tests. The runner and the plugin alone
come to 1,386 by this rule. `allowed.py`, `status.py` and `parity.py` are not counted here.

## Hours against the estimate

- **What a figure measures.** Each figure is a git range: from the task's first commit (author date) to its merge
  commit on the series' integration branch. Task 1 is the exception: it is in craft-collection and merged into
  nothing yet, so its range runs from its first commit to its last.
- **What it leaves out.** This is the same measure the estimate's basis used. It leaves out the time before a
  task's first commit. Judging by their commits (task 3 opens with one commit holding the whole runner, task 4
  with two commits made in the same second), that time is large for tasks 3 and 4.
- **Overlap.** Ranges overlap where tasks ran at once, so their sum is not elapsed time.

| Task | Git range | Hours | Estimate (hours) |
|---|---|---|---|
| 1: shared call reader (craft-collection, branch `feat/session-workflow-call-reader`) | `7e388e4..efb3615` (2026-12-08 02:17 to 05:10) | 2.89 | 3 to 5 |
| 2: the recorded facts | `00fe0e2..a44744f` (2026-12-08 07:30 to the merge at 14:07) | 6.62 | 3 to 5 |
| 2, a repair: the folder a `workdir` call ran in | `c501367..2b9e97d` (2026-12-08 14:45 to the merge at 14:56) | 0.18 | (in task 2) |
| 3: the runner, table, list and status | `821dad6..5a3f6ce` (2026-12-08 14:31 to the merge at 15:53) | 1.36 | 5 to 8 |
| 4: the opencode plugin | `a15b471..58be7e8` (2026-12-08 17:33 to the merge at 17:54) | 0.35 | 3 to 5 |
| 5: the parity replay and the list's rows | `193251f..068e149` (2026-12-08 18:40 to the merge at 22:28) | 3.80 | 4 to 6 |
| 5, a repair: the prompt hook returns on a failed setup | `3be6b83..3537de9` (2026-12-09 06:48 to the merge at 12:03) | 5.25 | (not estimated) |
| 6: live refusal and guard cells | `f4f22ff..702ebcb` (2026-12-08 22:40 to the merge at 2026-12-09 18:08) | 19.48 | 6 to 9 |
| 7: latency and this report | `4cfad5e..a4b2984` (2026-12-09 18:19 to 2026-12-14 21:26), ending at the last commit before this report's own commit, which follows it; the merge is not made yet | 123.11 of calendar time | 4 to 6 |

(Times are UTC−3.)

- **Tasks 1 to 6.** The union of the ranges, repairs included, is 34.50 hours, within the estimate of 24 to 38
  hours for the same tasks. Their plain sum is 39.93 hours, because two repairs ran inside other tasks' ranges and
  are counted again: task 2's repair inside task 3's range, and task 5's repair inside task 6's.
- **Task 6.** Its range includes a stop on 2026-12-08: the live cells showed that the plugin's prompt hook, by
  throwing on a failed setup, kept opencode from making any tool call. It also includes the overnight wait for the
  owner's choice of repair, and the repair (task 5's second range).
- **Task 7.** Its range is mostly calendar time waiting for attested measurement windows. The first window, set
  aside, lasted 1 h 42 min; the second lasted 1 h 40 min, of which the schedule ran 1 h 25 min
  (`pr07/defender.json`). Measured from git and those spans alone, task 7's working time cannot be separated from
  the wait.
- **The phase as a whole.** The estimate was 28 to 44 hours. The figures above exceed it for tasks 2 and 6 and
  fall below it for tasks 3 and 4.

## What the next phase needs

- **The design carried forward.** The typed bridge was chosen before this phase, and the choice stands: this
  phase's results do not reopen it, and the veto reading above does not reopen it on latency. If the added time
  matters in use, the first remedy to measure is a `post` that runs
  without being awaited, with `pre` waiting for the same session's pending `post`. It changes files of the adapter's digest, so the parity
  replay runs again and rewrites the list's rows.
- **The launcher.** By the owner's choice, this phase built only the canary's deny and allow rule, and no real
  opencode session loads the adapter. The launcher still needs:
  - the canary run before each start;
  - the config watch;
  - the file watcher switched off;
  - the rendered opencode policies;
  - the start-up checks.

  Until it exists, harness-kit stays the only path for real opencode sessions. Nine of the 15 contract losses wait
  on it.
- **The file tools.** opencode's `write`, `edit` and `patch` need a type (`file.modify`) in the table. Only then
  does `owner_acts_gate`'s file arm run on opencode, and harness-kit can stop carrying the owner-acts rule.
- **Publishing the reader.** craft-collection's reader commit (`efb3615`, session-workflow 0.32.0) is local. If
  session-workflow's version on `main` moves first, the version must be raised again, and the parity, cells and
  latency run again.

## Known limits

From the review of the latency path before the window (read-only, adversarial):

- **The runner's watched set omits the adapter.** The runner keeps a resumed run's sample lines only when their
  commit matches HEAD under `probes/latency.py` and `probes/plugins/`. Its dirty check watches the same two paths.
  `toolframe/bridge/` and `probes/paths/` are outside that set. A later adapter change followed by a resume or a
  re-run could pool samples from two adapters without a warning.
  - This window is not affected: it ran once, from a clean `4cfad5e`, with no resume, and its latency folder held
    no earlier sample.
  - The fix is to add those folders to the watched set, before any re-run.
- **A reported run has no session cap.** If the per-sample log check rejected every sample of a reported opencode
  run, the run would start sessions until stopped. It did not happen: 240 of 240 arm samples were accepted.
- **The check and the cited log are different files.** The per-sample check decided from the test home's live
  runner log, while the sample line cites the kept copy. The two are the same file at the moment of the check, but
  nothing asserts that they match.
- **The runner writes outside the records folder.** It appends its `[[rounds]]` tables to the tracked schedule
  file (deliberately; this report's branch commits them). The bridge runner writes `__pycache__` into the
  repository's `toolframe/bridge/`, which git ignores. The hook entries' `uv run` uses the real uv cache.

From the earlier tasks:

- **The shell rule.** On opencode 2.2.5 a plugin cannot read the resolved `shell` config key. So the copied shell
  rule answers `unknown` for every call, and both gates read every shell command in both dialects. The two listed
  parity rows follow from this.
- **The parity replay.** It converts Claude Code payloads to opencode events. Only the live cells check the shapes
  real opencode events have. The replay is most of the test suite's wall time.
- **A listed plugin's digest is checked on every call.** A change in its `hooks/` folder that keeps the plugin's
  version (a test-only edit, for example) refuses the watched calls on opencode until the parity replay runs again.
- **The opencode owner-acts guard cells** judge the gate by its entry's ending in the runner's log, not by the
  gate's own log line. A gate in observe mode would also end `no-opinion` on an allow cell.
- **The paired controls "under the prompt mark".** These are shown by refusal row 2 only. Rows 5 and 7 leave no
  mark.
- **After a failed setup** the plugin writes no log line, so `status` shows no refusal for that session.
- **The plugin reads the type table at setup** in a second Python process. It appends its own log lines without
  the runner's lock; an interleaving was not observed.
- **On a timeout, the runner kills an entry's process tree.** On Windows a grandchild whose parent has already
  exited is not reached.
- **Claude Code's `cwd` after a `cd`** was measured only in test homes outside the user's temporary folder. In homes
  under it, Claude Code could not read its shell's folder back and reset it.
- **The smoke and the schedule disagree.** Before the window, a single smoke session pair, not under the quiet
  rule, read a gated warm added p95 of 1,421 ms. The schedule's three runs read 600 to 763 ms. One session pair is
  not a measurement, and only the schedule's records are cited here.
