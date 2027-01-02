# The launcher

The launcher is the only way a session starts with the typed bridge's opencode adapter. It checks the policy, the
working folder, its repositories and the environment, renders an opencode home, proves the adapter is loaded, starts
the relay that holds the provider key, and starts opencode, watching what the session must not change.

```
toolframe setup [--base <dir>] [--source <url or path>] [--python <file>] [--opencode-bin <file>]
toolframe run [--policy <file>] [--home <dir>] [--] [<opencode arguments>]
toolframe record-policy --policy <file>
toolframe status [--home <dir> | --options <file>] [--policy <file>]
```

`toolframe` is the package's console command, installed with `uv tool install` from a tag or a commit (for example
`uv tool install --python 3.14.3 git+https://github.com/grimaldost/toolframe@<tag>`); each command also runs as
`python -m toolframe.launcher <command>` from a checkout. From any other folder use the installed command, or `python -P
-m`: with `-m` alone Python takes modules from the current folder first, so an `argparse.py` a session left in a clone
would run in place of the launcher. The commands work the same from PowerShell and from Git
Bash. An installed toolframe starts the `real` profile; the `test` profile needs a checkout, whose `probes` package
builds the test homes.

`setup` does the owner's one-time work (see "Owner setup for the `real` profile"). `run` and `status` default
`--policy` and `--home` to what `setup` creates, `~/opencode-daily/policy/policy.toml` and `~/opencode-daily/home`, so
a daily start is `cd` into a clone under `~/opencode-daily/daily`, then `toolframe run`. `status` prints the adapter's
entries, losses, unknown tools, MCP servers left out and the last decision of each entry, from the options file of a
rendered home (`<home>/data/bridge-options.json`), and writes no bytecode. Before them it says what the policy's ripgrep
is (see "ripgrep" below), what the relay recorded as spent (each of the last seven days that have any, this month and today
against the ceilings, in UTC) and which of the repository's rules files the last start named (see "The repository's rules
files").

## Called by another program

    toolframe run --policy work --model maker/model --effort high --run-usd 2 \
      --task task.md --workdir clone --result result.json

`--task` starts a session with no person in front: opencode runs the task, UTF-8 text given as its standard input, and
ends. Nothing goes after `--`. The other options go with it, and each may be left out.

- `--policy` takes a path, or the name of a file in `~/opencode-daily/policy`, the folder `setup` makes, without `.toml`,
  whatever `--home` says. So do `status` and `record-policy`. A policy changed since it was confirmed is refused, and
  nobody is asked. `./work` is the file of the current folder.
- `--model` is one of the models the policy has a table for, and the session can ask for no other.
- `--effort` is one of that table's `efforts`, a list the owner writes. A router quietly uses the nearest effort a model
  has when it lacks the one asked for, so an effort that is not in the list is refused.
- `--run-usd` only lowers the policy's `run_usd`.
- `--workdir` must lie in a root of the policy, and is the session's only root: what another task left in its own clone
  neither shows nor refuses. That other task could have left a program there too, so a folder of PATH inside any root of
  the policy is left out, with a `loss:` line, and the home, the key and the policy's own programs may lie in none. Every
  repository under it is checked as at any start, so clone over HTTPS or remove the
  remote, without links, and throw a clone away once used: a start by hand in the wide root still checks them all.
- `--result` is a new file, outside every folder the session, the policy, the key and the ledger use.

**The ceiling must cover the first request at its worst,** not what the task should cost: every byte sent counts as a
token, with 60,000 bytes for the instructions and tools, and the answer as the longest allowed. For a short task:

| Model's prices, in and out, USD per million | Longest answer | Least `--run-usd` |
|---|---|---|
| 5 and 20 | 32,000 tokens | 0.95 |
| 5 and 20 | 8,000 tokens | 0.47 |
| 0.3 and 1.2 | 32,000 tokens | 0.06 |

A lower one is refused before anything opens, with both amounts. `max_output_tokens` in a model's own table changes its
longest answer alone. A model with two prices, one for long requests, takes the dearer in the policy.

**The result** is one JSON object, replaced whole as the session goes, so it is readable at any moment. What is not known
is absent.

| Field | What it says |
|---|---|
| `version` | 1 |
| `started` | a model answered at least once; something may have been spent without it |
| `stopped_by` | absent when opencode never opened, and when it ended with an error of its own. `finished`: it ended with 0. `guard`: the watch ended it. Else what left the last request without an answer: `spend_limit`, `usage_limit` or `provider_error` |
| `reason`, `exit_code` | the refusal or the error, in words; opencode's exit code, null until it ends |
| `cost` | `amount`, `currency`, `estimated` and `complete` |
| `model`, `model_reported`, `provider` | who answered, as the policy names it, and the model as the answer did |
| `tokens`, `usage_limit`, `last_message` | sums of the answers; when a provider's limit is over, null when it did not say; the agent's last text |
| `refused`, `losses` | what was denied, for information: the session can write to the log it comes from; what the session went without |
| `confined` | `tools`: the folder protections held to the end. `none`: they did not, or it is not known. Neither is a sandbox: see "What the launcher does not hold" |

Three cases to get right:

- **A limit in the middle of the work.** `started` is true and `stopped_by` is `usage_limit`: the session had changed files
  when the provider's limit came. Start again in a clean clone, not on that tree. A limit that asks for more than a
  minute ends the session at once.
- **A session killed from outside** leaves the result as last written: `exit_code` null, no `stopped_by`, `confined`
  `none`, and `cost.complete` true. `complete` is about the money alone: what was really spent is no more than `amount`,
  since a request still open counts at its worst. It is false only when a stopped answer was corrected from the
  provider's record, an estimate.
- **No file at all** means the result's own path was refused, or an option is not known: the reason is on standard error.

Nobody should keep the file open for long: the last write is tried for 30 seconds, and one that fails is a `loss:` line on
standard error, with the file as it was before.

The launcher exits with opencode's code, 3 when it refused before opening it, 4 when the watch ended the session. Nothing opencode started
outlives it. One session runs in a home at a time, and one on a policy's ledger.

## ripgrep

opencode's `grep` and `glob` tools run ripgrep. opencode 2.2.5 looks for `rg.exe` on PATH, then in
`<cache>/opencode/bin/rg.exe`, then downloads it from GitHub (read in its binary): in a launched session the cache is
the home's and the relay refuses the download, so without a copy on the session's PATH both tools fail ("ripgrep
execution failed"). The policy names the copy a session runs, `ripgrep`, and its SHA-256, `ripgrep_sha256` (both
or neither, in either profile). `toolframe setup` copies `rg.exe` into `~/opencode-daily/tools/ripgrep/`, outside the
roots: from opencode's own cache (`~/.cache/opencode/bin/rg.exe`, only read), else from PATH by absolute entries; it
downloads nothing, and with none taken it lists ripgrep among what is left to the owner, with the reason. The cache's
copy is taken only when its SHA-256 is the one `pins.toml` pins beside opencode's version: the hash of the `rg.exe`
opencode 2.2.5 extracts from ripgrep 15.1.0's archive, measured on the file opencode extracted, not published by
ripgrep (opencode checks the archive's own hash). A copy from PATH must be a real executable, not a `.cmd`, a `.bat`
or a shortcut, and the first line of the copy's `--version` must start with `ripgrep ` (the copy runs from its own
folder, so a shim that needs a file beside it fails here); that line goes into the policy as a comment above the two
fields. A start refuses a copy whose SHA-256 is not the recorded one, a copy inside a root and a copy inside the home;
puts its folder on the session's PATH ahead of the system folders (in `real`, right after the policy's `python`);
protects that folder in `real`; and removes an `rg` left in the home's own cache, so the session never runs a ripgrep
nobody checked. `toolframe status` judges the copy by the start's own check, against the policy's roots and the home.
A policy that names no ripgrep still starts, with one line on standard error, `launcher: loss: opencode's grep and
glob will not work: the policy names no ripgrep (...)`, and `toolframe status` prints the same line (or, when an
`rg.exe` is on PATH, that the search runs that unchecked copy; `status` looks at its own PATH, not the session's).
A hand-edited policy that names another copy loses what setup's dedicated folder gives: the whole folder goes on the
session's PATH ahead of System32 (a shared folder such as Git's `usr/bin` puts every program in it there), the path is
compared by text (a path through a link into a root passes, and the session can then write the copy), the folder is
not watched (a change made during a session is caught at the next start), and no `--version` check is made.

