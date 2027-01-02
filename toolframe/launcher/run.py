"""`run`: every start check in order, the render, the canary, the relay, then opencode under the 2 s watch.

Order: the policy and its recorded hash (a changed policy shown as a diff and recorded only after a confirmation typed
at a terminal); Git Bash and opencode's system configuration folder; the home folder, the working folder; the
policy's ripgrep (its SHA-256 the recorded one, outside every root and the home); the project configuration names; in
`real`, the layout of roots, forbidden roots, protected paths
and owner secrets; the plugin roots (one parent, no link or other reparse point under them or under the bridge
folder), then the removal of every `__pycache__` folder there; the MCP servers the policy's `mcp_servers` names,
each declared by a plugin root; each plugin's version against those the policy's list has entries for; when the
policy allows mantis-research's search, a `MANTIS_HOME` outside the watched folders; the home's folders; the home's
lock (one start per home: a second start in a home
whose start has not ended is refused here, before it removes or rewrites a file there), held until the start ends;
a ripgrep left in the home's own cache removed; the render;
each Python plugin's environment synced (checked with uv found on PATH outside every root, under the session's uv
variables); the repository checks under the rendered git configuration,
with git found the same way; no file named like a program the session starts by name (`programs.BARE_NAMES`) in the
working folder or a folder above it up to its work tree's top; the repository's rules files (`rules.find`), named in
the rendered configuration; the relay; the environment's secret names, then the launch token; the canary; opencode.

`plan` does everything up to the canary and returns what the start needs, so tests can read the environment and
the configuration a session would get without starting opencode.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from toolframe.launcher import (
    call as call_mod,
    canary,
    gitcheck,
    homewrite,
    plugincheck,
    programs,
    pyenv,
    render,
    rules,
    token,
    tree,
)
from toolframe.launcher import confirm as confirm_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher.family import Family
from toolframe.launcher.policy import INSTALLATION, Policy, Refused
from toolframe.launcher.relay import Relay, _lock, _unlock, read_key
from toolframe.launcher.result import denied_since
from toolframe.launcher.watch import Watch, project_candidates

EXIT_REFUSED = 3
EXIT_STOPPED = 4
# The one shell of a session: Git's on Windows, the system's elsewhere.
GIT_BASH = Path(r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else '/bin/bash')
BRIDGE = INSTALLATION / 'toolframe' / 'bridge'
HOME_LOCK = 'launcher.lock'
BRIDGE_LOG = 'bridge-log.jsonl'
# How long a call waits, once opencode ended, for the end of its output, which a program it left behind may hold open.
OUTPUT_S = 5.0
# The plugin and tool whose searches, paid for, write their runs under the folder `SEARCH_HOME` names, and without it at
# the root of the plugin's own code.
SEARCH_PLUGIN, SEARCH_TOOL, SEARCH_HOME = 'mantis-research', 'research', 'MANTIS_HOME'
# opencode's own log, in the session's data folder, and the two messages 2.2.5 writes about an MCP server there.
OPENCODE_LOG = Path('opencode') / 'log' / 'opencode.log'
MCP_CONNECTED, MCP_FAILED = 'mcp connected', 'mcp connect failed'
# What the launcher says of a server whose log does not end with it connected. opencode writes that a server
# failed only once its limit expires, and writes it again for one that connected and could not reconnect.
MCP_PENDING_SAID = 'had not connected when the session ended, so the session went without its tools'
MCP_FAILED_SAID = 'did not connect, so the session went without its tools'
MCP_LOST_SAID = 'connected and then could not reconnect, so the session went without its tools from then on'
# A `key=value` field of a log line; a quoted value is taken whole, so text it quotes gives no field.
LOG_FIELD = re.compile(r'(?<!\S)([\w.]+)=("(?:\\.|[^"\\])*"|\S*)')


@dataclass
class Plan:
    policy: Policy
    home: render.Home
    facts: render.Facts
    workdir: Path
    env: dict
    config: dict
    argv: list[str]
    relay: Relay | None = None
    removed: list[Path] = field(default_factory=list)
    repositories: list[dict] = field(default_factory=list)
    # (plugin, server) for every MCP server a plugin root declares and the policy's mcp_servers does not name.
    mcp_left_out: list[tuple[str, str]] = field(default_factory=list)
    # The lines saying which plugins' hook entries will not run (`plugincheck.check`).
    plugin_losses: list[str] = field(default_factory=list)
    # The working folder and the folders above it up to its work tree's top, where opencode starts programs.
    session_folders: list[Path] = field(default_factory=list)
    # The repository's rules files the configuration names, and those left out.
    rules: rules.Rules = field(default_factory=rules.Rules)
    # What another program asked for, when one started the session.
    call: call_mod.Call | None = None
    # The folders of the caller's PATH no program of a call is started from (`call.without_written`).
    path_left_out: list[str] = field(default_factory=list)
    # The home's lock, held from the plan until the start ends.
    lock: object = field(default=None, repr=False)

    def release(self) -> None:
        """Give the home back; a second call does nothing."""
        if self.lock is not None:
            _unlock(self.lock)
            self.lock = None


def _secrets(policy: Policy, facts: render.Facts) -> list[Path]:
    return render.owner_secrets(policy, facts) if policy.real else []


def check_bash(git_bash: Path) -> None:
    try:
        mode = os.stat(git_bash).st_mode
    except OSError:
        raise Refused(f'{the_bash()} is absent ({git_bash})') from None
    if not stat.S_ISREG(mode):
        raise Refused(f'{the_bash()} is not a regular file ({git_bash})')


def the_bash() -> str:
    return "Git Bash's bash.exe" if os.name == 'nt' else 'bash'


def check_system_folder(facts: render.Facts) -> Path:
    folder = facts.program_data / 'opencode'
    if folder.exists() or folder.is_symlink():
        raise Refused(f"opencode's system configuration folder exists ({folder}); opencode would read it last")
    return folder


def check_project_layer(workdir: Path) -> None:
    for path in project_candidates(workdir):
        if path.exists() or path.is_symlink():
            raise Refused(f'a project configuration is present: {path}')


def check_test_environment(pol: Policy, environ: dict) -> None:
    """In the test profile an environment path the launcher is given outside the test roots refuses the start."""
    for name in ('SESSION_WORKFLOW_GOVERNED_HOME',):
        value = environ.get(name)
        if value and not any(tree.within(Path(value), r) for r in pol.test_roots):
            raise Refused(f'{name} names {value}, outside the test roots')


def check_folders(pol: Policy, home_dir: Path, workdir: Path, facts: render.Facts) -> None:
    if not workdir.is_dir():
        raise Refused(f'the working folder {workdir} is not a folder')
    if not pol.real:
        if not any(tree.within(workdir, r) for r in pol.test_roots):
            raise Refused(f'the working folder {workdir} is outside the test roots')
        # The test roots bound working folders and roots; the rendered home may lie outside them, never inside one.
        for root in pol.written_roots:
            if tree.within(home_dir, root):
                raise Refused(f'the home {home_dir} lies inside the root {root}, where the session could change it')
        return
    for root in pol.forbidden_roots:
        if tree.within(workdir, root):
            raise Refused(f'the working folder {workdir} is under the forbidden root {root}')
    if not any(tree.within(workdir, r) for r in pol.roots):
        raise Refused(f'the working folder {workdir} is outside the roots')
    for root in pol.written_roots:
        if tree.within(home_dir, root):
            raise Refused(f'the home {home_dir} lies inside the root {root}, where the session could change it')
    protected = render.protected_paths(pol)
    guarded = [*pol.forbidden_roots, *protected, *_secrets(pol, facts), *render.claude_homes(facts)[1:]]
    for path in guarded:
        if tree.within(home_dir, path):
            raise Refused(f'the home {home_dir} lies under {path}, a forbidden root, protected path or owner secret')


def check_real_layout(pol: Policy, facts: render.Facts) -> None:
    protected = render.protected_paths(pol)
    for path in protected:
        for root in pol.written_roots:
            if tree.within(path, root):
                raise Refused(f'the protected path {path} lies inside the root {root}')
            if tree.within(root, path):
                raise Refused(f'the root {root} lies under the protected path {path}')
    closed = render.closed_owner_paths(facts)
    for root in pol.written_roots:
        # A policy-listed owner secret may lie inside a root (a .env file); a forbidden root, a default owner secret
        # and a second Claude home may not: inside a root grep and glob are not denied by folder.
        for path in closed:
            if tree.within(path, root):
                raise Refused(f'the owner secret {path} lies inside the root {root}, where grep and glob are not '
                              'denied by folder')
        for path in pol.forbidden_roots:
            if tree.within(path, root):
                raise Refused(f'the forbidden root {path} lies inside the root {root}, where grep and glob are not '
                              'denied by folder')
        if pol.state_dir is not None and tree.within(pol.state_dir, root):
            raise Refused(f'the relay state folder {pol.state_dir} lies inside the root {root}')
    guarded = [*pol.forbidden_roots, *render.owner_secrets(pol, facts), *closed]
    for folder in [*pol.plugin_roots, INSTALLATION]:
        for path in guarded:
            if tree.within(folder, path):
                raise Refused(f'{folder} lies under {path}, a forbidden root or an owner secret')
    for root in pol.roots:
        for path in [*render.owner_secrets(pol, facts), *closed]:
            if tree.within(root, path):
                raise Refused(f'the root {root} lies under the owner secret {path}')
    if pol.feedback_targets_file is not None and not any(tree.within(pol.feedback_targets_file, r) for r in pol.roots):
        raise Refused(f'feedback_targets_file {pol.feedback_targets_file} lies outside the roots')
    if pol.credential in ('token', 'owner'):
        for host in pol.hosts:
            if not policy_mod.is_loopback_host(host):
                raise Refused(f'credential {pol.credential!r} is the test path, and hosts names {host}, which is not '
                              'a loopback host')


def check_plugin_roots(pol: Policy, environ: dict | None = None) -> list[Path]:
    parents = {tree.norm(Path(r).parent) for r in pol.plugin_roots}
    if len(parents) != 1:
        raise Refused('the plugin roots do not lie under one parent folder')
    for root in pol.plugin_roots:
        if not (Path(root) / '.claude-plugin' / 'plugin.json').is_file():
            raise Refused(f'the plugin root {root} holds no .claude-plugin/plugin.json')
    for folder in [*pol.plugin_roots, BRIDGE]:
        found = tree.reparse_points(folder)
        if found:
            raise Refused(f'a link, junction or other reparse point lies under {folder}: {found[0]}')
    removed = []
    for folder in [*pol.plugin_roots, BRIDGE]:
        removed += tree.remove_pycache(folder)
    return removed


def ripgrep_refusal(ripgrep: Path, digest: str, roots: tuple[Path, ...], home_dir: Path) -> str | None:
    """Why a start refuses the ripgrep copy `ripgrep` (its SHA-256 not `digest`, inside one of `roots`, inside the
    home), or None. The start and `status` both ask this."""
    problem = policy_mod.ripgrep_problem(ripgrep, digest)
    if problem:
        return problem
    for root in roots:
        if tree.within(ripgrep, root):
            return f'the ripgrep copy {ripgrep} lies inside the root {root}, where a session can write it'
    if tree.within(ripgrep, home_dir):
        return f'the ripgrep copy {ripgrep} lies inside the home {home_dir}, which a session can change'
    return None


def check_ripgrep(pol: Policy, home_dir: Path) -> None:
    """The policy's ripgrep: the copy whose SHA-256 the policy records, outside every root and outside the home."""
    if pol.ripgrep is None:
        return
    refusal = ripgrep_refusal(pol.ripgrep, pol.ripgrep_sha256, pol.written_roots, home_dir)
    if refusal:
        raise Refused(refusal)


