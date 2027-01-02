# The typed bridge's opencode plugin

`index.js` is an opencode V2 plugin, `{id: "toolframe-bridge", setup(ctx)}`. It types each tool call by the bridge's
type table (`../tables/opencode.toml`) and hands the calls of watched types, the completed calls, the root
session's prompts and the session events (a session's start, the end of its turn, each model step's calls) to the
bridge's runner (`../runner.py`). The runner runs the Claude Code hook entries on the list
(`../allowed/opencode.toml`) as their plugins publish them, in Claude Code's payload shape, with opencode's own tool
name and the call's type in `tool_profile`.

In this phase the plugin is loaded only in the probe round's isolated test homes. No real opencode session loads it:
the launcher that would check it at each start comes in a later phase, and until then harness-kit stays the path that
carries the rules to real opencode sessions.

## What the owner changes by hand on opencode

On opencode, nothing the owner types authorizes a change that session-workflow's owner-acts gate protects: not a
sentence such as "pode editar o CLAUDE.md", and not a command run with that sentence. The protected changes are edits
to the global `CLAUDE.md` and the settings files beside it, installing or changing plugins, setting user environment
variables and writing the global git configuration. On opencode the owner makes those changes by hand, outside the
session. Claude Code is unchanged: there a typed sentence still authorizes them. The rule needs session-workflow
0.33.0 or later, whose owner-acts gate reads the prompt's origin; the version the launcher's `pins.toml` pins and the
committed list names is one of those.

The reason is that opencode does not tell the plugin who sent a prompt. A prompt typed at the input, one another
plugin sends and one a program sends through opencode's server look the same to the plugin, and anything that can
reach that server can also run a command with words of its choosing. A permission that cannot be checked is refused,
so the plugin marks every prompt as no one's words (the origin `plugin`, "Session events" below). Commands will count
again only if it is measured that no other plugin and no model shell can reach opencode's server.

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
| `test_margin_s` | Test homes only: replaces the plugin's 30 s margin beyond an entry's timeout, so a test of a deadline need not wait it out. |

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
- Setup awaits `plan` and the table read, each within 30 s and each followed, past that, by up to 5 s of stopping
  the process: about 70 s at worst. A setup failure is written to the log as a `setup-failed` line with its
  `reason`, which the launcher's canary quotes. The skill, command, agent and MCP transforms are registered after
  the plan and the table read: the content read their first callback starts is synchronous and blocks every timer
  of the plugin, so run beside the plan it could spend the plan's deadline.
  Whether opencode bounds a plugin's setup is unmeasured.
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
  event and type (for `prompt`, the UserPromptSubmit entries), plus 30 s; with no such entry, as for `plan`, 30 s.
  The 30 s margin covers the interpreter's start, the plan's building, the guard's git reads, the log lock's wait and
  the ending of a timed-out entry, all on top of the entry's own timeout. Past
  that it kills the runner's process tree (`taskkill /F /T` on Windows, the process group elsewhere) and throws; no
  call is left waiting.
- The runner starts each entry in its own process tree: on Windows a job object the entry is put in before its first
  instruction, so every process it starts belongs to it, through `uv` or a virtual environment's `python.exe`
  between them; elsewhere its process group. An entry past its timeout, or one that exits while a process it started
  still holds its output, has that whole tree ended and counts as a failure.
- An answer counts only when the runner exited 0 and its stdout is exactly one JSON object. For `pre`, `decision`
  `none` lets the call through, `deny` throws with the runner's reasons, and any other shape throws with
  `[toolframe bridge]`. A `post` or `prompt` answer is clean only when its `clean` is exactly `true`; the plugin reads
  no other key of it.
- The plugin writes its own log lines (`unknown-tool`, `prompt-not-sent`, `lookup-failed`, `setup-failed`,
  `post-failed`) to the same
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
  most 4 levels within 10 s, kept per session for tool calls and walked again for every prompt. `not-needed` for a
  root session (its own id), `ok` for a subagent's session (the root's id), `failed` when the walk failed (the
  session's own id, or null when the event's session id is not a string). A failed lookup is logged and tried again
  on the session's next call.
- `prompt_origin`, in `prompt` only: `adapter` for a prompt the plugin sent of its own accord, and `plugin` for its
  expansion of a command (with `command_line` beside it) and for every other prompt; the plugin never names `harness`
  or `command` (see "Session events");
- in `session-start`: `source`, `session_start_detail`, `start_folder` and `route`; in `stop`: `stop_hook_active`,
  `last_assistant_message` and `route`; in `batch`: `route` and `calls`, each call's `execute.before` event, its
  `execute.after` event (null for a refused call) and its refusal text (null for a call that ran);
- `call_seq`, in `pre` and `post` only: the plugin's number of the call, which the runner's log lines name;
  `execute.before` takes the next number of a counter and keeps it under the call's id and tool name until
  `execute.after` takes it, and a `post` carries null when no number was kept.

The prompt text is passed as opencode gave it; the runner removes the one pair of double quotes opencode 2.2.5 adds.

## The file tools

opencode 2.2.5 changes files through three tools: `write` and `edit`, and `patch`, which a gpt-like model id is
offered in place of both (the model id alone decides it). The type table types all three as `file.modify` and
knows Code Mode's `execute` with no profile: under Code Mode each tool `execute` runs reaches `execute.before` and
`execute.after` under its own name, with the outer call's id.

- One payload per call carries every file the call changes, as the `file.modify` profile's operations: `write`
  gives one `write` operation and `edit` one `edit` operation for its `path`; `patch` gives one operation per file
  header of its patch text (`../patch_text.py`): an added file is a `write`, an updated one an `edit`, an updated and
  moved one an `edit` and a `move` from the old path to the new one, and a deleted one a `delete`. `tool_name` and
  `tool_input` stay as opencode gave them.
- Every path is absolute. opencode passes a path as the model wrote it and resolves a relative one against the
  agent's folder, `ctx.location.directory`, never against the git root or a shell's folder, so the runner does the
  same: an absolute path is kept as given, and a relative one is joined to the agent's folder and normalised. A
  `file:` URL is read as the path it names.
- The patch text is read as opencode reads it: trimmed, its heredoc wrapper stripped, each line read without one
  trailing carriage return and trimmed. A file header names its file wherever it stands, indented or not;
  `*** Begin Patch`, `*** End Patch`, `*** End of File`, a line starting `*** Environment ID:` and every line not
  starting with `*** ` name none. When `file.modify` is watched or the guard option `real_guard` is true, a patch
  whose first line is not `*** Begin Patch`, that names no file or that holds any other line starting with `*** ` is
  refused with `[toolframe bridge] the patch text cannot be read, so the files it changes cannot be judged`, since
  such a line could name a file the runner would not judge. A `write` or `edit` with no path is refused the same way.
- A deny by any entry refuses the whole call, and opencode then applies none of it: a deny that concerns one file
  of a patch refuses every file of that patch.
- PostToolUse: `tool_response` is the result's `output` as opencode gave it for a completed call, and the error's
  message for a failed one; the profile carries the result `{}` for a completed call and `{"error": <message>}` for
  a failed one.
