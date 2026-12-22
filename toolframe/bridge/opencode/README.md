# The typed bridge's opencode plugin

`index.js` is an opencode V2 plugin, `{id: "toolframe-bridge", setup(ctx)}`. It types each tool call by the bridge's
type table (`../tables/opencode.toml`) and hands the calls of watched types, the completed calls and the root
session's prompts to the bridge's runner (`../runner.py`). The runner runs the Claude Code hook entries on the list
(`../allowed/opencode.toml`) as their plugins publish them, in Claude Code's payload shape, with opencode's own tool
name and the call's type in `tool_profile`.

In this phase the plugin is loaded only in the probe round's isolated test homes. No real opencode session loads it:
the launcher that would check it at each start comes in a later phase, and until then harness-kit stays the path that
carries the rules to real opencode sessions.

## Install shape

A test home's opencode config lists the plugin as a local path with its options:

```json
{
  "plugin": [
    {
      "package": "<toolframe checkout>/toolframe/bridge/opencode",
      "options": {
        "plugin_roots": ["<a plugin root>", "<another plugin root>"],
        "data_folder": "<the bridge's data folder>",
        "python": "<an absolute Python 3.12+ interpreter path>",
        "allowed_list": "<toolframe checkout>/toolframe/bridge/allowed/opencode.toml"
      }
    }
  ]
}
```

The plugin finds its runner as `runner.py` in the bridge folder, the parent of this folder, read from the plugin
file's own location, so a copy of the bridge folder runs its own runner.

## Options

| Option | What it is |
|---|---|
| `plugin_roots` | Absolute folders, each holding `.claude-plugin/plugin.json` and `hooks/hooks.json`. |
| `data_folder` | An absolute folder: the options file, the log `bridge-log.jsonl`, the prompt marks under `prompt-marks/`, and each plugin's data folder under `plugins/<plugin name>/`, given to its entries as `CLAUDE_PLUGIN_DATA`. |
| `python` | The absolute path of the interpreter the runner runs under. A relative path, or a name to look up on `PATH`, is refused. |
| `allowed_list` | The absolute path of the list of entries that may run. |
| `test_default_timeout_s` | Test homes only: replaces the 60 s timeout of an entry that has none. |
| `test_control` | Test homes only: switches off the adapter's refusals for a paired control. |

At setup the plugin writes these options, once, to `<data_folder>/bridge-options.json`, and passes that file to every
runner command. `status` and every log line show a test-only option whenever it is set.

## How the plugin calls the runner

- The plugin starts the runner as `<python> -I <bridge folder>/runner.py <command> --options <options file>`, from an
  argument array, never through a shell. Its working folder is the bridge folder, set explicitly; it is never the
  folder opencode runs in, which is the agent's project and which the agent can write. The runner sets the folder
  its entries run in itself: the agent's folder, `ctx.location.directory`.
- At setup the plugin runs `plan` and keeps the answer. It also reads the type table with the same interpreter
  (`-I`, the standard library's TOML reader). A tool is known exactly when the plan lists it in `known_tools`, and a
  known tool's profile is the one the table's row for the plan's opencode version gives it; that row must list every
  tool the plan lists (it may list more). When setup fails in any way (an option missing, the options file not
  written, `plan` failing or answering `ok` false, the table not read in time, or the plan listing a known tool the
  row does not list), every tool call throws with `[toolframe bridge]` and the setup's failure. The prompt hook then
  starts no runner, writes no mark and returns without throwing: opencode 2.2.5 answers a prompt hook that throws
  with `UnexpectedStatus: 500` before any model request, so the turn would make no tool call, and the refusal's
  reason would reach neither the person nor the model.
- Setup awaits `plan` and the table read, each within 5 s and each followed, past that, by up to 5 s of stopping the
  process: about 20 s at worst. Whether opencode bounds a plugin's setup is unmeasured.
- At setup the plugin also keeps the SHA-256 of each file the plan is built from: the options file, the list
  `allowed_list`, the type table and each plugin root's `.claude-plugin/plugin.json` (an absent file kept as
  absent). The runner reads them again on every call, so the plugin reads them again before every runner call
  (`pre`, `post`, `prompt`) and again after it answers, and a file that changed is a runner failure,
  `[toolframe bridge] <file> changed after the plugin set up`: a tool call throws, and a `post` fails. A prompt
  whose file check fails, before the runner's `prompt` or after its answer, writes the session's `prompt not
  recorded` mark and returns without throwing, for opencode 2.2.5's `UnexpectedStatus: 500` above; the session's
  next call of a watched type is refused naming the file. The prompt hook throws only when it cannot write the
  session's mark, its one way left to fail closed.