# opencode looks for `rg` here when PATH holds none; a session can write the home's cache.
SESSION_RIPGREP = Path('xdg') / 'cache' / 'opencode' / 'bin'


def clear_session_ripgrep(home: render.Home) -> list[Path]:
    """Remove a ripgrep left in the session's own cache, so a session never runs one the launcher did not check. A
    link, junction or other reparse point on the way to it refuses the start (`homewrite`)."""
    folder = home.dir / SESSION_RIPGREP
    removed = []
    for name in ('rg', *(f'rg{ext}' for ext in programs.RUNNABLE)):
        path = folder / name
        if homewrite.unlink(home.dir, path):
            removed.append(path)
    return removed


def check_python_plugins(pol: Policy, environ: dict, session: dict) -> None:
    """Each Python plugin's environment synced, checked with the launcher's PATH and the session's uv variables."""
    for root in pol.plugin_roots:
        pyenv.check_synced(Path(root), pyenv.check_environment(environ, session), roots=pol.written_roots)


def read_content(pol: Policy) -> list[dict]:
    """The content of each plugin root, read as the adapter reads it; a root it cannot read is left out."""
    # Imported here, after the command line has turned bytecode writing off.
    from toolframe.bridge import content

    found = []
    for root in pol.plugin_roots:
        try:
            found.append(content.read_plugin(Path(root)))
        except content.ContentError:
            continue
    return found


