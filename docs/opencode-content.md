# Working form for plugin content in opencode 2.2.5

How a plugin package delivers skills, commands and agents to opencode, and how a skill reaches its own scripts. The
statements below were measured on opencode 2.2.5 on Windows 11 with the content probes (`probes/content/run.py`), in
isolated test homes against the local stub model. A statement marked "read" comes from reference copies of opencode's
source and documentation and was not measured.

The short form: **opencode does not scan a plugin package's folders.** A package that carries `skills/`, `commands/`
and `agents/` gets none of them listed by being installed. Each kind reaches opencode through one of four routes: the
package's entry registers it through the plugin API, a `skills` entry of the configuration names a folder, a config
directory holds it, or (skills only) a `.claude/skills` root holds it.

## Skills

A skill is a folder `<id>/SKILL.md` with `name` and `description` in its frontmatter, as in Claude Code. The skill's id
is its folder name. opencode lists a skill when one of these names it:

- a `skills` entry of the configuration, a folder that holds skill folders (an absolute path was measured; read: a URL
  also works, a relative path is taken from the working folder, and `~/` from the home folder);
- a config directory: `skills/` in opencode's configuration folder, or in a project's `.opencode/` folder (both
  measured; read: `skill/` also);
- a `.claude/skills` root under the home folder opencode is given (measured), unless the switch
  OPENCODE_DISABLE_CLAUDE_CODE_SKILLS is set, which removes every `.claude` root; a project-level `.claude/skills` and
  an `.agents/skills` root were not probed, so what they do is not recorded;
- the package entry, which registers the skill with `ctx.skill.transform` (an id, a name, a description, the path of
  the SKILL.md and its content).

What does not work: a package folder alone. With the entry installed and registering nothing, `skills/` beside it is not
listed (measured, condition `package-only` of `p2-listing`).

When a skill is named by a `.claude/skills` root and by one other route, it loads once: opencode keeps one entry per
skill id, in the listing and in the skill list the model is given. That was measured in four conditions, each with the
home's `.claude/skills` root as one of the two routes (`p2-double-load`); two routes that are not that root were not
recorded. Which route's copy is kept is not the order one would guess, so a package that also sits under a
`.claude/skills` root must not depend on it: a `skills` entry and a config directory won over the `.claude/skills` root,
and the `.claude/skills` root won over the entry's registration.

The model sees the skills as an `<available_skills>` block of its system prompt and loads one with the `skill` tool,
whose argument is `id`. Skills are scanned after plugin setup, so an entry that reports what is listed does it when the
first model request is built, not in `setup`.

opencode, run with that switch left out, reads the `.claude/skills` root under the home folder it is given (HOME and
USERPROFILE) and also the real user's `~/.claude/skills`, even with both moved into a test home. Tests and probes that
must not see the real skills set the switch.

## Commands

A command is a markdown file `commands/<name>.md` whose frontmatter holds `description` and whose body is the template;
`$ARGUMENTS` stands for the text after the command name (read: `$1`, `$2` for its words, and a `command/` folder is read
too). Commands are read from:

- a config directory: `commands/` in opencode's configuration folder or in a project's `.opencode/commands`;
- the entry, with `ctx.command.transform`: a name, a description and an `execute` function, so the template is code;
- the configuration's `commands` map (read, not measured).

`.claude/commands` is not read: a command placed there, with the switch left out, was not listed (`p2-double-load`).
Whether `opencode run` resolves a leading `/name` into a command is not recorded; only an unrecorded scratch run saw
the text sent as written. A command runs through the server's session API (`POST /api/session/<id>/command` with
`name` and `text`), and the expanded template, with `$ARGUMENTS` replaced, reached the model.

## Agents

An agent is a markdown file `agents/<name>.md`: `description` and `mode: subagent` in the frontmatter, the agent's system
prompt as the body. It is read from a config directory (`agents/` in the configuration folder or in
`.opencode/agents`; read: `agent/` too) or created by the entry: the agent editor of `ctx.agent.transform` has no `add`, and `update` of an
id that does not exist creates the agent (measured), with `description`, `mode` and `system` set.

`.claude/agents` is not read. A listed subagent appears in the description of the `subagent` tool, which names the
available subagents, and `opencode run --agent <name>` runs a session whose system prompt is the agent's body.

## Resources

When a skill loads, the `skill` tool returns its text, a line `Base directory for this skill: <folder>`, a note that
relative paths in the skill (`scripts/`, `references/`) are relative to that folder, and a sampled list of the skill's
files. Nothing in the text is expanded: `${CLAUDE_PLUGIN_ROOT}` stays as written, and the shell tool has no such variable
(it printed an empty value).

An entry can set it. A hook on the shell domain, `ctx.shell.hook("create.before", ...)`, may write
`event.env.CLAUDE_PLUGIN_ROOT`, and the variable then reached the main agent's `shell` tool (measured, `p2-resources`);
a subagent's shell and the `execute` tool were not recorded. The test
for the eight skill folders of the pinned craft-collection clone that name the variable is in `p2-resources`: with the
four plugins' `skills/` folders merged into one root and the variable set to it by the entry hook, every path the
skills' markdown builds from the variable resolved in the shell. Three things follow for a package:

- keep the layout `skills/<name>/` under the root the variable names, because some skills point at a sibling skill
  (`${CLAUDE_PLUGIN_ROOT}/skills/<sibling>/...`), which the skill's own folder does not reach;
- when plugins are merged into one package, skill folder names must be unique across them (none of the four collided);
- the variable is one value for the whole process, so a package that merges several plugins has one root, not one per
  plugin.

Without the hook a skill still reaches the files of its own folder by the base directory it is given, and two of the
skills say in their own text to fall back to the path relative to the file when the variable is not set.

## Installing the package

- A local folder: an entry of the configuration's `plugins` list, an absolute path, or one relative to the folder of the
  configuration file (not to the working folder), or the object form `{"package": <path>, "options": {...}}`, whose
  options reach the entry as `ctx.options`. `opencode plugin add` refuses a folder: it takes npm and Git specifiers only.
- Git: the specifier `git+file:///<path>/bare.git#<40-digit commit>::path:<subfolder>` installs the package in that
  subfolder at that commit, from a local bare repository, with no request outside the machine; the install lands in the
  cache of the opencode home. It works both as a `plugins` entry (installed when a session starts) and through
  `opencode plugin add`, which also writes the entry to the global configuration.

## Updates

`plugin list`, `plugin check` and `plugin update` see only the plugins a running server has loaded, so they are run with
`--server` against a server that has already handled a session; in `--standalone` mode they list nothing. A plugin pinned
to a commit always reports `current` and `update` says there is nothing to update. A plugin that follows a branch
reports `update available` after a new commit, and `plugin update` fetches it: afterwards the cache of the opencode home
held a second installed folder of the package, which held the file the new commit added, and the first installed folder
stayed beside it (measured, `p2-update-check`, which records the installed folders before and after). `plugin check`
then reported `current`, while a `plugin list` run straight after the update still showed the old version, so the
listing lags the installed folder. Whether the running server reloaded the new code was not checked. A local folder is
listed with the version `local` and is not a package plugin for `plugin check`.

## What is not covered

The user shell (`!`) and opencode's own self-update were not exercised here; the self-update would need a request outside
the stub, and the configuration of every probe home switches it off.