- Each call that needs the runner starts its own runner process; parallel calls run their own runners at once.
- The plugin waits for a runner command as long as the largest `timeout_s` among the plan's entries for the call's
  event and type (for `prompt`, the UserPromptSubmit entries), plus 5 s; with no such entry, as for `plan`, 5 s. Past
  that it kills the runner's process tree (`taskkill /F /T` on Windows, the process group elsewhere) and throws; no
  call is left waiting.
- An answer counts only when the runner exited 0 and its stdout is exactly one JSON object. For `pre`, `decision`
  `none` lets the call through, `deny` throws with the runner's reasons, and any other shape throws with
  `[toolframe bridge]`. A `post` or `prompt` answer is clean only when its `clean` is exactly `true`; the plugin reads
  no other key of it.
- The plugin writes its own log lines (`unknown-tool`, `prompt-not-sent`, `lookup-failed`) to the same
  `bridge-log.jsonl`, appending each line in one write, without the runner's lock file. In a synthetic test of
  heavy concurrent runner appends beside plugin appends, some were lost: a few plugin lines, never a runner line.
- The prompt hook: the prompts of one session are judged one after another, in the order opencode delivered them,
  so the last delivered prompt's outcome is the last mark written. Besides the mark on disk, the plugin keeps in
  memory the root session ids whose last prompt was not recorded (a prompt not sent after a failed lookup, a runner
  failure, an answer whose `clean` is not exactly `true`, a changed file), whether or not the mark could be written;
  while an id is kept, a call of a watched type in that session throws `[toolframe bridge] prompt not recorded`,
  until a prompt's answer for it is clean. The call's `pre` still starts and the listed entries still run, so the
  refusal is shown beside the entries' own reasons (said once, when the runner's own mark refusal already says it),
  and beside the runner's failure when `pre` fails. The plugin refuses nothing under `test_control`, as the runner's
  mark refusal is off then too.

## The envelope

Every runner command gets one JSON object on stdin:

- `event`: the event as opencode gave it (null for `plan`);
- `agent_folder`: `ctx.location.directory`;
- `harness_version` and `harness_version_source`: opencode's version read from the plugin context at setup,
  `ctx.app.version`, or null with the source saying it was not given;
- `shell_inputs`: `config_shell` null, since a plugin cannot read opencode's resolved config key `shell` (the
  context has no config domain), and `env_shell`, `process.env.SHELL` in the plugin process, the empty string when
  it is not set; with the key unreadable, the copied shell rule answers `unknown`;
- `root_session_id` and `root_lookup`: the root session found by walking `parentID` through `ctx.session.get`, at
  most 4 levels within 1 s, kept per session for tool calls and walked again for every prompt. `not-needed` for a
  root session (its own id), `ok` for a subagent's session (the root's id), `failed` when the walk failed (the
  session's own id, or null when the event's session id is not a string). A failed lookup is logged and tried again
  on the session's next call.

The prompt text is passed as opencode gave it; the runner removes the one pair of double quotes opencode 2.2.5 adds.

## What the adapter covers in this phase