def check_mcp_servers(pol: Policy, plugins: list[dict]) -> list[tuple[str, str]]:
    """The MCP servers the plugin roots declare that the policy's `mcp_servers` leaves out, as (plugin, server);
    refused when the policy names a server no plugin root declares. `plugins` is the roots' content."""
    declared = [(plugin['name'], server['name']) for plugin in plugins for server in plugin['mcp_servers']]
    names = {server for _, server in declared}
    for name in pol.mcp_servers:
        if name not in names:
            raise Refused(f'the policy field mcp_servers names {name}, an MCP server no plugin root declares')
    return [(plugin, server) for plugin, server in declared if server not in pol.mcp_servers]


def watched_folders(pol: Policy, config_dir: Path, facts: render.Facts) -> list[Path]:
    """The folders whose every file the watch covers."""
    return [config_dir, BRIDGE, *pol.plugin_roots, facts.program_data / 'opencode']


def check_search_home(pol: Policy, plugins: list[dict], environ: dict, watched: list[Path]) -> None:
    """Refused when the policy allows mantis-research's search and `MANTIS_HOME` would not take its runs out of the
    watched folders: not in `session_env`, without an absolute path on a drive letter in the launcher's environment, or
    naming a folder in one of `watched`, links followed. A folder that does not exist yet is a right one: the plugin
    makes it."""
    allowed = [tool for plugin in plugins if plugin['name'] == SEARCH_PLUGIN for server in plugin['mcp_servers']
               for tool in pol.mcp_servers.get(server['name'], ())]
    if not any(tool == '*' or tool.lower() == SEARCH_TOOL for tool in allowed):
        return
    why = (f'the policy allows the {SEARCH_TOOL} tool of {SEARCH_PLUGIN}, which writes its runs under {SEARCH_HOME} '
           '(without it in its own plugin folder, where the first file ends the session, the search already paid)')
    wanted = f'an absolute path of a folder outside the plugin roots and the other folders the watch covers'
    if SEARCH_HOME not in {name.upper() for name in pol.session_env}:
        line = json.dumps([*pol.session_env, SEARCH_HOME])
        raise Refused(f'{why}, and session_env does not list it: put session_env = {line} above the first table of the '
                      f'policy, and set {SEARCH_HOME} to {wanted}')
    value = next((given for name, given in environ.items() if name.upper() == SEARCH_HOME), None)
    if not value:
        state = 'not set' if value is None else 'empty'
        raise Refused(f"{why}, and it is {state} in the launcher's environment: set it to {wanted}")
    if not Path(value).is_absolute() or not tree.ROOTED.match(value):
        raise Refused(f"{why}, and its value '{value}' is not an absolute path that {tree.ROOTED_WORDS}: set it "
                      f'to {wanted}')
    for folder in watched:
        if any(tree.within(path, base) for path in (value, tree.real(value)) for base in (folder, tree.real(folder))):
            raise Refused(f'{why}, and it is {value}, in {folder}, which the watch covers: set it to {wanted}')