engineering-discipline's `ruff_format` hook formats a Python file a session writes by running `uvx ruff`, in a project
that declares ruff. With no `uvx` on the session's PATH the hook does nothing and says nothing, so the start says it in
one line, `launcher: loss: no uvx on the session's PATH, ...`. uv's installer puts `uvx` beside `uv`; a folder that holds
a copy of `uv` alone lacks it. The start does not look whether ruff itself can be fetched. With no package index within
reach the file is left as written, with no notice: when nothing is in uv's cache, and also some minutes after ruff was
cached, since `uvx ruff` asks the index again (measured with the network closed: it ran right after ruff was cached, and
failed eleven minutes later). The policy `setup` writes names the package index's hosts, so this is a session without a
network, or one whose owner took those hosts out.

Plugin names, versions, hook entries, MCP server names, the list's entries and the paths of a repository's rules files
come from files the launcher did not write. A refusal, a start's notices, `status` and the `launcher: stopped:` line,
which names a file the session may have made, show their control and format characters and line breaks escaped (`\x1b`,
`\x0a`, `\u202e`), so none moves the cursor, reorders a line or prints a line of its own.

`run` starts opencode from the current folder with the arguments given (`run ...`, `serve ...`, or none for the
interface). A refused start exits 3 and prints one line on standard error, `launcher: refused: <reason>`. A session
stopped by the watch exits 4 and prints `launcher: stopped: <what changed>`. Otherwise the exit code is opencode's.
A policy is recorded as its SHA-256 in `<file>.sha256` and a copy of the recorded text in `<file>.recorded`; a
`real` start refuses a policy with no record. A policy whose hash differs from the record (in either profile) is
shown as a diff against the recorded copy, and recorded only after the person types `record` at the terminal; any
other answer refuses the start, and so does a start whose standard input is not a terminal (a pipe, a file, NUL; in
mintty, whose streams are pipes, start it under `winpty` or from PowerShell). `record-policy` goes through the same
confirmation, with or without an earlier record; only a `test` policy is recorded without a terminal. The copy is
trusted only when its own hash is the recorded one; otherwise, as with no record, the whole file is shown. Control
and format characters (escape sequences, direction marks) are shown escaped on both sides of the diff, and what was
typed before the question is discarded. No flag or variable skips the confirmation. Its limit: whoever runs as the
owner can write the `.sha256` and the copy by hand, so the confirmation catches mistakes, not intent.

The launcher's rules catch mistakes, not intent: under `boundary = "same-user"` the session runs as the owner, and a
program the model writes can reach what the owner's account can reach. The list of what stays open is in the
adapter's README and in the section "What the launcher does not hold" below.

## What a start does

1. Sets `NoDefaultCurrentDirectoryInExePath` in its own environment, before it starts any process, so Windows never
   looks for a program in the current folder (Windows does so unless the variable is set, and no account sets it by
   default); every program it runs (git, uv) is found by the absolute entries of PATH only, and one found inside a
   root refuses the start. Then reads the policy and checks its recorded hash; a changed policy is shown and
   confirmed as above.
2. Refuses the start when Git Bash's `bash.exe` is not a regular file, or when opencode's system configuration folder
   exists (`%ProgramData%\opencode`, from the `ProgramData` value opencode would get; opencode reads that layer last
   and no variable turns it off).
3. Checks the working folder and the home folder: in `test`, the working folder under the test roots (the test
   roots bound working folders and roots; the rendered home may lie outside them, never inside one) and a
   `SESSION_WORKFLOW_GOVERNED_HOME` the launcher
   is given under them too; in `real`, the working folder under a root and under no forbidden root, inside a git work
   tree too, and the home outside every root and under no forbidden root, protected path, owner secret or second
   Claude home.
4. Refuses a project configuration (`opencode.json`, `opencode.jsonc`, or a `.opencode` folder) in the working folder
   or any folder above it, since a project configuration is merged over the rendered one.
5. In `real`, refuses a protected path inside a root, a root under a protected path, a forbidden root, a default
   owner secret (`~/.claude`, `~/.claude.json`, `~/.ssh`, `~/.git-credentials`, `~/.docker`, the `gh` folder) or a
   second Claude home named by `CLAUDE_CONFIG_DIR` inside a root (`grep` and `glob` are not denied there by folder;
   an owner secret the policy lists, such as a `.env` file, is accepted inside a root), the relay's state folder
   inside a root, plugin roots or the installation under a forbidden root, an owner secret or a second Claude home,
   a root under an owner secret or a second Claude home, a
   `feedback_targets_file` outside the roots, and `token` or `owner` with a `hosts` entry that is not a loopback
   host. A policy key outside the profile's fields or the relay table's is refused in both profiles.