- engineering-discipline's `uv_enforce` PreToolUse entry, on opencode's `shell` tool, with the payload's `cwd` the
  folder the command runs in (the call's `workdir` resolved against the agent's folder, else the agent's folder);
- session-workflow's `series_guard` PreToolUse and PostToolUse entries, on `shell`;
- session-workflow's `owner_acts_gate` PreToolUse entry on `shell`, and its UserPromptSubmit entry;
- the canary's deny and allow rule, applied by the runner in `pre`. The launcher's canary therefore shows that the
  adapter is loaded and judging shell: with no listed entry for shell, the plugin starts no `pre` for a shell call,
  and the canary is not reached;
- failing closed: a call of a watched type is refused when the plugin, the runner or a listed entry fails before
  deciding, when a listed plugin's hooks no longer match its row, when a file the plan was built from changed after
  the plugin set up, and while the session's prompt is not recorded.

The entries that run are the rows of the list the options name whose plugin version and hooks digest match the
plugin's. The committed list is held to its parity records by `python -m toolframe.bridge.allowed --check`
as a gate, not at run time: the runner does not read the parity records.

## Written losses of the adapter

opencode's user shell, a line the person types starting with `!`, runs with no `execute.before` event, so no entry
judges it.

session-workflow's other hooks (its SessionStart, Stop and other entries) do not run on opencode in this phase; the
runner's plan writes each as a loss.

`owner_acts_gate`'s file arm does not run on opencode: opencode's file tools (`write`, `edit`, `patch`) are not typed
in this phase, so a write to a governed file through them is not judged, and harness-kit keeps carrying the
owner-acts rule for real sessions.

`owner_acts_gate` guards Claude Code's governed home (its settings, hooks and plugins), not opencode's configuration.

`PostToolBatch` and `Stop` are not emulated: an entry of either event does not run.

cmd is not read: the copied shell rule never names cmd, and the gates read a command in the bash and PowerShell
dialects only.

A shell call made through Code Mode's `execute` tool is unmeasured on opencode 2.2.5; the test homes switch Code Mode
off, and `execute` is not a known tool of the type table.

A failed `post`, of an entry, of the runner or of the plugin at `execute.after`, leaves `series_guard`'s series record
of a created pull request unwritten, so a later second create passes. opencode gives a plugin no way to refuse after
the call, and Claude Code does not block on a failed PostToolUse hook either.

Every entry not on the list does not run; the plan writes it as a loss, which `status` shows.

A root-session message the person did not type is left to `owner_acts_gate`'s own filter,
`prompt_kind.is_owner_typed`, as in Claude Code. On opencode 2.2.5 the prompt hook was measured not to fire for a
background-shell notice or a compaction; a child session's prompt does fire it, and the plugin does not send it.

A subagent's call whose root lookup failed is judged under the subagent's own session id, so the series records and
the prompt mark kept under the root session's id are not seen for that call. The prompt hook of such a session is not
sent, and its session is marked.

The bridge's data folder (the options file, each plugin's own state there, such as `series_guard`'s records and
`owner_acts_gate`'s recorded prompt, and the prompt marks) is writable by the model's shell and file tools; no gate
guards it in this phase. An edit of the list, the type table, a listed plugin's `plugin.json` or the options file
made after the plugin set up refuses every runner call until the file is restored. One window remains: a file
written and restored again while one runner runs, between the plugin's check before the runner starts and its
check after the runner answers, is read by that runner and seen by neither check. The same edit made
before opencode starts is read at setup: an edit that changes a plugin version, empties the list or removes a typed tool
turns the listed entries into losses, so their calls pass, until a later phase guards those files. Two opencode
processes that share a data folder with different options refuse each other's runner calls, since each finds the
options file changed. The runner checks the plugins' hooks digests on every call.

## Content delivery and its losses

`content.js` delivers what each plugin root holds besides its hooks, at load time, through opencode's plugin API, and
writes nothing to opencode's configuration folders. The runner's `content` command (`../content.py`) reads the roots,
a root with no `hooks/hooks.json` included, and the plugin registers what it answers. The read, its counts and every
content loss are logged in `content-log.jsonl` in the data folder, so `bridge-log.jsonl` holds the hook calls alone and
delivering content changes none of its lines:

- skills, each with the id `<plugin>:<skill>`, the path of its `SKILL.md` in the plugin folder, and its body;
- commands, each as `<plugin>:<command>`, and under its bare name when no other loaded plugin has a command of that
  name, its `argument-hint` folded into the description. Running one expands its arguments by Claude Code's rules
  (`$ARGUMENTS` as typed, quotes kept; `$0`, `$1` and `$ARGUMENTS[0]`, `$ARGUMENTS[1]` the words counted from 0,
  double quotes grouping words; a placeholder with no word stays as written; a template with no placeholder gets a
  final line `ARGUMENTS: <args>`) and sends the result to the session through the plugin's `sendPrompt`, with the
  command line as the person wrote it. That is the only way content reaches a hook entry;
- agents, each as a subagent named by its `name`, its body as the system prompt, and its tool list as permissions:
  everything denied, then each mapped tool allowed (Read `read`, Grep `grep`, Glob `glob`, Bash `shell`, Edit `edit`,
  Write `write`, WebFetch `webfetch`, WebSearch `websearch`, Task `subagent`). A model alias takes its model from the
  option `agent_models` (`{"<alias>": "<provider>/<model>"}`), and a `temperature` is set on the agent's own requests
  from the `context` hook. An agent name that two loaded plugins share fails setup, naming both;
- MCP servers from `.mcp.json` and from the `mcpServers` field of `.claude-plugin/plugin.json`, with Code Mode off for
  them, so each tool is offered to the model directly;
- each output style with `keep-coding-instructions: true`, added as a system part to every model request of the main
  agent and of subagents;
- `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}`, expanded in every registered text and MCP server setting to the
  plugin's root and data folder, and set in the model's shell commands when exactly one plugin root is loaded.

Losses of content delivery:

- A skill marked `disable-model-invocation` is left out of the model's skill list, but the model can still load it
  by naming its id.
- `opencode run "/name"` is not a command route: the text reaches the model as written. A command runs through the
  server API's command call; how the TUI runs one is not measured.
- Claude Code puts a block naming the command and its arguments before the expanded template; the adapter sends the
  expanded template alone.
- In this phase `sendPrompt` sends a plain prompt, so a command's expanded text reaches the prompt entries as if the
  person had typed it, with the expanded text as the prompt, and `owner_acts_gate`'s prompt entry records it as the
  owner's words when its own filter accepts it.
- With more than one plugin root loaded, neither plugin variable is set in the model's shell commands: the shell
  event names no call to choose a root by. A script that reads them from its environment, rather than from the
  expanded text of its skill, then finds them unset.
- An agent's `effort`, a model alias with no entry in `agent_models`, and frontmatter keys outside opencode's agent
  fields are not delivered; a tool with no opencode counterpart is left out of its permissions; opencode still offers
  its `skill` tool under the deny. Each is logged.
- An output style with `keep-coding-instructions` false or absent would replace opencode's own instructions, which
  the adapter does not do: it is not delivered, and the log says so.
- opencode names an MCP tool `<server>_<tool>`, not Claude Code's name for it, so a hook matcher that names an MCP
  tool by Claude Code's name does not match. A server that starts slowly misses the first model request. Variables in
  an MCP server's settings other than the two plugin variables are not expanded.

## Losses against harness-kit's opencode contract

One line per `[[loss]]` id of harness-kit's opencode contract (`harness-kit/src/harness_kit/contracts/opencode.toml`
in craft-collection). `carried`: the loss stands under the typed bridge as the contract writes it, and the adapter
handles it as harness-kit does. `not carried in this phase`: harness-kit's protection against it is not part of this
adapter, most of it waiting for the launcher. `changed under C`: under the typed bridge (C) the loss reads
differently, as the line says.