def lock_home(home: render.Home):
    """The home's lock, an open handle; Refused when another start holds it."""
    path = homewrite.check(home.dir, home.dir / HOME_LOCK)
    try:
        return _lock(path)
    except Refused:
        raise Refused(f'another start holds the home {home.dir} (its lock {path}); one session runs in a home at a '
                      'time') from None


def new_run_id() -> str:
    return f'{time.strftime("%Y%m%dT%H%M%S")}-{uuid.uuid4().hex[:6]}'


def check_policy_record(pol: Policy, confirm: Callable[[str], None] | None = None) -> None:
    """The policy's hash against its record. A changed policy is shown as a diff of what changed and recorded only
    after the person confirms it at a terminal (`confirm` refuses otherwise); the bytes recorded are the ones read."""
    if not policy_mod.changed(pol):
        policy_mod.check_recorded(pol)
        return
    diff = policy_mod.change(pol.path, pol.data)
    if confirm is None:
        confirm_mod.at_terminal(diff, record=str(policy_mod.hash_record(pol.path)))
    else:
        confirm(diff)
    policy_mod.record_bytes(pol.path, pol.data)


def plan(policy_file: Path, home_dir: Path, workdir: Path, args: list[str], environ: dict,
         *, git_bash: Path = GIT_BASH, start_relay: bool = True, confirm: Callable[[str], None] | None = None,
         call: call_mod.Call | None = None) -> Plan:
    pol = policy_mod.load(policy_file, environ)
    check_policy_record(pol, confirm)
    path_left_out: list[str] = []
    if call is not None:
        pol = call_mod.apply(pol, call, Path(os.path.realpath(workdir)))
        args = call_mod.arguments(pol.relay.model)
        environ, path_left_out = call_mod.without_written(environ, pol.written_roots)
    check_bash(git_bash)
    facts = render.owner_facts(environ, git_bash)
    check_system_folder(facts)
    home_dir = Path(os.path.abspath(home_dir))
    tree.check_form(home_dir, 'the home')
    workdir = Path(os.path.realpath(workdir))
    check_folders(pol, home_dir, workdir, facts)
    check_ripgrep(pol, home_dir)
    if not pol.real:
        check_test_environment(pol, environ)
    check_project_layer(workdir)
    if pol.real:
        check_real_layout(pol, facts)
        for folder in render.model_forbidden(render.Home(home_dir, 'x'), facts):
            if tree.within(workdir, folder):
                raise Refused(f'the working folder {workdir} is under the forbidden root {folder}')
    removed = check_plugin_roots(pol, environ)
    plugins = read_content(pol)
    mcp_left_out = check_mcp_servers(pol, plugins)
    plugin_losses = plugincheck.check(pol)
    config_dir = render.Home(home_dir, 'x').config_dir
    check_search_home(pol, plugins, environ,
                      [*watched_folders(pol, config_dir, facts), *project_candidates(workdir)])
    home = render.Home(home_dir, new_run_id()).create()
    lock = lock_home(home)
    relay = None
    try:
        clear_session_ripgrep(home)
        # The adapter writes its options file at its setup; an earlier one is removed, so that write is always new.
        homewrite.unlink(home.dir, home.options)
        git_global = render.write_git(pol, home, facts)
        if pol.relay.upstream is not None:
            relay = Relay(upstream=pol.relay.upstream, key=read_key(pol.relay.key_file),
                          ceilings={'run': pol.relay.run_usd, 'day': pol.relay.day_usd, 'month': pol.relay.month_usd},
                          prices=pol.relay.prices, max_output_tokens=pol.relay.max_output_tokens, state=pol.state_dir,
                          run=home.run, run_id=home.run_id, providers=pol.relay.providers,
                          output_caps=pol.relay.output_caps,
                          **(call.relay_options(pol.relay) if call is not None else {}))
            url = relay.url
            key = (render.CAPABILITY_ENV, relay.capability)
        else:
            url = pol.relay.endpoint
            key = (render.STUB_KEY_ENV, render.FAKE_KEY)
    except BaseException:
        _unlock(lock)
        raise
    try:
        try:
            env, exempt = render.session_env(pol, home, facts, environ, proxy=url, provider_key=key,
                                             git_global=git_global)
        except render.RegistriesError as exc:
            raise Refused(f'the registries folder cannot be made fresh: {exc}') from exc
        check_python_plugins(pol, environ, env)
        repositories = gitcheck.check(pol, workdir, env)
        render.check_secret_names(env, exempt)
        value = token.new()
        token.write(home.data, value, home=home.dir)
        env[token.ENV] = value
        options = render.plugin_options(pol, home, facts, token.digest(value))
        top = gitcheck.work_tree_top(workdir, env)
        where = programs.session_folders(workdir, top)
        programs.check_planted(where)
        folders = [Path(workdir)] + ([top] if top is not None and not tree.within(top, workdir) else [])
        repository_rules = rules.find(pol, home, facts, folders, render.permissions(pol, home, facts, folders))
        config = render.opencode_config(pol, home, facts, url, options, folders,
                                        render.read_only_agents(plugins), repository_rules.instructions)
        render.write_config(home.config, config, home=home.dir)
        render.write_service_settings(home)
        # Rendered fresh at every start, so the watch's baseline is the rendered state.
        render.write_fresh(home.rules, '', home=home.dir)
    except BaseException:
        if relay is not None:
            relay.stop()
        _unlock(lock)
        raise
    return Plan(policy=pol, home=home, facts=facts, workdir=workdir, env=env, config=config,
                argv=[str(pol.opencode_bin), *args], relay=relay, removed=removed, repositories=repositories,
                mcp_left_out=mcp_left_out, plugin_losses=plugin_losses, session_folders=where, rules=repository_rules,
                call=call, path_left_out=path_left_out, lock=lock)