- The `protected-folders` rule, built into the runner: when `file.modify` is watched or `real_guard` is true, a
  file call any of whose paths lies in the bridge's data folder, the bridge folder or a plugin root is refused before
  any entry runs, with `[toolframe bridge] the adapter's own folders are not writable by the model`. Under
  `real_guard` the folders the option `forbidden_roots` names are protected too, and the guard's file arm judges
  first, with a text that names the path and why it is refused (see the guard rules below). A UNC or device path
  (`\\server\share`, `\\?\UNC\`, `\\?\Volume{`, `\\?\GLOBALROOT`, `\\.\`, `\??\`, with either slash, a
  loopback host such as `\\localhost\c$` included) is refused whenever the rule runs, with or without `real_guard`,
  judged from its text before any filesystem call, so no host is looked up. Each path and each folder is
  canonicalised alike (`../paths.py`): `..` normalised, an MSYS form (`/c/...`) read as its drive path and also as
  the folder opencode writes at the root of the agent folder's drive, a `\\?\` prefix before a drive stripped (a
  `\\.\` or `\??\` prefix is refused in every form, a drive after it included), case folded, and the deepest
  existing ancestor resolved, a dangling link included, which follows junctions and expands 8.3 names. A path or a
  protected folder that cannot be canonicalised refuses the call, and so
  does a relative path when the agent folder is unknown. A folder beside a protected one whose name only starts the
  same (`data-other` beside `data`) is not protected.
- Per-call state is keyed on the call's id and tool name together, with an event counter: each `execute.before`
  takes the counter's next number, a call sent to the runner keeps it until its `execute.after` takes it, and the
  runner's log lines name it as `call_seq`. An `execute.after` takes the oldest number kept for its id and tool
  name, first in, first out, so a `post` line names the number of the earliest unfinished call of that id and tool,
  which is its own `pre` line's unless opencode finishes calls of one id and tool out of order. The runner's log
  line of a file call names its operations.

## The guard rules

The guard catches mistakes, not intent. The barrier against a model that sets out to get round it is the separate
Windows user the session runs as in the separate-user wave, a boundary the operating system keeps; until then a
program the model writes and runs, an obfuscated command, or a command the rules do not read still reaches whatever
the session's Windows user can reach. Read the rules below as a net for mistakes, not
as a promise.

The launcher's `real` profile turns on the built-in guard rules with the option `real_guard` (`../guard/`); without
it they are inert. They catch a model's mistakes in the owner's tool repositories: a push to the default branch, a
force push, a credential or configuration reset, another model client started, a write into a folder the session
may not use.

With `real_guard` true, every call of a typed tool reaches the runner whatever the list watches, and the rules run
before any listed entry. A refusal names its rule in the answer's `refusals` and in the log line, with the rule's
own text:

- `owner-merge`, `[toolframe bridge] merging and pushing to the default branch stay the owner's`: `gh pr merge`; an
  API call (`gh api`, `curl`, `wget`, `Invoke-RestMethod`, `Invoke-WebRequest`) that writes to a merge or
  default-branch endpoint or carries a merge mutation, or writes to a forge's API with a body read from a file (the
  forge's `api.` host, or a path shaped as a repository API, `repos/` or `projects/` under an optional `api/` or
  `api/v<n>/`, or `api/graphql`; a local app's `http://localhost:8000/api/items` is not one), or writes to a URL it
  cannot read, which it refuses saying to write the URL out; a push whose
  destination, resolved by git's rules (the refspec, `push.default`, `remote.<name>.push`, `-c`), is the remote's
  default branch, read from the local `refs/remotes/<remote>/HEAD` (both `main` and `master` when it is absent);
  `git push --all` and `--mirror`.
- `owner-repo`, `[toolframe bridge] this repository act is the owner's`: the repository's administration (its
  settings, branch protection, rulesets, releases, tag and branch refs, workflow runs, through `gh` or the API;
  `gh release list` and `gh release view` read and pass), creating a repository (`gh repo create`), the repository's
  secrets and variables (`gh secret` and `gh variable` but `list` and `get`), a
  force push, deleting or moving a ref or a tag, `--no-verify` and `--no-gpg-sign`, `-n` on `git commit`, skipping
  the hooks by `SKIP`, `HUSKY`, `PRE_COMMIT_*` and the like, a bot merge command in a comment, and a
  write under `.github/workflows/`, `.git/hooks/` or the folder `core.hooksPath` names, or a push or commit that
  changes a file there. When a call adds or commits before it commits or pushes (`git add -A && git commit -m x &&
  git push origin feature`), the working tree's changes count too (staged, unstaged, and untracked files that are
  not ignored), since the repository is read before the call runs; a lone commit or push reads only what it takes.
  Under `.github/workflows/` and the hooks folder, ignored untracked files count as well, since a forced add or a
  `.gitignore` the call changes takes them. In a call of more than one part, a push (or a commit while a hooks folder
  is set) is judged only when every git subcommand before it is a git read (`status`, `log`, `diff`, `show`,
  `rev-parse`, `ls-files`, `fetch` without a destination ref, and `branch` and `tag` forms that change nothing),
  `add`, `commit`, or a branch created at the current position (`switch -c`, `checkout -b`, `branch <name>`, with no
  start point), and no `gh` command before it changes the local repository (`gh pr checkout`, `gh repo sync`,
  `gh repo clone`, `gh repo fork`); any
  other git subcommand before it, known or not, refuses it with "publish in a separate call, so the guard reads the
  repository as it ended up". Another program does not count: `uv run pytest -q && git push origin <branch>` and
  `ruff check . && git add -A && git commit -m x` pass (a written loss: such a program can change files the guard did
  not read, below). A loop's body counts whole before each of its invocations, as if repeated, and its
  working tree is read when the body adds or commits anywhere. So `git pull --rebase && git push` is refused, and the
  same two in two calls pass. A PowerShell loop (`foreach`, `for`, `while`, `do`, a `ForEach-Object` or `%` stage,
  with or without a label such as `:outer`) and a cmd `for` loop count as repeated in the same way (a written loss: a
  method loop, `.ForEach({ })` or `.Where({ })`, is not read as a loop, so `pwsh -c '(1,2).ForEach({ git push origin
  wf; git merge -q side })'` passes, as it did before), and the command
  after cmd's `do` is read as the program.
  A branch created at the current position and published under its new name in the same call (`git switch -c x &&
  git push -u origin x`) is judged as HEAD, which it points at, even when the name named another commit before the
  call; any other push source that names no commit before the call refuses the push, since what it sends cannot be
  read. A branch the call switched to replaces the current one for a later push only when the switch surely ran in
  the push's repository: joined to the push by `&&` from the start of the call, in the same folder, under a name git
  accepts. Otherwise (after `;`, `||`, a failed condition, in another clone, under an invalid name) the push is judged
  as sent from each branch HEAD may be on, and a refusal by either refuses.
  `git apply` and `git am` are judged by the paths the patch writes: each header's name less the `-p<n>` leading parts
  (one by default), and each `rename to` or `copy to` name less one part fewer, under the `--directory` folder; a
  strip level or a folder that cannot be read refuses.
  git's file lists are read with `-z`, without rename detection and over the whole tree, so a name git would quote
  (an accented one), a workflow moved out of its folder, or a push judged from a subfolder is still seen; a quoted
  name in a patch header is read back, and one that cannot be read refuses the patch.
- `owner-credential`, `[toolframe bridge] the session's credential and configuration are the owner's`: credential
  reads and writes (`git credential`, a credential helper, `gh auth` but `gh auth status`, `cmdkey /list`, the
  PowerShell credential store), the remote's URL and `HEAD`, `gh alias`, the launcher itself, a `git config` write
  or git's own `-c` of any key outside a short allow list (the user's name and e-mail, line endings, `core.quotepath`,
  `core.longpaths`, `init.defaultBranch`, `pull.rebase`, `pull.ff`, `fetch.prune`, `advice.*`, `color.*`),
  `--git-dir`, `--separate-git-dir`, `--template`, a path inside `.git/` or a git configuration file given to a
  program other than git or a reader, a write to opencode's project configuration, and setting, removing or clearing
  the variables that steer git, `gh`, the proxy and opencode (`env -i`, `unset`, `Start-Process
  -UseNewEnvironment`, `[Environment]::SetEnvironmentVariable` among the forms), `gh config get` of a key naming a
  token (whatever words stand between, `-h github.com` among them), and printing the session's token from the
  environment (`printenv GH_TOKEN`, `echo "$GH_TOKEN"`, the same for `GH_ENTERPRISE_TOKEN` and `GITHUB_TOKEN`). Written
  loss: `env` and a bare `printenv` print every variable, the token among them in the `token` mode, and pass, since
  they are everyday reads; only a form that names the token, such as `printenv GH_TOKEN` or `echo "$GH_TOKEN"`, is
  refused.
- `model-clients`, `[toolframe bridge] another model client needs the owner's yes`: `claude`, `opencode`, `codex`,
  `mantis`, a version-suffixed `claude-*` or `opencode-*`, and every client the option `model_clients` names, at
  program position or as a package a package runner starts, unless their only argument is `--version`, `--help` or
  `-h`. `command -v` and `command -V` look a name up and run nothing, so `command -v claude` passes.