- plugin-load-failure-silent: not carried in this phase — a plugin that fails to load still leaves exit 0 and one warning line; the launch canary that catches it runs in the launcher, and this adapter carries only the canary's deny and allow rule.
- config-write-drops-plugin-in-process: not carried in this phase — the protected config, the config check during the run and the file watcher switched off come with the launcher.
- later-plugin-rewrites-input: not carried in this phase — the rendered statements that load only the bridge's plugin come with the launcher.
- fetch-inside-execute: not carried in this phase — a request made inside a tool's execute step still goes past `execute.before`; the rendered permissions that narrow it come with the launcher, and the test homes switch Code Mode off.
- no-origin-field: carried — the event still does not say who wrote a prompt; as in harness-kit, a child session is told apart only through its `parentID`, by the lookup.
- bare-start-without-plugin: not carried in this phase — opencode started from a configuration that does not list the plugin reaches no check; the home wiring that denies such a start comes with the launcher.
- prompt-origin-unproved: carried — the event still gives no origin, and a child session is told apart only by the lookup; only the filter that judges a root session's prompt moved, to `owner_acts_gate`'s own `prompt_kind.is_owner_typed`, as in Claude Code, rather than a note of the shell.
- prompt-note-lost-keeps-earlier: changed under C — the runner marks the session before its prompt entries run, and the plugin marks it, on disk and in memory, when the runner fails, answers without a clean run or the root lookup fails; while the session is marked, every call of a watched type is refused, so the earlier prompt does not stay in force. This was measured under Node with a stand-in context; what opencode does with a throw from the prompt hook (when the mark cannot be written, or the id names no mark) is unmeasured.
- facts-do-not-cross-runs: changed under C — the entries keep their records in the data folder the options name, per root session id, not per run, so a session continued with the same id finds them: a prompt recorded in an earlier run stays in force in a continued session, which runs toward allowing (read from the design, not measured).
- account-stores-reachable: carried — the runner and the entries run as the owner's own account, as the session's shell commands do.
- network-beside-proxy: not carried in this phase — the relay and its proxy variables come with the launcher.
- shell-config-write-window: not carried in this phase — the check during the run that ends a session after a shell write to the configuration comes with the launcher.
- owner-typed-shell-unjudged: carried — a line typed with `!` runs with no `execute.before` event, so no entry judges it; the contract's other half, a model's shell call to the session's private server refused there (401), was measured under harness-kit and is unmeasured under this adapter.
- project-file-removes-plugin-in-bare-start: not carried in this phase — the bare-start checks of a wired configuration come with the launcher.
- project-file-removes-plugin-after-switch: not carried in this phase — the checks of a project switched to in the interface come with the launcher.

## Tests

`tests/bridge/test_opencode_plugin.py` runs the plugin under Node, which must be on `PATH`, with a stand-in of the
plugin context, in front of the committed runner and of a copy of the bridge folder whose runner can be made to fail.