def env_file_notices(pol: Policy) -> list[str]:
    """One line for each root of a `real` policy that holds `.env` files, and one for each root not searched whole. The
    start is not refused: opencode cannot deny `grep` and `glob` by folder, so what is left open is said."""
    lines = []
    for root in pol.roots if pol.real else ():
        held, unopened, whole = tree.env_files(root)
        if held:
            named = ', '.join(str(path) for path in held[:3]) + (f' and {len(held) - 3} more' if len(held) > 3 else '')
            many = f'{len(held)} .env files' if len(held) > 1 else 'a .env file'
            them, one = ('them', 'one') if len(held) > 1 else ('it', 'it')
            lines.append(f'launcher: loss: the root {root} holds {many} ({named}): the read tool and a '
                         f"shell command the guard sees naming {one} to read it are refused, but opencode's grep and "
                         f'glob, and a program that goes through a folder or finds the name by itself, can still read '
                         f'{them} (not looked at: the folders {", ".join(sorted(tree.NOT_SEARCHED))})')
        if unopened or not whole:
            why = [f'{unopened} folder{"s" if unopened > 1 else ""} could not be opened'] if unopened else []
            why += [] if whole else ['the search stopped after a few seconds']
            lines.append(f'launcher: loss: the root {root} was not searched whole for .env files: {"; ".join(why)}')
    return lines