- `protected-folders`: a working folder or a path argument under a `forbidden_roots` folder, under a `protected_paths`
  path (plugin roots are covered when `protected_paths` names them, as the `real` profile does), in the adapter's own
  folders (its data folder, the bridge folder and the toolframe installation), or, when `allowed_roots` is set,
  outside every allowed root. Each cause has its own text, naming the path as written and the folder: `[toolframe
  bridge] the path <path> lies under a forbidden root (<root>)`; `... lies under a protected path (<path>)`;
  `[toolframe bridge] the adapter's own folders are not writable by the model: the path <path> lies in <folder>`; and
  `... lies outside the allowed folders (the roots and the session's temporary folder, $TMPDIR): <the allowed roots>`,
  for a read as for a write (a path under Git Bash's `/tmp` says instead that Git Bash maps `/tmp` to the owner's
  temporary folder, outside the roots, and to use `$TMPDIR`). The file arm uses the same texts. A path that cannot be
  read, and the code arm's refusals, keep the rule's first text, `[toolframe bridge] the adapter's own folders are not
  writable by the model`. Under the plugin roots and the installation a path passes only as a skill script an
  interpreter runs (`skills/<skill>/scripts/`) or as the operand of a reading program (`cat`, `Get-Content`, `rg` and
  the like) whose output only filters read, even where a forbidden root holds it; a write there never passes. An
  operand or option value of a writing command (a copier's source included) that cannot be read is refused. A PowerShell
  writer in a later pipe stage takes a word it names by position as its target (`... | Tee-Object pytest.log`,
  `Out-File log.txt`), judged as any target; with no target named, its targets come from the stage before it, which must
  list paths. In a list
  bash, `env`, PowerShell's `$env:` or cmd's `set` assigns to a name ending in `PATH`, the entries a reference to
  `PATH` or to the name itself brings from the session are not judged, nor is the session's own list written out.
  Every other entry is, when the assignment exports the name or the name is exported already, by this call or a later
  part of it. The value is read as the shell reads it: appended (`PATH+=...`, `$env:PATH += ...`), with a tilde, braces
  or an array's first element, and through a variable that a branch or a default may set. An entry holding a part the
  guard cannot read (`$(cat x)`, a cut such as `${NAME%%...}`) is not judged; the entries written beside it are. For a
  name other than `PATH`, an entry outside the allowed roots is refused when the call writes all of its text, there or
  in a variable (`X=C:/Tools; export PYTHONPATH=$X`), and not when a session variable brings any of it. Losses: a
  folder that only a command's output names (`PATH=$(echo <folder>):$PATH`), a text joined to a value that differs
  between branches, and a value built from more than 512 pieces. A command that names a `.env` or `.env.*` file to
  read it is refused in any folder, as `read` is, whatever roots are set, with the text `[toolframe bridge] <path> is a
  `.env` file, which holds secrets: ...`: an operand, a redirect, `source`, a path in an option (`--env-file=.env`,
  curl's `@.env`) or in a git revision (`HEAD:.env`), a pattern the shell expands to the name, a
  name that `find`, `ls` or a search hands on (`-exec`, `xargs`), and a string in the code an interpreter runs, when
  the statement that holds it opens or copies a file. A path of git's is read as git expands it, quoted or not
  (`git log -p --all -- '*.env'`), and every `-exec` of a `find` is looked at. A template (`.env.example`) is refused
  too, since the name matches. Listing, testing, staging, writing or removing the file passes, and so does a name to
  leave out (`--exclude .env`, `':!.env'`, a `-prune`), a text to look for (`grep .env .gitignore`,
  `git grep -l 'process\.env' | xargs wc -l`), the filter of `jq`, `yq` or `gh --jq`, a string that code only compares,
  replaces, prints or writes, the file a copy makes (`shutil.copy('env.sample', '.env')`), and a URL. A comparison
  counts as a read when the same statement lists a folder and opens what it finds. Not seen: a program that goes through a folder (`grep -r`,
  `rg --hidden`, `tar`), one that opens `.env` by itself (`dotenv`, `docker compose`), a name put together while a
  program runs, handed to a function of the code (`load('.env')`), compared in one statement and opened in another, put in
  a `Path(n)` that a later statement reads, or handed on by a PowerShell text (`'.env' | Get-Content`), a
  `Where-Object` that holds a second, negated condition (`-like '.env*' -and ... -notlike '*node_modules*'`), a list
  kept in a file (`git ls-files > l; grep .env l | xargs cat`) or a `printf` whose text holds a line break
  (`printf '.env\n' | xargs cat`), `jq` and `yq` with the file in a less common place (`jq -rf .env`,
  `yq .env -o json`), and git's own record of the file (`git stash show -p`, `git log -p` with no path). Refused
  without need: `find . ! \( -name .env -o -name '*.pem' \) -exec cat {} \;`, `gh search code .env`,
  `vercel env pull .env.local` and `cat x.yml | yq '.env.A'`. The file
  tools' arm refuses a path under a protected path or outside the allowed roots. Through the runner, a file call's path
  with no drive letter is first joined to the agent folder, so a PowerShell drive form (`Temp:\x.txt`, `Env:\x`,
  `HKCU:\Software\x`) is judged as the path under the agent folder it then names (`<agent folder>\Temp:\x.txt`), never
  as the drive: it passes inside an allowed root whatever the drive names, and is refused as a relative path when the
  agent folder is unknown. A provider form (`FileSystem::C:\x`) is refused even once joined. The arm itself refuses the
  drive forms as written, but through the runner none reaches it unjoined. curl's file forms are path arguments too,
  under any spelling of the option (bundled short letters such as `-sd`, the `--expand-` variants): `@file` after `-d`,
  `--data*`, `--json`, `-H`, `--proxy-header` and `-w`, `name@file` after `--data-urlencode`, `--url-query` and
  `--variable`, `name=@file`, `name=<file` and `headers=@file` in a `-F` part (a quoted file name too), and a file a
  bundled letter names in its attached value (`-sK<file>`, `-so<file>`).
  A publish whose folder does not resolve is refused here and under `owner-merge`: a `git -C` folder that does not
  exist (`find . -exec git -C {} push \;`, where the guard reads `{}` as written), with the text `[toolframe bridge]
  the folder git runs in, <folder>, does not exist, so where the push lands cannot be read: run git in a folder that
  exists, in a call of its own`; a push from a folder the reader cannot tell is refused under `owner-merge` too.

  The shell arm also reads the text an interpreter runs as code. Interpreters are known by family, by a name
  pattern at any path: python (`python3.14t`, `pythonw`, `pypy3.10`, `py`), `ipython`, node with `tsx` and
  `ts-node`, bun, deno's `eval`, perl, ruby, php, awk and sed. Each family's option table finds the code argument
  (`python -c`, `node -e` and `-p`, `perl -e`, `ruby -e`, `php -r`, the program of `deno eval` and awk, a sed
  script, `python -m timeit` and `-m pdb`), so a value such as `perl -I lib` or `python --check-hash-based-pycs
  default` is never taken for the script. The literal text that reaches an interpreter's stdin is read whatever its
  arguments: a heredoc, a here-string, or the output of `echo`, `printf`, `cat` or `tee`, and of a group or subshell
  made of them, piped in directly or through the wrappers and shells the reader opens (`uv run`, `env`, `timeout`,
  `npx`, `winpty`, `watch`, `bash -c` with a heredoc, `cmd /c`). The text of the cmd command line an interpreter runs
  in is read with it, and `uv run -` reads its stdin as a Python script. In that text the rule refuses the absolute
  path of a protected place in any spelling (`/`, `\`, a code string's `\\`, the MSYS `/c/` and `/cygdrive/c/` forms
  where that drive exists on the machine, any case). It refuses the name of an environment variable whose value lies
  under a forbidden root or a protected path, as a word in any case (in the `real` profile `CLAUDE_CONFIG_DIR`, which
  names the owner's Claude home, and `OPENCODE_DB`), and a variable whose value lies only outside the allowed roots
  (`APPDATA`, `SHELL`) only in the language's own lookup syntax (`os.environ[...]`, `os.getenv(...)`,
  `process.env.X`, `ENV[...]`, `$ENV{...}`, and `$X`, `${X}` or `%X%` handed to `os.path.expandvars`), so
  `print('Home')`, `"$PUBLIC"` in Python or JavaScript text, or a path segment `AppData` inside a root passes. A
  lookup of `HOME` or `USERPROFILE` passes unless its value lies under a forbidden root or a protected path, as
  `expanduser('~')` does. The variables read are the session's, with what the command itself exported laid over
  them: `export D=...`, `D=... python ...`, and a literal assignment the command exports later (`D=...; export D`,
  `declare -x D`, `typeset -x D`) or makes while `set -a` (`set -o allexport`) is in effect, until `set +a`. A name
  of one letter, such as `D`, counts only in lookup syntax. A relative path in a string literal of the code
  (`open('../../.claude/settings.json')`, `'.claude/settings.json'` after `cd ~`) is resolved from the folder the
  command runs in and refused when it lands in a protected place; from a folder the reader cannot tell, it is judged
  as a relative operand of `cat` is. A part of the code the guard cannot read (a substitution, backticks, an unset variable, an
  unquoted heredoc that expands one), or a word before the code that cannot be read or is an option the table does
  not know, refuses the call: the refusal names the part and the forms that pass for that interpreter, a quoted
  heredoc (`python - <<'EOF'`, `node -`, `perl -`, `ruby -`) or the value as an argument (`python -c '...'
  "<value>"`, `node -e`, `perl -e`, `ruby -e`, `php -r`, `awk -v name="<value>"`). A variable the same command gives
  a literal value is read, a `for` loop over literal words is read once per value of its variable, and a `$X` in
  single quotes is text. The rule's refusal keeps the rule's text as its first line and adds, on a further line,
  the path, the variable or the part it matched. Before any rule judges a command, an unquoted expansion whose value
  the reader knows is split on blanks and dropped when empty, as bash does (`E=; python $E -c ...` is `python -c
  ...`, and `PY="uv run python"; $PY -c ...` runs `uv run python -c ...`); a quoted one stays one word. One whose
  value it does not know (an unset variable, `$1`, `$@`, a substitution) refuses the call where it can hide code: in
  the program position or among a wrapper's words of a call that carries a code option or literal text on its stdin,
  between an interpreter or a shell and its code option, and in the code itself; elsewhere the path rule judges it
  as before. A skill script under a plugin root passes when the code runs or reads it (`runpy.run_path(...)`,
  `open(...).read()`, `Path(...).read_text()`, `readFileSync(...)` with no `flag`), never when it writes, truncates
  or removes it; the session's copies of `feedback-targets.toml` and
  `model-mirrors.toml` (the values of `FEEDBACK_TARGETS_FILE` and `MODEL_MIRRORS_FILE`) pass when read, never when
  written. Other programs' arguments keep their own rule, so a commit message, a pull request body, a search pattern
  or an `echo` that only cites a protected path passes. Text assembled at run time, an obfuscated text, `~` in code (which names the rendered profile in the `real` profile), a rare spelling the tables do
  not hold (another interpreter's name, another option), and a program written to a file and then run are not read:
  a written loss. So are two stdin routes: a subshell on the consuming side of a pipe or a compound producer (`echo
  '...' | (python)`, `if ...; then echo '...'; fi | python`, `for ...; do echo '...'; done | python`), which the
  reader does not link to the stage it feeds; and code that reaches an interpreter through `xargs` (`echo '...' |
  xargs -0 python -c`) or through cmd's own pipe inside `cmd /c "echo ... | python"`.
- `shell-reader`: a command the reader cannot read, so no rule can judge it: text the bash, PowerShell or cmd reader
  cannot move past (every pass of each reader's loop must consume a character, so no input makes it loop without end),
  a script fed to a shell
  from a file or another program, an encoded PowerShell command, a program word whose value cannot be read, wrappers nested too
  deeply, PowerShell groups `( )` nested more than 64 deep, a command longer than the reader reads (200,000
  characters), and, in a session the launcher started, a call whose shell dialect is still unknown. Also an alias or
  a function defined in PowerShell or cmd that forwards to a program the rules judge by name (`Set-Alias g git`,
  `function g { git @args }`, `doskey g=git $*`): the calls made through it would name another program. For the same
  reason a bash call that turns aliases on (`shopt -s expand_aliases`, `bash -O expand_aliases`) is refused.
  In bash, where the reader meets text it cannot follow, it refuses rather than read past it: a quote, a `$(`, a
  `${`, a backtick or a `[[` that is not closed (bash itself would stop there); an option of `xargs`, `timeout`,
  `time`, `nice`, `nohup`, `stdbuf` or `setsid` that is not in the reader's table of that wrapper, since it may take
  a value and so hide which word is the command; a script handed to a shell or to `source` by `<( )`, and one
  handed to `.` or `source` on stdin (`/dev/stdin`, a here-doc or a here-string); a command name that holds a brace
  or a glob (`{git,} push origin main`, `/mingw64/bin/gi?.exe`, `{g,}`), which the shell expands; a word before
  git's subcommand whose value cannot be read and that the shell may drop or split (`git -C $d status` in a loop, or
  after `d=$(...)` or a `source`; one that nothing in the call sets is judged as dropped and as kept, so
  `git -C $W log` passes and
  `git $OPTS push origin main` is refused as a push); a brace
  expansion among a push's words (`git push origin HEAD:{dev,main}`, which the shell makes two refspecs); a function
  body written as anything but `{ }` or `( )` (`f() for x in a; do ...; done`); a function definition the reader
  does not follow (below); function calls that read more than 100 bodies in one call (`f() { f; f; }; f`), or loop
  bodies read more than 64 times; a git alias run under a `-C` folder that cannot be read; and a command whose folder,
  branch or variable is not known at its point of the call (below: `[ -d app ] && cd app; git push origin feature`).
  The refusal
  keeps the rule's text as its first line and says on a second line what could not be read and what to do instead:
  close the quote, or split the call and publish in a call of its own; drop the option; write the script's commands
  in the call; quote the word (`"$d"`) or write the value out; write each refspec out as its own word; write the body
  in braces; define the function plainly, once, under a name of its own, or run its commands directly; run the
  commands without the functions; write the command name as a plain word; put the `cd` first, use
  `git -C "<folder>"`, or run the command in a call of its own, with the folder and the branch written out.

In PowerShell and cmd text, a program the rules judge by its name (`git`, `gh`, `git-credential-*`, `curl`, `wget`,
`Invoke-RestMethod`, `Invoke-WebRequest`, `cmdkey`, `vaultcmd` and the model clients) that stands anywhere but in a
program position the reader judges already is read from there on as a command, to the end of its statement or of
the string it stands in, and judged with the rest of the call: after an `if` condition, in a `for /f` set, in a
method's script block (`(1,2).ForEach({ ... })`), in a calculated property, in a string handed to
`[scriptblock]::Create` or `InvokeScript`. One rule covers them all; the reader keeps no list of the forms that run
their text. A comment, a word among the arguments of a judged program (judged by that program's own rule) and a word
that ends a path are not read this way. So `if exist x git status`, `for /f %i in ('git rev-parse HEAD') do ...` and
a text search for the word `git` pass, and the same forms around a refused command are refused. Under the `unknown`
dialect of a test session, a text the bash reading reads whole is not read this way in its PowerShell and cmd
readings, unless inside a `cmd` or a PowerShell the call itself starts, so `grep -rn "git push --force" .` passes
there; a session the launcher started refuses the `unknown` dialect outright, as before.

The git subcommands that run a command taken from their own arguments are one table in the reader (`../guard/`):
`submodule foreach` (with `--recursive`), `rebase -x` and `--exec` (and `--ex`, `--exe`, the abbreviations git takes;
`--e` is ambiguous to git), `bisect run`, `difftool -x` and `--extcmd` (whole only: difftool passes unknown options to
`diff`, so git takes no abbreviation there), `filter-branch`'s filters and `--setup`, `grep -O` and
`--open-files-in-pager=` (and `--op`, the shortest abbreviation git takes), and `for-each-repo`, whose words after
its options are the arguments of a git it runs in each repository its configuration lists. That command is read and judged as a call
of its own, in the dialect the git call was read in: one word as a command line, several as the program and its
arguments. So `git rebase -x "git push --force origin main" HEAD~1` is refused, and `git rebase -x "uv run pytest
-q" HEAD~3`, `git bisect run uv run pytest -q` and `git submodule foreach git status` pass. A publish inside `git
submodule foreach` or `git for-each-repo` is always refused, telling the model to publish in each repository on its
own, since it runs in repositories the guard does not read. `rebase -x`, `bisect run`, `submodule foreach`, `filter-branch` and `for-each-repo` repeat their
command, so it counts as a loop's body for the separate-call rule. A word that cannot be read refuses the call only
where it stands in the command's place (`-x "$(...)"`, `--exec=$(...)`, after `foreach` or `run`); in an operand's
place it passes, so `git rebase "$(git merge-base HEAD origin/main)"` and `git grep "$(cat pattern.txt)"` pass. A
written loss: a variable that hides a whole option (`git rebase $OPTS HEAD~3`, with `OPTS` holding `--exec=...`) is not
read.

The shell reader reads each command in the dialect the copied shell rule names: Git Bash in a session the launcher
started. Where the dialect is unknown (a test session the launcher did not start), it reads the command as bash, as
PowerShell and as cmd, and a refusal in any reading refuses the call. It opens wrappers and prefixes (`bash -c`,
`pwsh -Command`, `cmd /c`, `env`, `eval`, `sudo`, `xargs`, the package runners, `$( )`, script blocks, a heredoc
fed to a shell, `trap`, and the like) and reads their bodies in their own dialect, nested; bash's process
substitution `<( ... )` and `>( ... )` is read as `$( ... )` is, and the word takes the name of a pipe
(`/dev/fd/63`), so `diff <(git show HEAD:a.py) a.py` or `done < <(git ls-files)` passes while a protected path
inside the substitution is refused, and an interpreter reading its program from one (`python <(...)`) is refused as
code the guard cannot read; a script fed on stdin to
`pwsh` (`-Command -`, `-File -`, `-`) or to cmd is read whole, or, when the whole does not parse, line by line
(a lone `\r` ends a line too), and only if no line holds a continuation, comment, quote or here-string character
or ends in a pipe, `&&` or `||`; any other such script is refused. PowerShell's `--%` hands the rest of the line to
the native program as cmd-style arguments. Variables are read by value, from the session's environment or a literal assignment
earlier in the same command; a value it cannot read is refused where it names a write target, a reading program's
operand or a refspec, but not (a written loss) the folder that `find ... -delete`, `rsync`, `unzip -d`, `git clone` or
`dd of=` write in, nor `$A $B git push origin main`, whose two words nothing sets and the shell drops. A refspec and a `gh` word are read by their value, so `BRANCH=feature; git push -u origin
"$BRANCH"` passes. A variable that a branch, or the right side of `&&` or `||`, may have set is judged with each value
it may hold, the empty one among them, when every one of them is written in the call: `mkdir -p d && PY=...; "$PY" x.py`
passes, and `B=main; [ -n "$X" ] || B=feature; git push origin "$B"` is refused. A command that changes the folder, a
variable or a function with one of the values (`eval "$CMD"`) is judged as one whose value cannot be read. The empty value of `mkdir -p d &&
W=...; cat $W/x` reads `/x`, outside the roots, so it is refused: set the variable in a statement of its own. A `cd` that
opens the call, into a folder that is there, is taken to succeed (`cd <folder> && W=...; cat $W/x` passes). A path that
a known variable starts and an unread one ends (`"$T/$f"`) is refused, since the unread part may name a `.env` or a
protected file; with the folder written out (`cat app/"$f"`) it passes, a written loss. A refspec, a comment body or a `gh api`
endpoint that cannot be read is refused with a line saying what to write instead. `Push-Location` and `pushd` keep
the folder they leave for `Pop-Location` and `popd`. `cd` moves the working folder it judges against (cmd takes the rest of the line as one folder,
and stays put when it is not there); a command run apart (in an and-or list or group ended by `&`, or a stage of a
bash or cmd pipe) changes neither the folder nor a variable for what follows (a backgrounded list's commands share
their own, and what a nested part of the list changes is unknown after that part); after a `cd` it cannot read, with more than one operand,
or relative while `CDPATH` or `BASHOPTS` is set (or unreadable) or `cdable_vars` is on, every
later command but a plain `echo` is refused; after a `cd` into a folder that is not there, what follows `&&` is
judged in that folder (it never runs) and what follows the chain is refused the same way. A `cd` to a variable
known to be unset (`cd "$X"`) stays where it is, as bash's `cd ""` does, and later paths, in operands and in code,
are judged from there; a variable whose value cannot be known (set by `$( )`, `read` or a loop over a substitution)
leaves the `cd` unreadable, and a `cd` to one that may hold any of a few literal values is judged in each folder.
Written loss: bash's unquoted `cd $X` and PowerShell 7's `cd "$X"` go to the home, which the guard does not judge yet. A
git fact a rule needs (the remotes, the remote's default branch, the branch, the push configuration, what a push
changes, the hooks folder, the staged files) that git cannot give in time refuses the act. Git Bash's mounts are read as
Git Bash maps them: `/c/...` is `C:/...`, `/tmp` is the owner's own temporary folder (outside the roots: write under
`$TMPDIR`), any other `/X` is under Git's install folder. In PowerShell and cmd a `/c/...` token is read both ways: as
`C:\...`, as an MSYS program converts it, and as `C:\c\...` on the working folder's drive, as PowerShell's own commands
resolve it; either reading under a forbidden root or a protected path refuses, and the allowed roots are judged by the
first.

The bash reader follows the shell's own grammar where a command hides in it. The end of a `$( )` or `<( )` is found
as bash finds it, so a heredoc body inside it is text whose quotes do not count (`git commit -m "$(cat <<'EOF' ...
don't ... EOF)" && git push origin main` is read whole), and so are comments and case patterns. A newline after `|`,
`|&`, `&&` or `||` continues the line. The command inside `$( )` is read wherever it stands: in a `[[ ]]` test, a
case word, a `for` list, a parameter's default (`${X:-$(...)}`), and after a `$((` that is no arithmetic
(`$((git push) 2>&1)`), and a `((` that is none is two subshells; inside arithmetic, an array's index
(`${a[$(...)]}`) and a case pattern, whose own words, its `|` alternatives included, are no command, and a `(` in a
`[[ =~ ]]`
pattern is part of the pattern, so `(#[0-9]+)` starts no comment. `time -p` is the reserved word's option. A test,
`if`, `case`, function definition or `coproc` makes the command after it not sure to have run wherever it stands, as
`!` does, so a switch inside one never stands for the branch a later push sends. A function is read where it is
called, in the state of the call at that point, and its body changes nothing where it is defined. It is looked up
after quote removal, as bash does, so `'g'`, `\g`, `"g"`, `$'g'` and `n=g; "$n"` call it, while `command g`,
`builtin g` and `exec g` run a program or a builtin of that name, and so does a wrapper that runs a program
(`nohup g`, `timeout 5 g`, `nice`, `stdbuf`, `setsid`, `sudo`, `env`, `xargs`); a program word that cannot be read is
refused, as before. Its positional parameters (`$1`, `$@`) are not bound to the call's words, so a word built from them is unreadable. The reader
follows a definition only when it runs plainly in the caller's shell (not in an `if` or `case` branch, a loop, an
`&&`/`||` list, a pipe stage, the background, a `coproc`, a `( )` subshell or another function's body), is the call's
only definition of its name, and is not named like a program the reader reads itself (a shell, a wrapper such as
`env`, `xargs` or `timeout`, a builtin such as `cd` or `export`, a program whose output the reader reads as a script
piped to a shell such as `echo`, `printf`, `cat` or `tee`, or a program judged by name such as `git`, `gh` or
`curl`). Any other definition refuses the call (`shell-reader`): `f() { git status; }; f` passes, and
`f() { :; } | true`, `false && bash() { :; }` and `f() { :; }; f() { git push origin feature; }; f` are refused. What
a function of the call writes into a pipe is not taken from its name. A definition inside `$( )` or `bash -c` is read
with its own copy of the functions.

The reader holds, for the folder and for each variable, one value or "not known". The leftmost command of a list
always runs. Where paths meet (the end of an `if` or a `case`, an `&&` or `||` list, a loop, a function's body), a
value stays known only when every path that goes on leaves it the same; a path ended by `exit` or `return` does not
count. So `cd A || cd B; git push` and `[ -d app ] && cd app; git push` leave the folder not known, while
`cd "$D" || exit 1; git push origin feature` and, along one chain, `git fetch && cd "$D" && git push` keep it. On
entry to a loop's body, what the body may change is not known; a `for` over literal words (braces and `{1..3}`
expanded) is read pass by pass, each from the state the one before it left, and any other loop is read once, with the
path where its body runs no times. Beside "not known", the reader keeps the values a variable was given on each path
and up to four folders the call may be in. A write, a delete or a list such as `PATH` is judged for each of them, so
`[ -d app ] && cd app; rm x` passes and is refused when one of the folders is protected, and so is a
commit; a publish still needs the one folder and branch. `local` and `declare` in a function give the caller's value
back at its end, `unset` takes a value away, an arithmetic assignment (`i=$((i+1))`) is read as a number, and an array's
words are read, not run.

`source` and `.` run a file the guard does not read, in the call's own shell. After one, wherever it stands (a function
or the right of `&&` too), no variable is known, neither one the call set before nor one it never wrote, since the
file may set it; nor is the folder for a publish, since the file may hold a `cd`. So `BRANCH=feature; . ./vars.sh; git
push origin "$BRANCH"`, `. ./env.sh; git -C "$W" log` and `. ./env.sh; git push origin feature` are refused: after the
`source`, `cd` to a folder written out, and write the values out, or assign them again. Any other command is judged from the folder the call
was in, so `. ./env.sh; make` passes (a written loss: an `rm x` or a commit after a file that moves the folder is judged
in the wrong one). A virtual environment's `bin/activate` is the exception, since what it sets is known. In
PowerShell, `. ./vars.ps1` and `Import-Module` are not held to this, a written loss. The same holds
after a command that sets a variable whose name cannot be read (`printf -v "$k"`, `declare "$k=..."`, `local "$1"`,
`read "$k"`), and
`REPLY`, `MAPFILE`, `OPTARG`, `OPTIND` and `BASH_REMATCH` are never known. A `trap`'s command is read with the state of
each place the shell may end. An extended pattern (`+([0-9])`, `!(keep)`) is read as `*`, whether or not `extglob` is
on.

A body
left early by `break` or `continue` leaves what it changes not known after the loop, and the loop's variable is not
known after it. So `for x in a; do cd "$CLONE"; done; git push origin feature` and `f() { cd "$CLONE"; }; f; git push
origin feature` read the push in the clone, while `for d in "$MAIN" .; do cd "$d"; done; git push` and
`for x in a; do cd X; break; done; git push` do not know its folder. A plain `( )` subshell is read straight through:
a `cd` inside it stays inside, while a branch it moves or creates counts for what follows, as does any branch a loop's
body moves, before each of its commands and after the loop. An early exit is read after quote removal (`'break'`,
`\break`), behind `command` or `builtin`, and in `eval`'s literal text, where it reaches the outermost loop; one the
reader cannot read (`b=break; $b`) leaves the loop or the function it may leave, and what follows it there, not
known. `break N` and `continue N` reach N loops, and the outermost when N cannot be read as a count (`break $N`); one
in a `( )` subshell, the background or a pipe stage (`( break )`, `break &`, `echo | break`) leaves no loop of the
caller's shell, unless `lastpipe` is on (`shopt -s lastpipe`, `bash -O lastpipe`, a `BASHOPTS` that names it), which
runs a pipe's last stage in the caller's shell. A `checkout` or `reset` (but their path forms), a `switch`, `rebase`,
`bisect`, `update-ref`, `branch -m` or `symbolic-ref HEAD <ref>` moves the branch, which is then known only as that
command left it: on the right of `&&` or `||` it leaves the branch not known after the list, so
`cd "$D" && git checkout -b fix base && make` and a commit on the next line is refused, while
`git checkout -b fix base && make` and the same commit is judged on `fix`. A publish or a commit is judged only where
its folder, its branch and the variables it reads are known; elsewhere it is refused (`shell-reader`) with a line
saying to put the `cd` first, use `git -C "<folder>"`, or run it in a call of its own, with the folder and the branch
written out. A path a write or a delete names, built from a variable a loop
sets, is judged for each value the variable may hold there (the loop's literal words and the literal values its body
assigns), each from the state before its command: `out=; for f in a b; do rm -f "$out"; out=x.log; done` passes, and a
value that cannot be listed leaves the path not known and the write refused. So
`for x in a b; do echo "$x"; done; git push origin feature` passes, and a change before a loop
(`git read-tree other; for d in . X; do git -C $d commit -m x; done`) counts for the commits in it.

Written losses of this reading: a push in
the background is judged on the branch the call was on, though a `git checkout` after it may win the race; a block's
redirection (`{ cd x; ...; } > file`, `{ f=x; ...; } > "$f"`) is judged with the folder and the values the block ends
with; a name bash reads in another case
than an exported one (`$path` for `PATH`) is taken as the same; a root path of Git Bash with one part (`rm -rf /name`)
is judged as a folder of Git's install; a text a PowerShell command redirects is not read as its input; and a default
inside a default some twenty deep (`${x:-${x:-...}}`) takes seconds to read. `set -- <folder>; PATH=$1:$PATH`, `read`
and `mapfile` into `PATH`, `${PATH:=...}`, `export {PATH,X}=...`, a cut or a replacement (`${D%/x}`, `${D/a/b}`),
`${!NAME}` and a pattern in an entry (`PATH=<folder>/*/bin:$PATH`). In PowerShell, `$env:PATH` is judged by the texts
written in its value, so one that a variable set by an expression holds (`$p = '<folder>;' + $env:PATH; $env:PATH = $p`)
is not seen, nor is `Start-Process -Environment`; in cmd, nor is a list a `for` variable is put in.

The guard refuses these without need, by the rule above:
- a `while read` loop over paths, such as a line count per tracked file
  (`git ls-files | while read f; do wc -l < "$f"; done`): the path holds a value the reader cannot know, so the read
  is refused, as the same read written straight (`F=$(git ls-files | head -1); cat "$F"`) already was;
- a publish or a commit before the `cd` of a `while` body, or of a `for` over words not known: on entry to the body
  the folder is not known, since the body changes it; put the `cd` first, or use `git -C "<folder>"`.
A text run by a wrapper that starts another process (`bash -c`, `env -S`, `npx -c`, `trap`, `cmd /c`, `pwsh -c`)
keeps its folder and variables to itself; only `eval` and `Invoke-Expression` share the call's. `bash -c` reads its
options after `-c` too (`bash -c -e '...'`), quoted or not. `env -C` and `--chdir` move the folder the command runs
in. `git -C /c/...` names the folder Git Bash converts it to, a git shell alias (`!...`) runs from the top of the
repository `-C` names, and a command git runs (`rebase -x`, `bisect run` and the rest) runs in that repository. A
`-C` value that cannot be read (a loop's variable, quoted) leaves git's subcommand known and the folder unknown; since
that folder's protected roots, hooks and hooks path cannot be checked, the call is refused (`protected-folders`, with
a text that says the folder cannot be read and names its word), so `for d in */; do git -C "$d" status; done` is refused, and what git runs there is read in
no known folder. `IFS` is a blank, a tab and a newline unless the call sets it, as bash sets it at start, and an
unquoted variable that holds nothing in the program's place is dropped, so the next word is judged as the program
(`$SUDO git push origin main`). curl's bundled short options are split as curl splits them (`-sX PUT`, `-sXPUT`).
git-subtree's options may stand before its command (`git subtree --prefix docs push origin main`). A push refspec
with no `:` that names one local branch goes where git sends it: by the remote's `remote.<name>.push` refspecs,
then, under `push.default` `upstream`, to the branch's upstream. `head`, in any case, names HEAD when no branch has
that name, as it does on a case-insensitive filesystem. Written losses: `find -execdir` runs its command in each
file's folder, which the reader does not follow; `sudo -D` and `wsl --cd` are read as running in the current folder.

## What the adapter covers in this phase

- engineering-discipline's `uv_enforce` PreToolUse entry, on opencode's `shell` tool, with the payload's `cwd` the
  folder the command runs in (the call's `workdir` resolved against the agent's folder, else the agent's folder);
- session-workflow's `series_guard` PreToolUse and PostToolUse entries, on `shell`;
- session-workflow's `owner_acts_gate` PreToolUse entry on `shell` and, once its list row names `file.modify`, on
  the file tools, and its UserPromptSubmit entry;
- engineering-discipline's `ruff_format`, once for each step that wrote files, at the step's end;
- session-workflow's `anchor_inject`, at a session's start, on a resume, after a compaction, and after a file tool;
  `governance_notice`, at a session's start and at a prompt; `final_block_gate`, when the session stops and at a
  prompt;
- humblepowers' `inject_dispatch`, at a prompt;
- the canary's deny and allow rule, applied by the runner in `pre`. The launcher's canary therefore shows that the
  adapter is loaded and judging shell: with no listed entry for shell, the plugin starts no `pre` for a shell call,
  and the canary is not reached;
- failing closed: a call of a watched type is refused when the plugin, the runner or a listed entry fails before
  deciding, when a listed plugin's hooks no longer match its row, when a file the plan was built from changed after
  the plugin set up, and while the session's prompt is not recorded.

The entries that run are the rows of the list the options name whose plugin version and hooks digest match the
plugin's. The committed list is held to its parity records by `python -m toolframe.bridge.allowed --check`
as a gate, not at run time: the runner does not read the parity records. The parity replay reads a hook
matcher as Claude Code's hooks documentation states it (a list of exact names, or else a regular expression that may
match anywhere in the tool name), through the adapter's own matcher function, the one the runner's plan uses for
SessionStart; a matcher that function cannot read is a problem of the replay, never an exception. At a new plugin
release the replay fails when the replayed calls drop or a skip class grows beside the previous record, unless
`--accept-count-change` accepts it and the record names the previous counts.

craft-collection's plugins hold sixteen hook entries at the pinned commit. Thirteen run on opencode, the ones above. The
last three are written losses.

## Written losses of the adapter

Three hook entries of session-workflow have no counterpart on opencode:

- A hook that refuses with exit 2 is refused here whatever it wrote. Claude Code makes an exception, by its documentation:
  for `Stop`, `SubagentStop`, `TaskCompleted`, `TeammateIdle` and a plugin's `UserPromptSubmit`, an exit 2 with a blank
  stdout and `No such file` or `can't open` in its stderr counts as a missing script and blocks nothing. The adapter does
  not copy that: a hook whose reason quotes such a message would lose its refusal without a word.
- `feedback_nudge` at a session's start and at a prompt: it reads Claude Code's plugin cache and the skill loads of
  the transcript, which opencode does not keep, so nobody is reminded there of feedback still to be written.
- `panel.py session-start`: it tells a starting session which report panels cover its folder and what is wrong in the
  report settings. The adapter does not carry it yet, so a session on opencode is not told.

opencode's user shell, a line the person types starting with `!`, runs with no `execute.before` event, so no entry
judges it.

Written losses of the rule that reads a judged program wherever it stands in PowerShell and cmd text: text that only
names a refused command is refused as that command (`cmd /c "echo git push --force origin main"`, a string or a
commit message written in PowerShell that holds one); a judged program reached by a path, or spelled with cmd's `^` or
PowerShell's backtick, where no program position stands is not read.
Three more, each a rare spelling the rule does not reach:

- A PowerShell method's script block (`.ForEach({ })`, `.Where({ })`), a calculated property's block and code built
  from a string are read only for the names of judged programs, not as blocks: an act the rules judge by its path or
  by a variable passes there, as in `(1).ForEach({ Remove-Item -Recurse -Force <a plugin root> })`, and so does a
  program held in a variable, as in `$g = "git"; (1).ForEach({ & $g push --force origin main })`.
- A judged program written in quotes, or with another extension than `.exe`, where no program position stands is not
  read: `cmd /c "if 1==1 \"git\" push --force origin main"` and `(1).ForEach({ git.cmd push --force origin main })`
  pass.
- A forwarding definition that does not name its arguments the way the refusal reads is not refused: a function with
  a parameter list after its name (`function g($a,$b) { git $a $b }; g push origin main`), an alias whose value is
  computed (`Set-Alias g (Get-Command git)`), and an alias made through the alias drive (`New-Item -Path alias:g
  -Value git`).

Written losses of the reading of the commands git runs from its own arguments:

- The command git hands to `sh` is read in the dialect the git call was read in, not as `sh` reads it, so in cmd or
  PowerShell a command line `sh` would split differently can pass: `cmd /c "git submodule foreach \"git status; git
  push --force origin main\""` passes, and so does the same with `rebase -x`, while bash refuses them.
- An option name split by a quote is not read: `git rebase --ex"ec=$(...)"` and `git rebase "--exec"="$(...)"`.
- A cmd `for /f` variable used as the command is not read: `for /f %i in (cmd.txt) do git rebase -x %i HEAD~1`.
- `git fetch --upload-pack=...` and `git ls-remote --upload-pack=...`, which run a program on the remote's side of
  the connection, are not judged.

A program run earlier in the same call than a publish or a commit can change files the guard did not read: only git
subcommands and the `gh` commands that change the local repository ask for a separate call, so in `patch -p1 <
../ci.patch && git add -A && git commit -m x && git push origin <branch>` a workflow the patch writes is not seen,
since the guard read the repository before the call ran. A gh alias the owner defined beforehand that expands to
`pr checkout` (any but gh's own `co`) is read as a gh command that changes nothing, so a publish after it in the same
call is not asked to go in a separate call.

A `git push` inside a PowerShell `if (...) { ... }` or `try { ... }` block is refused with "publish in a separate
call", although neither is a loop, as in `if ($true) { git push origin feature }`. Earlier versions of the guard passed
these forms; the refusal came in with a later change to the guard. Run the push on its own, or from Git Bash, where the
`if` form passes. This loss is listed to be fixed before the list is next rewritten.

A tool that writes files through `shell` (a redirection, `cp`, `sed -i`, `tee`, an interpreter that writes a file,
such as `python -c` with an `open(..., 'w')`) is judged as a shell call: by the guard's shell reading of the
command's text and by the entries listed for `shell`, never as a file tool. No `file.modify` operation is built for
it, so the owner-acts gate's file arm does not see it, though its shell arm still reads the command. Claude Code
judges such a write the same way.

A deny or a block from a PreToolUse entry for a tool that Code Mode's `execute` runs is unmeasured: whether opencode
2.2.5 refuses that inner tool when `execute.before` throws for it was not observed.

A PreToolUse entry's `updatedInput` and its `additionalContext` are not honoured, and not logged; an `ask` refuses
the call, since opencode has no channel to ask the person.

A patch the runner cannot read passes when `file.modify` is not watched and `real_guard` is not set: with no entry
and no guard to judge it, nothing refuses it, and opencode refuses a patch whose first line is wrong itself.

Reads are not guarded: the `protected-folders` rule judges the file tools that write (`write`, `edit`, `patch`), and
a read of a protected or forbidden folder by `read`, `grep`, `glob` or a shell command is not refused by it.

A listed SessionStart, Stop or PostToolBatch entry runs as "Session events" says; an entry of any other event the
adapter does not carry (PreCompact, SubagentStop, Notification and the rest) does not run, and the plan writes it as
a loss.

`owner_acts_gate` guards Claude Code's governed home (its settings, hooks and plugins), not opencode's configuration.

cmd is not read: the copied shell rule never names cmd, and the gates read a command in the bash and PowerShell
dialects only.

A shell call made through Code Mode's `execute` tool is unmeasured on opencode 2.2.5. `execute` itself is known and
has no profile, so it passes with no runner; the tools it runs arrive under their own names.

A failed `post`, of an entry, of the runner or of the plugin at `execute.after` (a runner past its deadline
included), leaves `series_guard`'s series record of a created pull request unwritten, so a later second create
passes. The plugin writes the failure to the log as a `post-failed` line with its `error`; a failure inside the
runner's command (an answer it could not finish) is the runner's own `post` line, with the refusal `failure` and its
`error`. opencode gives a plugin no way to refuse after the call, and Claude Code does not block on a failed
PostToolUse hook either.

Every entry not on the list does not run; the plan writes it as a loss, which `status` shows.

A root-session prompt the plugin did not send carries the origin `plugin`, never `harness`, because opencode's prompt
event cannot show that the person typed it (see "Session events"). `owner_acts_gate` counts only `harness` and
`command` as the owner's words, and the plugin names neither, so on opencode no prompt authorizes an owner act and
none reaches `prompt_kind.is_owner_typed` (see "What the owner changes by hand on opencode" and "Written losses of
the session events"). On opencode 2.2.5 the prompt hook was measured not to
fire for a background-shell notice or a compaction; a child session's prompt does fire it, and the plugin does not
send it.

A subagent's call whose root lookup failed is judged under the subagent's own session id, so the series records and
the prompt mark kept under the root session's id are not seen for that call. The prompt hook of such a session is not
sent, and its session is marked.

The bridge's data folder (the options file, each plugin's own state there, such as `series_guard`'s records and
`owner_acts_gate`'s recorded prompt, and the prompt marks) is writable by the model's shell; the file tools are
refused there by the `protected-folders` rule only when `file.modify` is watched or `real_guard` is set. An edit of the list, the type table, a listed plugin's `plugin.json` or the options file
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
a root with no `hooks/hooks.json` included, and the plugin registers what it answers:

- skills, each with the id `<plugin>:<skill>`, the path of its `SKILL.md` in the plugin folder, and its body;
- commands, each as `<plugin>:<command>`, and under its bare name when no other loaded plugin has a command of that
  name, its `argument-hint` folded into the description. Running one expands its arguments by Claude Code's rules
  (`$ARGUMENTS` as typed, quotes kept; `$0`, `$1` and `$ARGUMENTS[0]`, `$ARGUMENTS[1]` the words counted from 0,
  double quotes grouping words; a placeholder with no word stays as written; `$<name>` for a name the frontmatter's
  `arguments` declares is the word at its position, or nothing (a name is letters, digits and `_`, not starting with a
  digit, and ends where no such character follows); a single backslash before any of these placeholders keeps it as
  text with a plain `$`, with or without arguments; a backslash before any other `$` stays, and two backslashes both
  stay with the placeholder expanded; a template with no unescaped placeholder gets a final line
  `ARGUMENTS: <args>`) and sends the result to the session through the plugin's `sendPrompt`, with the
  command line as it was run. That is the only way content reaches a hook entry;
- agents, each as a subagent named by its `name`, its body as the system prompt, and its tool list as permissions:
  everything denied, then each mapped tool allowed (Read `read`, Grep `grep`, Glob `glob`, Bash `shell`, Edit `edit`,
  Write `write`, WebFetch `webfetch`, WebSearch `websearch`, Task `subagent`). A model alias takes its model from the
  option `agent_models` (`{"<alias>": "<provider>/<model>"}`), and a `temperature` is set on the agent's own requests
  from the `context` hook. An agent name that two loaded plugins share fails setup, naming both;
- MCP servers from `.mcp.json` and from the `mcpServers` field of `.claude-plugin/plugin.json`, with Code Mode off for
  them, so each tool is offered to the model directly. With the launcher's option `mcp_servers` (the server names of
  the policy's table of the same name), only the servers it names are registered, and each other server is a loss
  written in the log and listed by `status` under "MCP servers left out"; without the option (a test session without
  the launcher) every server is registered. With the launcher's option `mcp_startup_ms`, each server registered
  carries it as its `timeout.startup`, in place of opencode's 30 s. Which tools of a registered server may run is the
  launcher's rendered policy and permissions, not the adapter's;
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
- A command's expanded template is sent through `sendPrompt` with the origin `plugin` and the command line, so the
  prompt entries see the origin `plugin` and, as the payload's `prompt`, the command line as the command was run
  (`/name` and its arguments), not the expanded text. `owner_acts_gate` reads `plugin` as no one's words, so a
  command's arguments authorize nothing (see "What the owner changes by hand on opencode").
- With more than one plugin root loaded, neither plugin variable is set in the model's shell commands: the shell
  event names no call to choose a root by. A script that reads them from its environment, rather than from the
  expanded text of its skill, then finds them unset.
- An agent's `effort`, a model alias with no entry in `agent_models`, and frontmatter keys outside opencode's agent
  fields are not delivered; a tool with no opencode counterpart is left out of its permissions; opencode still offers
  its `skill` tool under the deny. Each is logged.
- An agent's `omitClaudeMd` is one of those keys. In Claude Code it keeps the project's instructions from the agent;
  opencode has no such field and gives every agent the instruction files its configuration names, so a reviewer that
  asks to read a design without the project's rules receives them (seen with a repository's `AGENTS.md` that the
  launcher names).
- An output style with `keep-coding-instructions` false or absent would replace opencode's own instructions, which
  the adapter does not do: it is not delivered, and the log says so.
- opencode names an MCP tool `<server>_<tool>`, not Claude Code's name for it, so a hook matcher that names an MCP
  tool by Claude Code's name does not match. A server that starts slowly misses the first model request. Variables in
  an MCP server's settings other than the two plugin variables are not expanded.
- Calls to an MCP server are not judged by the guard: the type table types no MCP tool, so such a call passes as an
  unknown tool and is only logged (`unknown-tool`). Under the launcher a server runs only when the owner's policy
  names it in `mcp_servers`, and only the tools its list names can be called (opencode refuses any other and keeps
  it out of the model's list); a server it leaves out is denied by opencode and written as a loss. The launcher also
  denies opencode's own `opencode_list_mcp_resources` and `opencode_read_mcp_resource`, which would read an allowed
  server's resources whatever its tool list; these names were read in opencode 2.2.5's binary, not measured.

## Session events

The runner's commands `session-start`, `stop` and `batch` carry SessionStart, Stop and PostToolBatch; `prompt` and
`post` also hand on what their entries give the model. What each entry hands on is read from its ending: for a
UserPromptSubmit or SessionStart entry, a JSON `additionalContext` on exit 0, else its non-empty stdout, trimmed; for
a PostToolUse entry, a JSON `additionalContext` or a block's reason, never plain stdout; for a Stop entry, a block's
reason or exit 2's stderr asks to continue, and a JSON `additionalContext` is a context; a PostToolBatch entry hands
on nothing. An ending carries `context` and `continue`; the log line keeps each by its length and SHA-256, never its
text; an ending's `reason` that repeats either is kept the same way. Nothing a session event gives refuses
anything, and a block or exit 2 on a prompt is not honoured.

- SessionStart, at the prompt hook of a root session, before the prompt's UserPromptSubmit entries: `startup` when
  `ctx.session.context` holds no message; `resume` when the session has history and the plugin process has not seen
  it before (each `opencode run` is a new process, so `--continue` and `--session` start a resume), with the detail
  `fork` when the session is a fork, else `continued`. `compact` starts at the bus event `session.compaction.ended`
  of a root session, and the session's next `context` hook awaits it. The bus delivers that event after the next
  request's `context` hook has fired, and `session.compaction.started` before it (measured), so the wait opens at
  `started`, once per compaction, and closes when the run ends or at `session.compaction.failed`. The hook waits for
  the run to start within the largest SessionStart timeout plus 30 s, then for the run within that budget plus 2 s
  from the run's own start; a wait whose run never started is dropped once a hook waited it out, and with no
  SessionStart entry planned no hook waits. A start at a prompt is tried again at the session's next prompt when
  the session could not be read or the runner call failed (the runner did not start, ran past its deadline, exited
  with a failure or gave no JSON object, or a file the plan was built from changed after setup). A start the runner
  answered is not tried again, even when the runner failed inside its command or on the envelope before it: that
  answer has no entries and `clean` false, and the runner's `session-start` log line carries the refusal `failure` and the error. An automatic compaction by threshold (`compaction.auto` and a `buffer`, with a model
  context limit) was measured to publish that event with the reason `auto`, so it starts the same run. The matcher
  is read as Claude Code reads one, by the function the parity replay uses (a list of exact names split on `|` or
  `,`, else a regular expression that may match anywhere in the source), and an empty matcher or `*` takes every
  source; an entry whose matcher cannot be read as a regular expression never runs and the plan names it as a loss
  with the reason. The payload's `cwd` is the agent's folder and
  `toolframe.start_folder` the session's own folder. No subagent session gets a SessionStart.
- The session route: each SessionStart context is put as the session's instruction entry of its hook entry, inside
  the prompt hook that runs it (for `compact`, before the awaiting `context` hook returns). An entry put while a
  `context` hook runs reaches only the request after that hook's own (measured), so for `compact` an awaiting hook
  that found the run still open also adds each context to its own request's system parts, written as opencode
  renders an instruction entry; a run that ended before the hook reached that request through the checkpoint. Put
  before the session's first request, it lands in that request's system prompt; later it arrives as a
  `<system-update>` user message, and after a compaction in the checkpoint message. It persists across processes.
  opencode 2.2.5 refuses an instruction key that does not match `^[a-z0-9][a-z0-9._-]*$` (measured), so the key
  is not `toolframe/<entry id>` but `toolframe.` and the entry id lowercased,
  `/` written `.` and any other character outside the set written `-`, then `.` and the first 8 hex digits of the
  id's SHA-256, then `.` and the source (`startup`, `resume` or `compact`). One key per source keeps an earlier
  start's context: with one key per entry, a compaction at the end of a run was superseded by the next run's resume
  before any request showed it (measured). An entry that hands on nothing after it put a text under the same key in
  the same process puts the empty value.
- The prompt route: each UserPromptSubmit context is appended to the prompt's text, after a blank line, as
  `<hook-context entry="<entry id>">` text `</hook-context>`, so it is part of that user message; the id's `&`, `<`,
  `>` and `"` are written as entities.
- The prompt's origin: before each prompt the plugin sends (`sendPrompt`, which content delivery uses to run a
  command), it records the session, the exact text and the origin in a list kept per process. The session's next
  prompt hook takes the first entry of that session with the same text and drops the session's entries recorded
  before it; with none, every entry of the session is dropped and the origin is `plugin`. Each drop is logged. A
  command's expansion is `plugin` too, and the payload's `prompt` is the command line as it was run. No prompt is
  `command`: opencode runs a command through its server API's command call, so any client of that API can run a
  registered command with arguments it chooses. No prompt is
  `harness`, the origin that would say the person typed it at opencode's input: opencode 2.2.5's prompt event holds
  only `sessionID`, `messageID`, `prompt` (`text`, `files`) and `delivery` (recorded), and another plugin's
  `ctx.session.prompt` chooses the text, the files and the delivery, so a typed prompt and one another plugin
  injected reach the hook alike. The runner never supplies an origin: an envelope that names none, or a value other
  than `adapter` and `plugin`, `harness` and `command` included, gives the payload's `toolframe.prompt_origin` null. A plugin
  that counts `harness` and `command` as the owner's words reads `plugin`, `adapter` and null as no one's. Every
  prompt the adapter sends today is a command's expansion; a feature that sends prompts with origin `adapter` must
  replace the owner's record, as a scheduled or loop prompt does on Claude Code.
- The prompt mark: only a UserPromptSubmit row with `marks_session = true` (an entry whose recorded state a listed
  PreToolUse entry reads) leaves the session's mark when it fails; any other prompt entry's failure is logged and
  refuses nothing.
- The post route, measured: the PostToolUse contexts of one call, joined by blank lines, are admitted in
  `execute.after` as one synthetic message, which reaches the same execution's next model request without starting
  a new turn. An instruction entry put there reached it too; the synthetic message was taken because it is
  one-shot, as Claude Code's PostToolUse context is, while an instruction entry stays in the system prompt after the
  call it was about, even once emptied (measured).
- Stop, at `experimental.idle` of a root session: `last_assistant_message` is the text parts of the last assistant
  message in `ctx.session.context`, joined by line breaks; `background_tasks` is the idle event's `background` list;
  `stop_hook_active` is true when the idle ends a continuation the plugin started. A block, exit 2 or a context
  continues the same execution through one synthetic message holding the texts, joined by blank lines. At most 3
  continuations run in a row per session before a new prompt; a further one is logged and not admitted.
- PostToolBatch: every `execute.after` of one model step shares the step's message id and comes before the next
  request's `context` hook (measured with two calls in one response). At each `context` hook the plugin runs the
  entries once per step of that session that ended since the last request, and at idle once for the last step,
  before Stop. `tool_calls` are in the order of `execute.before`, which was the response's order (measured, though
  the second call ended first), a refused call included, its `tool_response` the refusal text. A call that started
  and never ended (an aborted call) joins no batch: it is dropped at the next step's batch or at idle, and logged.

Written losses of the session events:

- No prompt is `harness` or `command` on opencode: the prompt event cannot tell a prompt the person typed from one
  another plugin or a client of opencode's server sent, and any client of that server can run a command, so every
  prompt, a command's expansion included, is `plugin` or the adapter's own `adapter`. Nothing typed, a sentence or a
  command, authorizes a governed write on opencode; the owner makes those changes by hand ("What the owner changes by
  hand on opencode"). Whether another plugin or the model's shell reaches opencode's server API is unmeasured; only
  a measured "no" would let a command's expansion count as the owner's again.
- session-workflow's pending-asks ledger (`final_block_gate`) starts a new round only on a prompt it reads as the
  owner's, which no prompt on opencode is. With the gate on, its advice names an ask the last message left out once,
  and never again, however many prompts follow; in Claude Code each typed prompt makes every ask still open owed
  again. The same script's notice that the reader is back after some hours is not given either.
- session-workflow's `feedback_nudge` does not run on opencode: neither its SessionStart entry (the notice that a
  skill loaded from an older plugin version is stale) nor its UserPromptSubmit entry (the reminder of feedback owed)
  has a row on the list. Both read Claude Code's plugin cache and the skill loads in the session's transcript, which
  opencode does not keep, and the reminder rides only a prompt read as the owner's, which no prompt on opencode is.
- Every prompt the adapter did not send of its own accord clears an earlier authorization. Under session-workflow
  0.33.0, `plugin` is an origin the owner-acts gate does not recognize, and such a prompt clears the session's
  authorization record, so a record an earlier build left in the data folder does not outlive the session's next
  such prompt. An `adapter` prompt keeps the record; the adapter sends none today.
- SessionStart's `clear` source is a written loss: opencode has no counterpart, so no SessionStart runs with it.
- An empty SessionStart context after a non-empty one was measured: the plugin puts the empty value, opencode tells
  the model in an update message that the value under the key changed, and the earlier text stays in the system
  prompt of the session's later requests, so a withdrawn SessionStart context stays until the session ends (a
  written loss).
- A step whose calls ran inside Code Mode's `execute` tool is unmeasured: its inner calls may not reach the batch.
- The origin list is a reading of "the session's next prompt hook": an entry sent and never delivered is dropped at
  the session's next prompt. A prompt the plugin sent with the same text as one typed in the meantime takes the
  typed prompt's place.

## Losses against harness-kit's opencode contract

One line per `[[loss]]` id of harness-kit's opencode contract (`harness-kit/src/harness_kit/contracts/opencode.toml`
in craft-collection). `carried`: the loss stands under the typed bridge as the contract writes it, and the adapter
handles it as harness-kit does. `not carried in this phase`: harness-kit's protection against it is not part of this
adapter, most of it waiting for the launcher. `changed under C`: under the typed bridge (C) the loss reads
differently, as the line says.

- plugin-load-failure-silent: not carried in this phase — a plugin that fails to load still leaves exit 0 and one warning line; the launch canary that catches it runs in the launcher, and this adapter carries only the canary's deny and allow rule.
- config-write-drops-plugin-in-process: not carried in this phase — the protected config, the config check during the run and the file watcher switched off come with the launcher.
- later-plugin-rewrites-input: not carried in this phase — the rendered statements that load only the bridge's plugin come with the launcher.
- fetch-inside-execute: changed under C — under the launcher, Code Mode's `execute` is switched off, every MCP server is denied unless the owner's policy names it in `mcp_servers`, and of a named server only the tools its list names run; calls to a listed tool are not judged by the guard: they pass as unknown tools and are only logged. Without the launcher a request made inside a tool's execute step still goes past `execute.before`, and the test homes switch Code Mode off.
- no-origin-field: carried — the event still does not say who wrote a prompt; as in harness-kit, a child session is told apart only through its `parentID`, by the lookup.
- bare-start-without-plugin: not carried in this phase — opencode started from a configuration that does not list the plugin reaches no check; the home wiring that denies such a start comes with the launcher.
- prompt-origin-unproved: carried — the event still gives no origin, and a child session is told apart only by the lookup; the adapter names no prompt `harness`, so a root session's prompt it did not send is `plugin`, which `owner_acts_gate` reads as no one's before its own `prompt_kind.is_owner_typed` sees the text, and which clears the session's authorization record; a command's expansion is `plugin` too, since any client of opencode's server can run a command, so no prompt reaches that filter on opencode, while every prompt does in Claude Code.
- prompt-note-lost-keeps-earlier: changed under C — the runner marks the session before its prompt entries run, and the plugin marks it, on disk and in memory, when the runner fails, answers without a clean run or the root lookup fails; while the session is marked, every call of a watched type is refused, so the earlier prompt does not stay in force. This was measured under Node with a stand-in context; what opencode does with a throw from the prompt hook (when the mark cannot be written, or the id names no mark) is unmeasured.
- facts-do-not-cross-runs: changed under C — the entries keep their records in the data folder the options name, per root session id, not per run, so a session continued with the same id finds them. The owner-acts gate's record is the one that could allow: no prompt on opencode writes it, and the continued session's next prompt reaches the gate as `plugin` and clears it, so an authorization recorded in an earlier run holds in a continued session only until that prompt (read from the design, not measured).
- account-stores-reachable: carried — the runner and the entries run as the owner's own account, as the session's shell commands do.
- network-beside-proxy: not carried in this phase — the relay and its proxy variables come with the launcher.
- shell-config-write-window: not carried in this phase — the check during the run that ends a session after a shell write to the configuration comes with the launcher.
- owner-typed-shell-unjudged: carried — a line typed with `!` runs with no `execute.before` event, so no entry judges it; the contract's other half, a model's shell call to the session's private server refused there (401), was measured under harness-kit and is unmeasured under this adapter.
- project-file-removes-plugin-in-bare-start: not carried in this phase — the bare-start checks of a wired configuration come with the launcher.
- project-file-removes-plugin-after-switch: not carried in this phase — the checks of a project switched to in the interface come with the launcher.

## Tests

`tests/bridge/test_session_events_plugin.py` runs the session events under Node with a stand-in context that also
has the session's history, its synthetic messages, its instruction entries and a bus the test feeds;
`tests/bridge/test_session_events_runner.py` runs the runner's side. `tests/bridge/session_measure.py` holds the
measurements the session events rest on and `tests/bridge/session_live.py` the live checks, both run by hand in test
homes against the stub model.

`tests/bridge/test_opencode_plugin.py` runs the plugin under Node, which must be on `PATH`, with a stand-in of the
plugin context, in front of the committed runner and of a copy of the bridge folder whose runner can be made to fail.