6. Requires the plugin roots under one parent folder (so humblepowers' router finds its sibling plugins), refuses a
   symbolic link, junction or other reparse point under a plugin root or the bridge folder, then removes every
   `__pycache__` folder there, never descending into a link. Then reads the MCP servers the plugin roots declare
   (`.mcp.json` and the manifest's `mcpServers`, as the adapter reads them) and refuses a server in the policy's
   `mcp_servers` that no plugin root declares, naming it. Tool names are not checked: a server says its tools only
   once it runs, so a misspelt tool name is never allowed, and nothing says so at the start. When `mcp_servers` allows
   the `research` tool of mantis-research's server, the start is refused unless `MANTIS_HOME` will reach the session and
   keep the runs out of the watched folders: listed in `session_env`, an absolute path that starts with a drive letter
   in the launcher's environment (a share or a `\\?\` form is refused), and outside the plugin roots, the adapter's
   folder, the home's opencode configuration, opencode's system folder and the project configuration names, links
   followed. Without it mantis-research writes its runs at the root of its own
   code, here a plugin root, and the watch would end the session once the search was paid. The folder need not exist:
   mantis-research makes it (read in its code). Only the MCP tool is checked. Then reads each plugin's
   version against the versions the list (`allowed_list`) has entries for. At any other version none of the plugin's
   hook entries run, its guards among them: `real` refuses the start, naming the plugin, the version found and the
   versions accepted, before anything of the session starts; `test` starts, and prints `launcher: loss: ...` naming
   the entries that will not run. A plugin with hook entries and none on the list gets that line in both profiles,
   and refuses neither. Three more things are a line in both profiles: each plugin the list has rows for that no root
   carries (left out, or under another name), with the entries the list has for it, so a policy whose `plugin_roots`
   leave out a plugin of the list gets that line at every start; a plugin whose `plugin.json` declares hooks of its
   own, which never run, since the adapter reads `hooks/hooks.json` only (no line for an empty field, or one that only
   names that file); and, at an accepted version, the entries the list has for another version of the plugin and not
   for this one (an entry dropped on purpose stays named until the old rows leave the list). A list with no rows, or
   whose rows are under a misspelt key, refuses a `real` start, and `test` says so. The lines about plugins are kept
   in the start's `runs/<run>/launch.json` under `plugin_losses`. The version is the manifest's; an accepted version
   whose hooks files differ from the list is judged as before: the calls its rows watch are refused. A list or a
   plugin's manifest or hooks file that cannot be read as one (a row that is not a table naming an entry, a plugin and
   a version as text, an event that is not a list of groups of entries) refuses the start in both profiles, in one
   line.
7. Renders the home under `<dir>`: `xdg/config/opencode/opencode.json` (the configuration and the adapter's plugin
   entry), `xdg/config/opencode/AGENTS.md` (opencode's global rules file, written empty at every start),
   `xdg/config/opencode/service.json` (opencode's background-service settings, `{"disabled": true}`, with any
   registration an earlier session left in `xdg/state/opencode/service.json` removed), each of the three unlinked
   before it is written so a link left in the home is replaced, never written through (a link or junction at the
   home or at any folder on the way to one it renders into refuses the start, and so does a file that appears
   between the removal and the write); any other file or folder in `xdg/config/opencode/` of a reused home (an
   `opencode.jsonc`, a `plugin/` folder) refuses the start and is named in the reason, never removed, since opencode
   would read it and the watch would take it into its baseline; `registries/` (copies
   of the owner's `feedback-targets.toml` and `model-mirrors.toml`, in `real`; a link or junction at `registries/`,
   or earlier copies that cannot be cleared, refuse the start), `db/opencode.db` (`OPENCODE_DB`, alone in
   its folder), `data/` (the adapter's data folder), `profile/`, `git/`, `gh/`, and a fresh `tmp/<run>/` for the
   session's `TEMP`, `TMP` and `TMPDIR`. Before it removes or rewrites any file there, the start takes the home's
   lock (`launcher.lock`, held until the start ends): a second start in a home whose start has not ended, from
   another terminal, is refused and leaves the running session's files as they are. A session can change the home, so every file or folder the launcher writes
   or removes there goes through one check of each part of the path from the home to the file, by the Windows file
   attributes: a junction, a symbolic link or any other reparse point on the way refuses the start, naming it. That
   covers the folders above, the three opencode files, the rendered git files (`git/config`, `git/global`, a token
   helper), the launch token's file in `data/`, the adapter's earlier options file (`data/bridge-options.json`,
   removed at the start so the adapter's write is always new), the registries' copies and their clearing (refused
   when anything under `registries/` is a link), the cleanup of `rg` in `xdg/cache/opencode/bin/`, the canary's
   folder, the evidence file in `runs/<run>/`, and, in `test`, the folders the test environment fills (`uv-bin/`,
   `test-home/`, the shim folder). Each file is written new, so a hard link left at its name is replaced, never
   written through.
8. Refuses a plugin root that is a Python project (it holds a `pyproject.toml`) unless its environment is synced
   (`.venv/pyvenv.cfg` present, a `uv.lock`, and `uv sync --frozen --check --offline` finding nothing to change, run
   under the session's uv variables, not the launcher's), naming the plugin and the command that syncs it,
   `uv sync --frozen --project "<root>"`; otherwise its first hook would create `.venv` or `uv.lock`
   mid-session and the watch would stop the session. The environment keeps uv's default groups, `dev` included, as
   the plugin's own `uv run --project "<root>"` leaves it: an MCP server started that way (convoy, mantis-research)
   syncs those groups first, so an environment synced without them would gain files at the first start. Then checks every repository the session reaches (the start folder's and, in `real`, every one under the roots;
   submodule configurations included; in `test`, the start folder's work tree only, since everything else under the
   test roots is scratch a test session holds no credential for) under the rendered git configuration: no local key that runs a program or reaches a
   credential (`credential.*`, `include*`, `url.*`, `http.*extraheader`, `core.sshCommand`, `core.fsmonitor`,
   `core.pager`, `core.editor`, `core.askPass`, `sequence.editor`, `filter.*`, `diff.*.textconv`, and a
   `core.hooksPath` other than a relative, tracked, clean folder of the same work tree); in `test`, no remote that can
   push; in `real`, the effective remote and push URLs and every `insteadOf` result HTTPS or HTTP on a loopback
   address in `none` and `token`, no URL with user information, and every remote on a loopback address in `token`
   and `owner`.
   In `test`, the refusal of a remote that pushes without a credential applies to the start's work tree only; `real` keeps refusing anything outside the `roots`.
   Then refuses a file named like a program the session starts by name (`git`, `rg`, `uv`, `bash`, `sh`, `node`,
   `npm`, `npx`, `bun`, `python`, `py`, `cmd`, `powershell`, `pwsh`, `code`, with `.exe`, `.com`, `.bat` or `.cmd`)
   in the working folder or a folder above it up to its work tree's top: opencode's own runtime looks for such a
   program in the folder it starts it in before PATH, whatever the variable says (measured with 2.2.5: its
   repository discovery ran a planted `git.exe` at the work tree's top, and, in a session whose PATH held no ripgrep,
   its glob tool a planted `rg.exe`).
9. Finds the repository's rules files and names them in the rendered configuration (see "The repository's rules
   files"). Starts the relay when the policy names an upstream, checks that the session's environment carries no
   secret-shaped name other than the ones its credential mode sets, then sets the launch token.
10. Hashes what the watch covers (step 11), then runs the load canary in the same home: opencode with a private
    stub that asks for two shell calls; every call of the canary goes through the runner (`real_guard` on in the
    canary's copy of the plugin entry, so the canary rule is reached even when no listed entry watches `shell`); the
    adapter must deny the first with its canary rule, writing a marker, and run the second. The canary proves that
    the adapter loaded and that the `real_guard` route reaches the runner. In `test`, whose session entry has no
    `real_guard`, it does not prove the listed-entry route the session uses. The watch already runs: a change while
    the canary runs stops the start. opencode gets at most 300 s. A failed or timed-out canary's refusal names the
    reason the plugin wrote in the canary's bridge log (its setup failure, else why it could not register the plugins'
    content, such as an agent name two plugins share, else the rules the runner refused a call by), on one line and cut
    to length, and the canary's folder `canary/<run>/`, which keeps the evidence.
11. Starts opencode and hashes, every 2 s (each look starts 2 s after the previous one started), the home's opencode
    configuration folder (the global rules file in it), the project configuration names in the working folder and
    above it, the program names of step 8 in the working folder and above it up to the work tree's top, the system
    configuration folder, the installation's `toolframe/bridge/` files and every file under the
    plugin roots, `__pycache__` folders included. Any change stops the session. Each look also asks whether a rules
    file of the repository would now be read through a link (see "The repository's rules files"); a change of its text
    stops nothing. A file that reads as unreadable
    where it was read before (a scanner or a backup holding it for a moment) is read once more before that.

## The repository's rules files

A repository's `AGENTS.md` reaches the model through the launcher, not through opencode's own search:
`OPENCODE_DISABLE_PROJECT_CONFIG`, which keeps a repository's `opencode.json` out of the session, also keeps opencode
from finding the rules files. So the start finds them and names them by absolute path in the `instructions` of the
rendered `opencode.json`; measured on 2.2.5, their text is then in the first request, from the repository's top and
from a subfolder, and the repository's `opencode.json` stays ignored. The code is in `rules.py`.

What goes in: from the session's folder up to the project's top, each folder's `AGENTS.md`, or its `CLAUDE.md` where
there is no `AGENTS.md`, the session's folder first and the top last. The top is the first folder that holds a `.git`
entry, whatever that repository's configuration says of its work tree and even when the entry is empty, so a nested
repository, a submodule or a linked worktree gives its own files and none of the repository around it. The search never
goes above the policy's root that holds the session. With no `.git` entry above, only the session's folder is looked
at. Folders below the session's give nothing.

The owner's global rules (`~/.claude/CLAUDE.md`) do not go in, and neither does any other file outside the
repository: `xdg/config/opencode/AGENTS.md`, opencode's global rules file in the home, is written empty.

What is left out, since opencode reads these files outside the guard's rules and its own read permissions:

- a file that is a link, a junction or any other reparse point, or has one between it and the top, and a file whose
  real path is another one, wherever the link points (in `real` a link anywhere under the roots refuses the whole
  start, before this search);
- a link git wrote as text: with `core.symlinks=false` git checks a link out as a file that holds the link's target and
  nothing else, not even a line end, so a file that holds only the relative path of another file of the project is
  taken for one. The same path followed by a line end is a one-line rules file and goes in;
- a file under a forbidden root, a protected path or an owner secret of the policy, or that the session's `read` rules
  deny, whatever its name;
- a file over 64 KiB (65536 bytes), each file on its own; one that cannot be read; one that is not a regular file (a
  folder named `AGENTS.md`);
- a file whose path holds `*`, `?`, `[`, `]`, `{`, `}`, or `!`, `@` or `+` before a parenthesis: opencode reads the
  whole path as a pattern when the file's folder is gone (read in its binary, not measured). A session started in a
  folder such as `app/[slug]` therefore goes without that folder's file; `~`, `$` and plain parentheses are fine;
- a file whose path does not start with a drive letter (a network share);
- a file with a null byte, such as the UTF-16 that Windows PowerShell 5.1's `>` writes; a file in another 8-bit
  encoding goes in as it is.

A file left out has no stand-in: the `CLAUDE.md` beside a refused `AGENTS.md` does not go in. A `CLAUDE.md` beside an
`AGENTS.md` that went in stays out too, and the start says so when the two differ, unless the `CLAUDE.md` is a link or
only names the `AGENTS.md` (`@AGENTS.md`, or a link to it written as text).

The start prints one line on standard error for each file that went in, `launcher: repository rules: <path>`, or
`launcher: repository rules: none`; `launcher: the rules file <path> has more than one name ...` for one that is a hard
link; and `launcher: loss: the rules file <path> is left out: <why>` for each file left out. `toolframe status` prints
the same lines for the last start in the home, whose `runs/<run>/launch.json` keeps them under `rules`, `rules_notes`
and `rules_left_out`. The canary's configuration names no rules file.

During the session the files are the project's own, and their text is not watched: editing one, deleting it or writing
it again is ordinary work. Every 2 s the watch asks where each named file is, as the start did, and stops the session
when the file, or a folder between it and the top, is a link, a junction or any other reparse point by then, or when
its real path is another one. Windows can also name another path, or none, for a moment while a tool saves the file, so
the start and the watch ask such an answer again after half a second; only a save caught both times stops the session
(or, at the start, leaves the file out). The same question is asked once more right before opencode starts.

By what its binary says, opencode 2.2.5 reads a rules file again when it changes only while its file watcher is on, and
the launcher turns that off: an edit then reaches the model at the next start (not measured).

Limits:

- A link made and removed between two looks of the watch is not seen, and opencode can read through a new link before
  the look that stops the session: a window of 2 s, the time a look takes added.
- A hard link goes in: it is a second name of a file, with no target to check, and the `read` tool would open that name
  too. One already in place whose other name lies outside the project, a secret's included, reaches the model without
  the model asking for it. No clone brings one.
- A link written as text whose target is missing or lies outside the project goes in as the one line it is.
- `@file` lines are not expanded: opencode hands the model the text of a rules file as it is (read in its binary, not
  measured), so a `CLAUDE.md` that only imports other files gives the names of those files and not their text.
- The ceiling is checked at the start only: a file that grows past it during the session does not stop the session.
- The text of a rules file is not judged. It is the repository's, and the model reads it as instructions.
- Every agent receives the rules files, one whose frontmatter says `omitClaudeMd: true` included: opencode has no field
  that keeps them from an agent.

## The session

- In `test`, the session's PATH is the test homes' one (the shim folder, git's, the system folders and a copy of uv)
  plus the folder of the node the launcher finds, since skill scripts run under node as under python; a folder
  holding a pip, a harness binary or a Python launcher is refused, never skipped. In `real`, PATH passes as given,
  with the folder of the policy's `python` put first: the session's uv reads the home's folders, sees none of the
  interpreters the owner installed with uv, and takes the first `python` on PATH.
- `session_env`: each name the policy lists is taken from the launcher's own environment into the session's (for
  example `FATHOM_HOME`, which the fathom plugin reads); without the key nothing is copied. The list is closed: only
  `<NAME>_HOME`, NAME a plugin of `plugin_roots` (its whole name or its first part, upper case, `-` as `_`:
  `FATHOM_HOME`, `CONVOY_HOME`, `MANTIS_HOME` or `MANTIS_RESEARCH_HOME`; mantis-research reads `MANTIS_HOME` alone, and
  its search needs it, step 6); any other name refuses the start, and so does
  a name that looks like a secret or one the session's environment already carries. A listed name the launcher's
  environment lacks is not set.
  The first-part rule can admit a generic tool's home: a plugin named `cargo-x` would admit `CARGO_HOME`, which
  points at the owner's cargo folder (its `credentials.toml` among them); only the path is copied, and the read rules
  still decide what the session reads.
- A name that looks like a secret ends in a secret word, `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`,
  `PASSPHRASE`, `SSHPASS`, `PWD`, `CREDENTIAL`, `CREDENTIALS`, `AUTH`, `JWT` or `PEM`, with or without an underscore
  before it and with or without words after it (`AWS_ACCESS_KEY_ID`, `GITHUB_TOKEN_FILE`, `DB_PASSWORD_PATH`; a
  number after it does not count, so `GIT_CONFIG_KEY_0` is no secret), or starts with `GH_` (but `GH_CONFIG_DIR`);
  `PWD` and `OLDPWD` are not secrets. The same pattern refuses `session_env` names and a session environment that
  would carry such a name beyond the ones its credential mode sets. It reads names only: a variable whose name says
  nothing of a secret but whose value is a URL with a credential in it (a `DATABASE_URL` holding a password, a
  webhook URL) is not caught, a written limit.
- The session's environment carries `NoDefaultCurrentDirectoryInExePath=1`, so a Windows program search from the
  session (a hook's `git` or `uv`) skips the current folder. opencode's own runtime does not read it; see step 8.
- A plugin's hook written as `uv run --no-project -- python <script>`, with or without `--no-config` and `--directory`
  naming the plugin's own root, runs with the policy's Python and without uv (in that root, when it names it): uv
  would take its interpreter, or the cache that names one, from files in the folder the call runs in or above it
  (`.venv`, `.python-version`, `uv.toml`, `pyproject.toml`), which the session can write.
- opencode 2.2.5 rewrites `NO_PROXY` at start as the distinct entries of `NO_PROXY`, `no_proxy` and
  `127.0.0.1,localhost,::1`, in that order (read in the binary), so a loopback host the policy names is there once.
- Code Mode's `execute`, `opencode_worktree_create`, `opencode_session_move` and image generation are switched off,
  and opencode's file watcher is off, so a configuration write does not reload the running process.
- `OPENCODE_DISABLE_PROJECT_CONFIG`, `OPENCODE_CONFIG_PROJECT_DISABLE`, `OPENCODE_DISABLE_CLAUDE_CODE` and
  `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` are set in every profile. No opencode configuration variable the launcher did
  not render reaches opencode (`OPENCODE_CONFIG_CONTENT` among them).
- The shell is fixed: `SHELL` names Git Bash's `bash.exe`, no `shell` key is rendered, the plugin entry carries
  `config_shell` empty and `env_shell` that path, and the adapter's shell hook sets each shell call's program to it
  in a launched session. Every launched call is read in the bash dialect.
- `PYTHONDONTWRITEBYTECODE=1` is set and an inherited `PYTHONPYCACHEPREFIX` removed; the launcher itself writes no
  bytecode.
- The governed Claude Code home: the launcher sets no `SESSION_WORKFLOW_GOVERNED_HOME`. In `test` the test home's
  `CLAUDE_CONFIG_DIR` passes through; in `real`, `CLAUDE_CONFIG_DIR` is the launcher's own value, else the owner's
  `~/.claude`, read before the home moves the profile. The governance gates do not read opencode's global rules
  file; a change to it inside a launched session stops the session.
- The launch token: each start makes a token (`tf-` and 64 hex digits, never shaped as a digest), writes its
  SHA-256 to the data folder, names that digest in the plugin entry's `launch_token` and passes the token in
  `TOOLFRAME_LAUNCH_TOKEN`. The adapter accepts a session whose token hashes to a digest-shaped option, or equals an
  option that is not digest-shaped, and refuses one whose data folder names another token; a start given the
  rendered digest itself as its token is refused. opencode started from the
  rendered home without the launcher has no token, and the adapter refuses every call. The shell hook removes the token from the
  shell's environment.
- The rendered permissions deny writes (`edit`, which covers `write`, `edit` and `patch`) under the home (its
  temporary folder excepted), the adapter's data folder, the bridge folder and the plugin roots, in every profile;
  `external_directory` outside the start roots, the plugin roots, the session's temporary folder and, in `real`,
  the home's `registries/` copies (the Claude Code homes stay denied); and allow `read` under the plugin roots.
- A plugin's agent whose tool list has neither `Write` nor `Edit` is offered no write tool: the rendered
  configuration denies `edit` in the agent's own `agents.<name>.permissions`, which opencode adds after
  `permissions` (read in its binary), whose allow of the session's temporary folder would otherwise give the agent
  `edit` and `write`. The entry names the agent a `subagent`, as the adapter does: should the adapter register no
  content, opencode creates the agent from the entry alone, and would make it a primary one otherwise (read in its
  binary). What such an agent is still offered beyond its list is written in "What the launcher does not hold".
- The background service: measured on 2.2.5, `run` without `--standalone` starts a background `serve --service`
  that outlives the session on a fixed port (a second home's session then fails on that port) and writes a fresh
  password into `xdg/config/opencode/service.json` mid-session, which the 2 s watch would read as a configuration
  change. The rendered `service.json` turns the service off, so opencode runs in the session's own process, writes
  nothing there, and the watch stays total over the configuration folder. Measured under the setting: `run`,
  `serve --port 0` and the TUI each left `service.json` unchanged (23 bytes) and wrote no registration in
  `xdg/state/opencode/service.json`; no `serve --service` process ran (the TUI runs its own `serve --stdio` child,
  which ends with it). A registration an earlier session left in the state folder is removed at every start.

## The relay

The relay holds the provider key out of the model's environment and files (the configuration names only a per-run
capability), forwards chat requests to the upstream, and refuses a request when the run's, the day's or the month's
spend would pass its ceiling. A request is sent on only with text, images held in it, plain functions and the settings of an answer, at every level of it: a field that asks the provider to open an address, to search or to try another model is refused by its name, since a program the session runs could write one. The log names it (`refused-field`). A request for a model without a price in `[relay].prices` is refused; a `real` policy whose relay model has no price is refused at start, and in `test`, whose only upstream is the loopback stub, an unpriced relay model is charged a fixed stub price (USD 0.01 per million tokens), so a ceiling of 0 still refuses. The relay writes
the output cap (`max_output_tokens`) into each request and reserves its worst cost before forwarding it: the
forwarded body's bytes counted as input tokens plus the capped output, at the model's prices. The answer settles the
request. On the owner's own provider key (`usage.is_byok` true, which OpenRouter calls BYOK) it is what the answer says
was charged: the router's fee (`usage.cost`) plus what the provider bills (`usage.cost_details.upstream_inference_cost`).
Any other answer settles at the larger of its reported cost and its token counts at the model's prices, which counts
tokens read from the provider's cache at the full input price, else at the reservation. An error the provider answers
before generating anything (a wrong key, a rate limit, an overload) costs nothing; any other error without a cost stays
at the reservation and is marked so that opencode, which repeats failed requests by itself, does not pay for it twice.
An answer streams to the session as the provider writes it; one the provider does not finish ends with an error the
session shows, and is not sent again. Stopping an answer (Esc) closes the provider's connection too, which ends the
generation and its billing with the providers OpenRouter lists as supporting it (Anthropic and OpenAI do; Amazon Bedrock
and Google do not, and bill the whole answer). The ledger counts an answer stopped before its end at its reservation, more than it cost,
until the provider's record of it says what it cost; the relay asks for that record over the next minute and, while
there is none, at each start of the same month, so a first request right after a start may still be judged against the
reservation. With the owner's own provider key the record is the router's estimate of the provider's bill, and the
relay counts at least the output a fast model could have written unseen in that time (300 tokens a second, an
assumption). An answer whose provider could not be stopped stays at its reservation. The
ledger (`<state_dir>/ledger.ndjson`, `state_dir` by default `<policy name>.relay-state` beside the policy file, never
inside a root) carries the day and month totals across starts; a ledger that cannot be read or holds a bad line
refuses the start, and the relay holds an exclusive lock on the state folder while it runs. The relay is also the session's proxy: a proxied request or a `CONNECT` to a host the policy does not
name is refused and logged, so web tools, package downloads and API hosts the policy does not name fail for clients
that honour the proxy variables. `upstream = "none"` points opencode at `endpoint` directly, and the launcher refuses
it unless that endpoint is the stub on a loopback address.

The ceilings catch mistakes. A program the model writes can read the key from the relay's process and rewrite the
ledger, so the hard cap on spend through the key is the credit limit set on that key at the provider, and it caps
spend through that key only: the owner's Claude Code login and any other paid credential the owner's account can
read have no ceiling here.

## The two profiles

`test`: every start inside the test roots, no remote that can push, the relay's upstream and the endpoint the stub on
a loopback address, and the isolated environment of the test homes (no owner path but the uv folders).

`real`: daily use with `credential = "none"`. Its policy file lives outside every repository and holds (an example:
`policy-example.toml` beside this file; `setup` writes one at least as strict):

| Field | Meaning |
|---|---|
| `roots` | the daily clones, outside `Documents/` and the forbidden roots |
| `forbidden_roots` | folders no session starts in or reads (list `Documents/` here) |
| `boundary` | required; only `"same-user"` is built, any other value is refused |
| `credential` | required: `"none"` (daily use), `"token"` or `"owner"` (the test path, loopback remotes only) |
| `owner_secrets` | added to the defaults the read tools are denied: the whole `~/.claude` folder (and a second Claude home named by `CLAUDE_CONFIG_DIR`), denied to every read tool and to `external_directory`, `~/.claude.json`, `~/.ssh`, `~/.git-credentials`, `~/.docker`, the `gh` folder, the token file and the relay's key file; a secret the policy lists may lie inside a root (a `.env` file), where `read` is denied and `grep` and `glob` are not (see "What the launcher does not hold"); a default secret or a second Claude home inside a root refuses the start |
| `token_file` | for `"token"`: the file holding the token |
| `git_global_config`, `git_system_config` | the global git file the rendered configuration includes; the system file `"owner"` uses (required for `"owner"`, so git never reads the machine's system file and its credential helper) |
| `hosts` | hosts put in `NO_PROXY` (each remote's forge and its API host) |
| `model_clients` | model clients the guard rules refuse beyond their built-in list |
| `feedback_targets_file` | a registry inside a root, named in the session's `FEEDBACK_TARGETS_FILE` |
| `opencode_bin` | the opencode 2.2.5 binary |
| `[relay]` | `upstream`, `endpoint`, `key_file`, `run_usd`, `day_usd`, `month_usd`, and optionally `model`, `max_output_tokens` (4096 by default) and `prices` (per model, `input_usd_per_mtok`, `output_usd_per_mtok`, `efforts`, its own `max_output_tokens`, and `providers`, the companies a router may send that model to, written into its every request in place of what the session asked; a price is required for the relay model when an upstream is set, and the providers of every model when it is OpenRouter) |
| `state_dir` | optional: the relay's ledger folder (default beside the policy file, never inside a root) |
| `python` | required in `real`: the interpreter the adapter's runner uses; its folder comes first on the session's PATH and is a protected path (a file the session wrote there would shadow git, uv or bash), so it may not lie inside a root |
| `ripgrep`, `ripgrep_sha256` | optional, in both profiles, together: the copy of `rg.exe` opencode's `grep` and `glob` run, and its SHA-256 (64 lowercase hex digits); a start refuses a copy that changed, or lies inside a root or the home; its folder goes on the session's PATH and is a protected path; without them the search does not work (see "ripgrep") |
| `session_env` | optional, in both profiles: names of variables taken from the launcher's environment into the session's; none by default; only `<NAME>_HOME` for a plugin of `plugin_roots`; a secret-looking name, or any other name, refuses the start |
| `mcp_servers` | optional, in both profiles: a table from each plugin MCP server the session may use to the list of its tools it may call, for example `convoy = ["convoy_gate", "convoy_status"]`; `["*"]`, written out, allows all of a server's tools; without it every server stays denied; an empty list, any other wildcard, a server or tool name with a character outside `A-Za-z0-9_-`, two server names equal up to case, a server name that followed by `_` begins another, or a server no plugin root declares refuses the start, naming it |

MCP servers: the rendered policies deny every MCP server (`mcp.use *`), then allow each server `mcp_servers` names,
and the plugin entry's option `mcp_servers` carries the server names, so the adapter registers only those servers.
Each other server a plugin declares is a loss: the start prints `launcher: loss: the MCP server <name> of <plugin>
is left out ...` on stderr for it, `launch.json` lists it under `mcp_left_out`, and the adapter writes it in the log,
where the adapter's `status` lists it under "MCP servers left out". For a server whose list is not `["*"]`, opencode
names its tools `<server>_<tool>`, and the launcher renders `<server>_*` denied, then each listed tool allowed, twice:
as a `tool.use` policy statement and as a permission. With both in place opencode does not offer a denied tool at
all: the model does not see it, and a call to it answers "No tool named <tool> is currently available" (measured on
opencode 2.2.5: an unlisted tool of an allowed server was not offered, its call was answered so, and the server
received no call for it). Some servers carry tools that spend money; list only the
tools a session may call unjudged. Tool names cannot be checked at the start (see step 6). A server allowed with
`["*"]` adds no tool rule. opencode turns every character outside `A-Za-z0-9_-` in either part into `_` and matches
the names case-blind, so the policy refuses a name outside that set (whose rules would not match), two server names
equal up to case, and a server name that followed by `_` begins another (whose rules would match the other's tools).
opencode's own `opencode_list_mcp_resources` and `opencode_read_mcp_resource` read any allowed server's resources
whatever its tool list, so every home denies both, in the policy statements and in the permissions; these names and
the naming rule were read in opencode 2.2.5's binary, not measured.

A server has 120 s to start, not opencode's 30 s, past which the session goes on without its tools: the plugin entry's
option `mcp_startup_ms` puts the limit on each server the adapter registers, and the rendered configuration carries it
as `mcp.timeout.startup` too, which opencode applies only to a server the configuration declares itself: it does not
reach a plugin's server (measured). The limit is the start's alone: listing a server's tools keeps opencode's own
30 s. The session
does not wait for a slow server, whose tools appear only once it has connected, so the first requests go without them
(measured: a server that took 40 s to start was offered 52 s after the start of the session).

When the session has ended, however it ended, the launcher reads the lines the session added to opencode's log
(`xdg/data/opencode/log/opencode.log` of the home) and prints one `launcher: loss: the MCP server <name> ...` line
for each allowed server the log does not end with connected: it `did not connect` (its last line is a failure), it
`connected and then could not reconnect` (a failure after a connection), or it `had not connected when the session
ended` (no line: opencode writes a failure only once the limit expires). With no log at all nothing is said, and
neither when the session's lines hold none of opencode's server (`role=server`): a run such as `--help` or `--version`
starts no session.

Adding a server or a tool is the owner's act, in the owner's policy: calls to an allowed tool are not judged by the
guard (the adapter types no MCP tool, so such a call passes as an unknown tool
and is only logged). A tool that runs commands is the same as running a script: calling convoy's `convoy_gate` with
a `series_file` runs every command that series file declares, with the owner's powers, and the guard reads none of
them.

In `real` the plugin entry also carries `real_guard`, `forbidden_roots` (with the session's database folder and the
owner's real opencode data folder, whose database keeps provider and login secrets in plain text), `allowed_roots`
(the roots and the session's temporary folder, which a shell call's `Temp:` drive resolves to; a file tool's path is
joined to the agent folder), `protected_paths` (the policy and its hash record, the token file,
the relay's key file, the opencode binary, the global git file, the installation and the plugin roots) and
`model_clients`. The rendered permissions also deny writes under the forbidden roots, the protected paths and the
owner secrets, reads under the forbidden roots and the owner secrets (and `.env` files anywhere), `gh pr merge` and a
`git push` naming `main` or `master` by text. A path inside the session's folder is also rendered in the relative
form opencode matches it by. Outside the roots, `grep` and `glob` are stopped by `external_directory`. The owner's
`~/.claude` folder, and a second Claude home named by `CLAUDE_CONFIG_DIR`, are closed: denied to every read tool and
to `external_directory`, and refused inside a root, where `grep` and `glob` would reach them. Measured in a test home with a fake `~/.claude` and a fake second Claude home, each holding
a fake `.credentials.json` with a marker: `read` of it, `grep` of the folder and of the file, and `glob` in the
folder were all refused ("Permission denied: external_directory"), and the marker reached neither the model, nor
opencode's output, nor the bridge log (record `a4-claude-home-closed`). At every start the launcher copies
`feedback-targets.toml` and `model-mirrors.toml` from the session's Claude home (else `~/.claude`) into the home's
`registries/` folder, fresh each time, and names the copies to the plugins: `FEEDBACK_TARGETS_FILE` (unless the
policy names `feedback_targets_file`, which wins) and `MODEL_MIRRORS_FILE` (humblepowers' `refresh-models` reads it
before `~/.claude/model-mirrors.toml`). A registry the owner lacks is not copied and its variable is not set. The
copies are readable by the read tool and denied to writes. `APPDATA` and `LOCALAPPDATA` are folders of the home
(`roaming`, `local`), as in the test profile.

Credential modes:

- `none`: no push credential. The rendered git configuration includes the global file and then resets
  `credential.helper` to empty; `GIT_CONFIG_NOSYSTEM`, `GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=never` are set;
  `GIT_ASKPASS`, `SSH_ASKPASS`, `GIT_SSH_COMMAND` and `core.sshCommand` name a program that exits non-zero;
  `GH_TOKEN` and `GH_ENTERPRISE_TOKEN` hold the marker `toolframe-none`, so `gh` reads no keyring; the command-scope
  reset (`GIT_CONFIG_COUNT=1`, `credential.helper` empty) is read after every configuration file; `GH_CONFIG_DIR` is
  a fresh folder of the home; `GITHUB_TOKEN`, `SSH_AUTH_SOCK` and `GIT_SSH` are not passed. A push fails for want of
  a credential, and every `gh` call fails, reads of public repositories included. This is a rule against mistakes,
  not a boundary: a construct the guard rules do not read can clear these settings.
- `token`: the same, with a helper that answers the token file's token, passed to `gh` as `GH_TOKEN` and
  `GH_ENTERPRISE_TOKEN`. A test path in this version: every remote and host must be on a loopback address.
- `owner`: the owner's global git configuration and the system file the policy names (`git_system_config`, required),
  no `GH_TOKEN`. The rendered file resets `credential.helper` before including the owner's global file, so a helper
  of the system file is never called. A test path too.

In every profile the session's global git file resets `credential.helper` and ends with `credential.interactive =
false`, so git asks for no credential itself and never runs `GIT_ASKPASS` (measured: a push in `none` with stdin
closed fails at once with "unable to get password from user"); `GCM_INTERACTIVE=never` is set.

In every mode the included global file's `~/` paths (a signing key, a hooks folder) are rendered under the owner's
profile, since git reads `~` from the `HOME` the home moves.

## Owner setup for the `real` profile

Work in a real repository with a push credential waits for the separate-user wave. Until then daily use runs with
`credential = "none"`, in clones made for it. Each step says who acts.

1. Owner act: install the opencode 2.2.5 binary, uv and Python 3.14.3, then the launcher:
   `uv tool install --python 3.14.3 git+https://github.com/grimaldost/toolframe@<tag>`. The command lands outside the
   roots, the forbidden roots and `~/.claude`, in uv's own tool folders (`uv tool dir` prints where); never point
   `UV_TOOL_DIR` or `UV_TOOL_BIN_DIR` into `Documents/` or a daily clone, since a start refuses an installation under
   a forbidden root. To update the launcher and plugin copies, install a newer tag the same way
   (`uv tool install --force ...`) and run `toolframe setup` again, outside the session and outside `~/.claude`: it
   moves the plugins clone to the new pin and leaves the policy as it is.
2. Launcher act: `toolframe setup` makes `~/opencode-daily/` (or `--base`) with `daily/` (the roots), `home/`,
   `policy/`, `secrets/` and `tools/craft-collection/`: the plugins cloned (from `--source`, by default the public
   repository) at the commit the package's `pins.toml` names, each plugin's version checked against that table, and
   the environment of each plugin that is a Python project synced. The plugins land under one parent folder, outside
   the roots, the forbidden roots and `~/.claude`. It copies `rg.exe` into `tools/ripgrep/` from opencode's cache,
   else from PATH (see "ripgrep"); with none found it lists it as left: install ripgrep so `rg.exe` is on PATH, run
   `toolframe setup` again, and add to the policy the lines it prints.
3. Launcher act: setup writes `policy/policy.toml`, a daily policy with `profile = "real"`, `boundary = "same-user"`
   and `credential = "none"`, and with what it finds itself: `roots` (the `daily/` folder),
   `forbidden_roots` (`Documents/`, so a daily session reads none of the repositories or notes kept there, and
   Claude Code's temporary folder when it exists), `owner_secrets` (the whole `~/.config` folder, whose tool settings
   hold credentials, and the credential files that exist under the profile, by path; none is opened),
   `git_global_config` (`~/.gitconfig`, else `~/.config/git/config`, which the launcher reads and renders while the
   session cannot read it), `hosts`, `model_clients` (`fathom`, which runs paid model matrices, and `ant`, the account
   CLI), `plugin_roots`, `python`, `ripgrep` with `ripgrep_sha256`, and `opencode_bin`, so the policy says where the
   launcher finds the opencode binary (the `opencode` on PATH, or `--opencode-bin`; when none is found, setup leaves the field for the owner to fill in).
   It writes no `git_system_config`: in `none` git reads no system file (`GIT_CONFIG_NOSYSTEM`), and only `owner`, a
   loopback-only test path, needs one. git, uv and opencode are found on PATH by absolute entries only. It never
   overwrites an existing policy, it records only the text it has just written, and it stops at a plugins clone with
   local changes.
4. Owner act: name the models in the `[relay]` table setup wrote: `model`, the one a session starts with, and a table
   `[relay.prices."<model id>"]` for each one a session may use, with its two prices per million tokens (the input
   price is a cache write's, the dearest, since the reservation uses it) and the companies that may serve it
   (`providers`: the one whose credit pays). setup proposes no model. Then check what it filled in from `pins.toml`:
   the provider (`upstream`), the longest answer (`max_output_tokens`), and the spend ceilings in USD, `run_usd`,
   `day_usd` and `month_usd` (8, 10 and 25). A request is refused when its reservation, every byte of it counted as a
   token plus the longest answer, would pass a ceiling, so a ceiling close to what a session really costs cuts it in
   the middle: of 20 recorded tasks, one needed a run ceiling over four times its cost. setup records the policy
   without these values, so the first start shows them and asks for the typed confirmation. The policy also says where
   the provider key is kept (`[relay].key_file`, a file under `secrets/`, outside the roots). Read the first item of
   "What the launcher does not hold" before listing more secrets: `grep` and `glob` reach any owner secret the policy
   lists inside a root.
5. Owner act: give the provider key a credit limit at the provider, and put it alone in the key file. The limit caps
   spend through that key only. On OpenRouter with the owner's own provider key, set that key's "Shared capacity
   fallback" to "Never use shared capacity for any model on this provider" (by default OpenRouter bills a request that
   key cannot serve to the account's own credits), and turn on "Include BYOK usage in limit": it is off by default,
   and the limit then never counts that spending (read in OpenRouter's documentation, 2027-01-02).
6. Owner act: clone the tool repositories for daily use by HTTPS URL into `daily/`
   (`git clone https://github.com/<owner>/<repository>.git`), with no push credential. Update those clones outside
   the session (`git pull` from a normal terminal); a private repository does not fetch inside a session, since
   `none` holds no credential. Keep nested scratch clones in the session's `TEMP`.
7. Owner act: keep no unlocked GitHub key in the Windows ssh-agent or Pageant, and keep Claude Code's files in
   `~/.claude` (closed to the session); edit `feedback-targets.toml` and `model-mirrors.toml` there, since the
   session reads the copies made at its start.
8. Owner act: to use the searches of mantis-research, add the plugin and its server (see "Adding a Python plugin"),
   set `MANTIS_HOME` in your environment to an absolute path, and take the line
   `# session_env = ["MANTIS_HOME"]` of the policy out of its comment, where it stands above the first table. The folder
   must lie outside the plugin roots and the other folders the watch covers (step 6 of "What a start does"), and under
   one of the policy's `roots`: anywhere else the searches still write there, and the session cannot read the results. A
   folder beside the clones does, `~/opencode-daily/daily/mantis` written out in full, such as
   `C:/Users/<you>/opencode-daily/daily/mantis`; mantis-research makes it.
9. Launcher act: `toolframe record-policy --policy ~/opencode-daily/policy/policy.toml` records the policy's hash
   (`policy.toml.sha256`, with a copy of the text) after showing the file, or what changed since the last record, and
   the owner typing `record`. Record it again after every change to the policy; the first `toolframe run` after an
   edit offers the same confirmation, and a `real` start refuses a policy that was never recorded.
10. Launcher act: `cd` into a clone under `daily/`, then `toolframe run` (the policy and home setup made) checks,
   renders, runs the canary and starts opencode.
11. Launcher act: `toolframe status` shows the adapter's entries, losses and last decisions. To go back,
    close the session and start opencode or Claude Code as before; `uv tool uninstall toolframe` removes the command,
    and `~/opencode-daily/` can go to the Recycle Bin.

In `none` every `gh` call fails, reads of public repositories included, and skills that write outside the daily clones are refused unless their registries
name folders inside the roots: refresh-models' edits outside the clones are refused. The token, the branch protection
with no bypass and the tag ruleset are acts of the separate-user wave, for a machine account.

## Adding a Python plugin

`setup` installs four plugins. Another one that is a Python project (it holds a `pyproject.toml`, as convoy and
mantis-research do) is added by hand, outside a session and with none open. The commands are written for Git Bash, which
expands `~`; step 5 needs another window. The paths are `setup`'s; `<name>` is the plugin's folder.

1. Owner act: clone it at a version, beside the four, since a start refuses plugin roots that do not lie under one
   parent folder:
   `git clone --depth 1 --branch <tag> <url> ~/opencode-daily/tools/craft-collection/plugins/<name>`. That folder must
   hold `.claude-plugin/plugin.json` itself.
2. Owner act: add the line `/plugins/<name>/` to `~/opencode-daily/tools/craft-collection/.git/info/exclude`. The new
   folder lies inside the clone `setup` keeps, and without that line the next `toolframe setup` stops at a clone with
   local changes.
3. Owner act: sync its environment, `uv sync --frozen --project "<the plugin's folder>"`, with uv's default groups. A
   plugin without a `uv.lock` cannot be added. A start whose plugin is not synced is refused and prints this command
   (see step 8 of "What a start does").
4. Owner act: in `~/opencode-daily/policy/policy.toml`, add the plugin's folder to `plugin_roots`, and its MCP server to
   `mcp_servers` with the tools the session may call, for example `mcp_servers = { convoy = ["convoy_gate"] }`, above
   the `[relay]` table. The server's name is the one the plugin declares, in `.mcp.json` or under `mcpServers` in its
   manifest; a server not named there is left out with a `launcher: loss:` line. Calls to a tool listed here are not
   judged by the guard (see "MCP servers" above). A plugin that reads its data folder from a variable, such as
   `CONVOY_HOME`, needs that name in `session_env` too, and the searches of mantis-research refuse the start without
   `MANTIS_HOME` (step 8 of the owner setup).
5. Launcher act: from PowerShell or Windows Terminal,
   `toolframe record-policy --policy "$HOME/opencode-daily/policy/policy.toml"` shows the change, and the owner types
   `record`; or the next `toolframe run` asks the same. Git Bash's own window (mintty) is refused, since its streams are
   pipes; there, put `winpty` before the command.

The plugin's hooks run only when the policy's list has entries for its version (step 6 of "What a start does" says what
a start prints or refuses otherwise). The watch covers every file of the plugin's folder, its `.git` and `.venv`
included, so leave the folder alone while a session runs. To update it, close the session, fetch the new version's tag,
which the clone of step 1 does not hold (`git -C <folder> fetch --depth 1 origin tag <tag>`), check it out
(`git -C <folder> checkout <tag>`) and repeat step 3.

## harness-kit's opencode losses, measured against the launcher

Each loss id of harness-kit's opencode contract, marked carried (the launcher holds it as harness-kit did), changed
(held in another way, said how) or not carried.

| Loss id | Status | How |
|---|---|---|
| `plugin-load-failure-silent` | carried | the canary at each start refuses a start whose adapter did not load or does not run its entries |
| `config-write-drops-plugin-in-process` | changed | the file watcher is off; the rendered permissions deny writes under the home, its configuration included; a shell write is found by the 2 s watch, which stops the session |
| `later-plugin-rewrites-input` | carried | the rendered `plugin.use` statements load the adapter's plugin alone |
| `fetch-inside-execute` | carried | Code Mode's `execute` is switched off; every MCP server the policy's `mcp_servers` does not name is denied, and of a server it names, every tool its list does not name; a listed tool runs, and its calls are not judged by the guard (they pass as unknown tools and are only logged); `webfetch` and `websearch` still make requests the hooks do not judge |
| `no-origin-field` | not carried | the event still names no prompt's source; the launcher adds nothing here |
| `bare-start-without-plugin` | changed | a bare start of the rendered home loads the adapter, whose launch check refuses every call without the launcher's token; a configuration that does not list the adapter at all is still not caught |
| `prompt-origin-unproved` | not carried | as `no-origin-field` |
| `prompt-note-lost-keeps-earlier` | changed | the adapter's prompt mark refuses watched calls until a later prompt is recorded; the launcher adds nothing here |
| `facts-do-not-cross-runs` | not carried | what a continued session remembers is the plugins' own rule |
| `account-stores-reachable` | not carried | under `same-user` the session runs as the owner |
| `network-beside-proxy` | not carried | a client that ignores the proxy variables reaches the network |
| `shell-config-write-window` | carried | the 2 s watch, widened to the bridge files, the plugin roots and their `__pycache__` folders; a write restored within one poll is still unseen |
| `owner-typed-shell-unjudged` | not carried | a line typed with `!` in the interface fires no hook |
| `project-file-removes-plugin-in-bare-start` | changed | the launcher refuses a start with a project configuration and turns opencode's project layer off; a bare start is still exposed |
| `project-file-removes-plugin-after-switch` | changed | the project layer is off in launched sessions; a project switched to in the interface was not measured |

## What the launcher does not hold

- Documents and sound: the relay refuses a request that holds a PDF, another file, sound or video, and the session goes
  on without it or ends there. A provider bills a PDF by its pages, and a small file can hold hundreds, so no reservation
  made from its bytes covers it. An image passes, PNG, JPEG, WebP or GIF, at the detail `high` and no larger, and
  reserves 5,000 tokens beside its bytes, since a blank one of a thousand bytes is billed by its size. That covers the
  models of Anthropic, those of OpenAI from GPT-5.4 on and of Google from Gemini 3 on; an older one may bill more, and the
  ceiling then holds only once the answer settles.
- The variables stored in the owner's Windows account. In `real` the session inherits a closed list of variables, none of
  them a secret, so `env` and a script that prints its environment show no key the owner exported. Windows also keeps the
  account's own variables in the registry (`HKCU\Environment`), where every program of the account reads them: measured,
  a program started with an empty environment reads one, and the guard passes `reg query` and the PowerShell and Python
  forms. A key set with `setx` or in the system's dialog is within a session's reach: keep it in a file under an owner
  secret or a forbidden root instead, which the file tools and the commands the guard reads are refused.
- `grep` and `glob` inside the roots (measured): inside a folder that passes `external_directory`, a `grep` or a
  `glob` under a folder whose `grep` and `glob` are denied by path was not refused (it reached ripgrep): opencode keys
  their permission by the search, not by the folder. Outside the roots `external_directory` stops them (measured on
  the closed `~/.claude`). The launcher therefore refuses a forbidden root, a default owner secret and a second
  Claude home inside a root. An owner secret the policy lists inside a root is accepted: `read` of it is
  denied, and `grep` and `glob` can still read it. 2.2.5 has no `list` tool (measured: "No tool named list"), so its deny rules are inert.
- A `.env` file inside a root. Closed: `read` is denied any `.env` and `.env.*`, and the guard refuses a shell command
  it sees naming one to read it. Open: `grep` and `glob`, by the item above, a program that goes through a folder
  (`grep -r`, a script) or finds the name by itself, and the forms the guard does not see (the adapter's README lists
  them). A `real` start is not refused for it; it prints one line for each root that holds such files:
  `launcher: loss: the root <root> holds 2 .env files (<path>, <path>): ...`, with what can still read them. The line
  leaves out templates (`.env.example`, `.sample`, `.template`, `.dist`) and does not look inside `.git`, `.venv`,
  `node_modules` or `__pycache__`, nor through a link. The search stops after three seconds a root, the folders nearest
  the root first, and a line says so, as one does of folders that could not be opened. Keep real secrets out of the roots.
- Reads by shell programs: the rendered permissions reach the `read`, `grep`, `glob` and `list` tools only; a
  shell command (`cat`, `rg`, an interpreter) is judged by the guard rules where they read it, and the `skill` tool
  loads plugin skills by id whatever the read rules say.
- Anything a program the model writes does under the owner's account: reading the relay's key or the owner's
  credential stores, rewriting the ledger, or clearing the environment settings of the credential mode.
- A plugin agent's tool list, beyond the write tools: the rendered `permissions` come after the adapter's rules for
  the agent, so what they allow is open to it whatever its list says: `read` under the plugin roots, the session's
  temporary folder and, in `real`, the home's `registries/` copies, and a tool of an MCP server that the policy lists by
  name. In `real`, `shell`, `grep` and `glob` are also offered to an agent whose list lacks them; their calls stay
  denied by the agent's own rules.
- A write restored within one poll of the 2 s watch, a link put in the place of a rules file and removed again included.
- A hard link named like a rules file, made before the start: its text reaches the model whatever its other name (see
  "The repository's rules files").
- A program planted below the working folder: the start refuses such files only in the working folder and the
  folders above it up to the work tree's top. Measured with 2.2.5 and the policy's ripgrep on the session's PATH: a
  `grep` and a `glob` pointed at a subfolder holding a planted `rg.exe`, `rg.cmd` and `rg.bat` each found a file in
  that subfolder and ran none of the plants (they ran the `rg` on PATH). Only these two tools were measured from a
  subfolder; another program opencode might start there by bare name is not fenced.
- The planted-program fence beyond that: a program the model writes at the working folder during the session and
  starts at once (a `rg.exe`, then a `glob`) runs before the watch's next look, within one poll. Step 8's names are
  a fixed list taken from opencode 2.2.5's strings, with `.exe`, `.com`, `.bat` or `.cmd`: a program outside that
  list that opencode starts by bare name, such as a formatter or a language server if one were turned on (the
  rendered configuration turns on neither), is not fenced at all. Neither was measured.
- Writes in the home by other programs: the one check of the home's paths covers what the launcher itself writes or
  removes. The programs it starts before the session (uv's synced check, git's reads, the canary's opencode) write
  under the home's folders by their own rules, and the relay appends its log to `runs/<run>/` during the session;
  a link the session leaves deeper in the home is not looked for there.