def notices(found: Plan) -> list[str]:
    """The lines a start prints before the canary: the repository's rules files, each MCP server left out, each plugin
    whose hook entries will not run, opencode's search without ripgrep, a Python formatter without uvx, and the `.env`
    files inside the roots. Their
    names come from files a repository, a plugin or the list carries, so each line is shown with its control and format
    characters escaped (`policy.shown`)."""
    lines = rules.lines(found.rules.instructions, found.rules.notes, found.rules.left_out)
    lines += [f'launcher: loss: the MCP server {server} of {plugin} is left out: the policy field mcp_servers does not '
              'name it' for plugin, server in found.mcp_left_out]
    lines += found.plugin_losses
    search = programs.ripgrep_notice(found.policy.ripgrep, found.env)
    if search:
        lines.append(search)
    formatter = programs.formatter_notice(found.policy.plugin_roots, found.env)
    if formatter:
        lines.append(formatter)
    lines += [f'launcher: loss: {folder} is left out of PATH: a session can write there, so its programs are not run'
              for folder in found.path_left_out]
    lines += env_file_notices(found.policy)
    return [policy_mod.shown(line) for line in lines]


def log_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def unconnected_servers(log: Path, since: int, allowed: dict) -> dict[str, str]:
    """What to say of each server of `allowed` that opencode's log, past its first `since` bytes (an earlier
    session's lines), does not end with connected: a failure, a lost connection, or no outcome yet. Nothing is said
    with no log to read, or when that part of it holds no line of opencode's server: a run such as `--help` starts no
    session."""
    outcomes: dict[str, list[str]] = {server: [] for server in allowed}
    served = False
    try:
        with open(log, 'rb') as handle:
            # A log shorter than it was is a new one, read whole.
            handle.seek(since if handle.seek(0, os.SEEK_END) >= since else 0)
            for raw in handle:
                fields: dict[str, str] = {}
                for key, value in LOG_FIELD.findall(raw.decode('utf-8', errors='replace').rstrip('\r\n')):
                    fields.setdefault(key, value.strip('"'))
                served = served or fields.get('role') == 'server'
                if fields.get('message') in (MCP_CONNECTED, MCP_FAILED) and fields.get('server') in outcomes:
                    outcomes[fields['server']].append(fields['message'])
    except OSError:
        return {}
    if not served:
        return {}
    said = {}
    for server, seen in outcomes.items():
        if not seen:
            said[server] = MCP_PENDING_SAID
        elif seen[-1] == MCP_FAILED:
            said[server] = MCP_LOST_SAID if MCP_CONNECTED in seen else MCP_FAILED_SAID
    return said


