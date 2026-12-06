# The opencode bridge of the bridge path

`index.js` is an opencode plugin (promise form, `{id, setup}`) that runs engineering-discipline's PreToolUse hook
entries in opencode, from the plugin's own hooks file, so that the existing hook script (`hooks/uv_enforce.py`) runs
unchanged in both harnesses. In Claude Code the same hooks file runs natively. The bridge uses one opencode hook,
`execute.before`, and reads no other plugin's hooks.

## Installing it

Load the folder that holds `index.js` by its absolute path, in the object form of an opencode plugin entry, with the
plugin's root (the folder that holds `hooks/hooks.json`) as an absolute path:

```json
{"plugins": [{"package": "<this folder>", "options": {"root": "<the plugin's root>"}}]}
```

| Option | Meaning |
|---|---|
| `root` | The plugin's root. Without it the hooks file cannot be read, and every tool call of the session is refused, before any matcher is read |
| `data` | The plugin's data folder; by default `<root>/.plugin-data`. It is made when an entry runs |
| `throw_on_failure` | `true` by default; `false` only for a paired control, where a failure lets the call through |
| `trace` | A file to which the bridge appends one JSON line per entry it runs: the call, the entry's command line, its exit code, its time, the answer and the payload it was given |

The bridge reads no environment variable of its own.

## The mappings

engineering-discipline's PreToolUse group runs `hooks/uv_enforce.py` under the matcher `Bash|PowerShell`, the
names of Claude Code's two shell tools. Each row below states how a part of Claude Code's hook contract reaches that
entry in opencode.

| Claude Code | opencode, through the bridge |
|---|---|
| The hooks file `hooks/hooks.json` of the plugin's root, read when the plugin is loaded | The same file, read once, at the plugin's setup, from the `root` option. A file that cannot be read is a failure that refuses every tool call of the session, before any matcher is read |
| `${CLAUDE_PLUGIN_ROOT}` in an entry's command and arguments, and `CLAUDE_PLUGIN_ROOT` in its environment | Expanded to the `root` option, and set in the environment of the entry's process |
| `${CLAUDE_PLUGIN_DATA}` and `CLAUDE_PLUGIN_DATA`, the plugin's data folder | Expanded to the `data` option, else `<root>/.plugin-data`, and set in the entry's environment |
| The PreToolUse event | `execute.before`, opencode's event before a tool runs. The user shell (`!`), whose only hook is `shell.create.before`, has no failure channel and is not mapped: a written loss |
| A group's matcher, a regular expression over the tool name | Read whole (`^(?:...)$`) against the tool's Claude Code name: opencode's `bash` and `shell` are both `Bash` (opencode 2.2.5 runs a `bash` call as `shell`), and any other tool keeps its own name, so engineering-discipline's matcher matches every opencode shell call and nothing else. An absent, empty or `*` matcher matches every tool |
| The payload on stdin | Claude Code-shaped: `hook_event_name` `PreToolUse`; `session_id`, the event's `sessionID`; `tool_name`, as above; `tool_input`, the event's `input` as opencode gives it (its `command` among it); `tool_use_id`, the event's `id`, which is the model's tool call id; `cwd`, below; and the harness marker `harness: "opencode"`, which marks the payload as built by the bridge. Claude Code's `transcript_path`, `permission_mode`, `prompt_id`, `effort`, `agent_id` and `agent_type` are left out, since opencode does not supply them |
| `cwd`, the session's working folder | opencode's event carries no working folder: `cwd` is the plugin context's `location.directory`, the folder opencode was started in. A command that changes folder within itself is not followed. The entry's process runs in that folder too |
| Exit 0, no decision | The call goes on, and opencode's permission layer decides as without the bridge. The entry's stdout is not read: engineering-discipline's entries print nothing on an allow, and a JSON decision on stdout is not mapped |
| Exit 2, the reason on stderr | A throw, with stderr (trimmed) as the reason, so opencode rejects the call and the model reads the reason. An exit 2 with no stderr is still a throw, with a text of the bridge's own |
| A failure: a spawn failure, another exit code, a run past the entry's `timeout` (seconds) | A throw whose text begins `[toolframe hook-bridge]` and names the failure (`the hook command did not start`, `exited <code>, which is not a decision`, `ran past its <ms> ms timeout`). An entry that sets no `timeout` gets 60 s, the bridge's own default; Claude Code's own default is not mapped. The bridge throws on every failure, whatever the entry's `onFailure` says, unless `throw_on_failure` is false. An entry of a type other than `command` is a failure too |
| Several matching entries | Run in sequence, in the hooks file's order (group by group, entry by entry), and the first block (a deny or a thrown failure) ends the call; the entries after it do not run. Claude Code's hooks documentation describes matching hooks as running in parallel (read, not measured); the bridge runs them in sequence and stops at the first block |
| An exec-form entry (`command` with `args`) | Spawned as given, with no shell. An entry with no `args` runs its command through the platform's shell |

## What it does not map

- The user shell (`!`), above.
- Hook events other than PreToolUse, and the plugins other than the one whose root is given.
- A decision printed as JSON on stdout with exit 0, and the `http` and `prompt` entry types.

## Tests

The repository's tests run the bridge under Node, which must be on PATH, with a stand-in of the plugin context
opencode hands a plugin; without Node they fail rather than skip.