def say_loss(found: Plan, line: str) -> None:
    """Print a line, and keep it in the result of a call when it says what the session goes without."""
    print(line, file=sys.stderr, flush=True)
    if found.call is not None and found.call.result is not None:
        found.call.result.loss(line)


def warn_unconnected(found: Plan, log: Path, since: int) -> None:
    """One line for each allowed MCP server the session did not end connected to, printed when the session has
    ended, since a line printed over the interface is lost."""
    for server, said in unconnected_servers(log, since, found.policy.mcp_servers).items():
        say_loss(found, f'launcher: loss: the MCP server {server} {said} (opencode\'s log: {log})')


def canary_config(found: Plan) -> dict:
    """The canary's copy of the session's configuration: its own data folder, its folders in `allowed_roots`, and no
    rules file, whose text opencode would keep in the canary's folder."""
    config = json.loads(json.dumps(found.config))
    config.pop('instructions', None)
    options = config['plugins'][0]['options']
    data = found.home.canary / 'data'
    token.write(data, found.env[token.ENV], home=found.home.dir)
    options['data_folder'] = render.posix(data)
    # The canary rule lives in the runner; the guarded routing sends the canary's calls there even when no listed
    # entry watches `shell` (a test start whose plugins have no rows on the list).
    options['real_guard'] = True
    options['allowed_roots'] = [*options.get('allowed_roots', []), render.posix(found.home.canary / 'work'),
                                render.posix(found.home.canary / 'tmp')]
    return config


def watched(found: Plan) -> Watch:
    folders = watched_folders(found.policy, found.home.config_dir, found.facts)
    return Watch(folders, [*project_candidates(found.workdir),
                           *programs.planted_candidates(found.session_folders or [found.workdir])],
                 strayed=functools.partial(rules.strayed, found.rules))


def evidence(found: Plan, **fields) -> None:
    path = found.home.run / 'launch.json'
    try:
        current = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        current = {}
    current.update(fields)
    homewrite.write(found.home.dir, path, json.dumps(current, indent=2, default=str) + '\n')


def _stopped(found: Plan, watch: Watch, change: str | None) -> int:
    """End a start the watch stopped before the session's opencode ran."""
    watch.stop()
    if found.relay is not None:
        found.relay.stop()
    evidence(found, stopped=change)
    say_stopped(change)
    if found.call is not None and found.call.result is not None:
        found.call.result.refuse(f'stopped before the session opened: {change}')
    return EXIT_STOPPED


def start(found: Plan) -> int:
    """The canary, then opencode under the watch; the home is given back when the start ends, however it ends."""
    try:
        return _start(found)
    finally:
        found.release()


def say_stopped(change: str | None) -> None:
    """The line that says what stopped the session: it names a file the session may have made, so it is escaped."""
    print(policy_mod.shown(f'launcher: stopped: {change}'), file=sys.stderr, flush=True)


def _start(found: Plan) -> int:
    evidence(found, run_id=found.home.run_id, profile=found.policy.profile, workdir=str(found.workdir),
             env_names=sorted(found.env), removed_pycache=[str(p) for p in found.removed],
             repositories=found.repositories, argv=found.argv,
             mcp_left_out=[{'plugin': plugin, 'server': server} for plugin, server in found.mcp_left_out],
             plugin_losses=found.plugin_losses,
             ripgrep=str(found.policy.ripgrep) if found.policy.ripgrep else None,
             rules=found.rules.instructions, rules_notes=list(found.rules.notes),
             rules_left_out=list(found.rules.left_out))
    for line in notices(found):
        say_loss(found, line)
    # The baseline is the state before the canary, and the watch runs while it does: a change made while the canary
    # runs stops the start as one made during the session does.
    watch = watched(found).start()
    # The canary writes its folders, configuration, stub log and output under its own folder of the home.
    homewrite.check_tree(found.home.dir, found.home.canary)
    result = canary.run(binary=found.policy.opencode_bin, config=canary_config(found), folder=found.home.canary,
                        env=found.env, model=found.policy.relay.model,
                        write_config=functools.partial(render.write_config, home=found.home.dir),
                        abort=watch.changed)
    evidence(found, canary=result)
    if watch.changed.is_set():
        return _stopped(found, watch, watch.change)
    if not result['ok']:
        watch.stop()
        if found.relay is not None:
            found.relay.stop()
        raise Refused(result['reason'])
    # opencode reads the rules files as it starts, which may be before the watch's next look.
    change = watch.strayed()
    if change:
        return _stopped(found, watch, change)
    if found.relay is not None:
        found.relay.start()
    log = Path(found.env['XDG_DATA_HOME']) / OPENCODE_LOG
    since = log_size(log)
    if found.call is not None:
        return _run_call(found, found.call, watch, log, since)
    proc = subprocess.Popen(found.argv, cwd=str(found.workdir), env=found.env)
    try:
        while True:
            try:
                code = proc.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            if watch.changed.is_set():
                canary.kill_tree(proc)
                proc.wait(timeout=60)
                evidence(found, stopped=watch.change)
                say_stopped(watch.change)
                return EXIT_STOPPED
    finally:
        watch.stop()
        if found.relay is not None:
            found.relay.stop()
        warn_unconnected(found, log, since)
    evidence(found, exit_code=code)
    return code


def _pass_output(source, result) -> None:
    """Write each line opencode prints on as it came, and show it to `result`."""
    try:
        sys.stdout.flush()
        out = sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):
        out = None
    for line in iter(source.readline, b''):
        result.event(line)
        while line and out is not None:
            try:
                # Not by `sys.stdout`: its lock, held while nobody reads, would end the launcher with an error.
                line = line[os.write(out, line):]
            except OSError:  # nobody reads it any more; the session goes on
                out = None


def last_look(watch: Watch) -> str | None:
    """What changed by the end of a session: what the watch saw, or sees in one more look."""
    if watch.changed.is_set():
        return watch.change
    try:
        return watch.check()
    except Exception as error:  # noqa: BLE001 - a look that fails says nothing held
        return f'the watch failed: {type(error).__name__}: {error}'


def _at_end(result, step: Callable, *given):
    """One step of the end of a call. A step that fails is said, and keeps no other from running: the session was paid
    for, and its result must still be closed."""
    try:
        return step(*given)
    except Exception as error:  # noqa: BLE001 - see above
        line = f'loss: a step of the end failed: {getattr(step, "__name__", "step")}: {type(error).__name__}: {error}'
        if result is not None:
            result.loss(line)
        with contextlib.suppress(Exception):
            print(policy_mod.shown(f'launcher: {line}'), file=sys.stderr, flush=True)
        return None


def _run_call(found: Plan, call: call_mod.Call, watch: Watch, log: Path, since: int) -> int:
    """opencode for a call: the task is its standard input, and nothing it started outlives it."""
    result, bridge_log = call.result, found.home.data / BRIDGE_LOG
    bridge_since, change, reader, family, code = log_size(bridge_log), None, None, None, None
    try:
        try:
            task = open(call.task, 'rb')
        except OSError as error:
            raise Refused(f'the task {call.task} cannot be read any more: {type(error).__name__}') from None
        with task:
            family = Family(found.argv, cwd=str(found.workdir), env=found.env, stdin=task,
                            stdout=subprocess.PIPE if result is not None else None)
        if result is not None:
            result.opened = True
            reader = threading.Thread(target=_pass_output, args=(family.child.stdout, result), daemon=True)
            reader.start()
        while code is None:
            try:
                code = family.child.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                if watch.changed.is_set():
                    change = watch.change
                    family.end()
                    code = family.child.wait(timeout=60)
        if reader is not None:
            reader.join(OUTPUT_S)
    finally:
        if family is not None:
            _at_end(result, family.end)
        if reader is not None:
            reader.join(OUTPUT_S)
        _at_end(result, watch.stop)
        if found.relay is not None:
            _at_end(result, found.relay.stop)
        _at_end(result, warn_unconnected, found, log, since)
        if result is not None and family is not None:
            late = None if change is not None else last_look(watch)
            if late is not None:
                result.loss(f'loss: a watched file changed as the session ended: {late}')
            refused = _at_end(result, denied_since, bridge_log, bridge_since) or []
            if not result.end(code, guard=change, refused=refused, confined=found.policy.real and late is None):
                print(policy_mod.shown(f'launcher: loss: the result {result.path} could not be written at the end: it '
                                       'says less than what happened and was spent'), file=sys.stderr, flush=True)
    if change is not None:
        _at_end(None, functools.partial(evidence, found, stopped=change))
        say_stopped(change)
        return EXIT_STOPPED
    _at_end(None, functools.partial(evidence, found, exit_code=code))
    return code
