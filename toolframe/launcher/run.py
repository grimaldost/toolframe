"""`run`: every start check in order, the render, the canary, the relay, then opencode under the 2 s watch.

Order: the policy and its recorded hash (a changed policy shown as a diff and recorded only after a confirmation typed
at a terminal); Git Bash and opencode's system configuration folder; the home folder, the working folder; the
policy's ripgrep (its SHA-256 the recorded one, outside every root and the home); the project configuration names; in
`real`, the layout of roots, forbidden roots, protected paths
and owner secrets; the plugin roots (one parent, no link or other reparse point under them or under the bridge
folder), then the removal of every `__pycache__` folder there; the MCP servers the policy's `mcp_servers` names,
each declared by a plugin root; the home's folders; the home's lock (one start per home: a second start in a home
whose start has not ended is refused here, before it removes or rewrites a file there), held until the start ends;
a ripgrep left in the home's own cache removed; the render;
each Python plugin's environment synced (checked with uv found on PATH outside every root, under the session's uv
variables); the repository checks under the rendered git configuration,
with git found the same way; no file named like a program the session starts by name (`programs.BARE_NAMES`) in the
working folder or a folder above it up to its work tree's top; the relay; the environment's secret names, then the launch token; the canary; opencode.

`plan` does everything up to the canary and returns what the start needs, so tests can read the environment and
the configuration a session would get without starting opencode.
"""

from __future__ import annotations

import functools
import json
import os
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from toolframe.launcher import (
    canary,
    gitcheck,
    homewrite,
    programs,
    pyenv,
    render,
    token,
    tree,
)
from toolframe.launcher import confirm as confirm_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher.policy import INSTALLATION, Policy, Refused
from toolframe.launcher.relay import Relay, _lock, _unlock, read_key
from toolframe.launcher.watch import Watch, project_candidates

EXIT_REFUSED = 3
EXIT_STOPPED = 4
GIT_BASH = Path(r'C:\Program Files\Git\bin\bash.exe')
BRIDGE = INSTALLATION / 'toolframe' / 'bridge'
HOME_LOCK = 'launcher.lock'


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
    # The working folder and the folders above it up to its work tree's top, where opencode starts programs.
    session_folders: list[Path] = field(default_factory=list)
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
        raise Refused(f"Git Bash's bash.exe is absent ({git_bash})") from None
    if not stat.S_ISREG(mode):
        raise Refused(f"Git Bash's bash.exe is not a regular file ({git_bash})")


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
        for root in pol.test_roots:
            if tree.within(home_dir, root):
                raise Refused(f'the home {home_dir} lies inside the root {root}, where the session could change it')
        return
    for root in pol.forbidden_roots:
        if tree.within(workdir, root):
            raise Refused(f'the working folder {workdir} is under the forbidden root {root}')
    if not any(tree.within(workdir, r) for r in pol.roots):
        raise Refused(f'the working folder {workdir} is outside the roots')
    for root in pol.roots:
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
        for root in pol.roots:
            if tree.within(path, root):
                raise Refused(f'the protected path {path} lies inside the root {root}')
            if tree.within(root, path):
                raise Refused(f'the root {root} lies under the protected path {path}')
    closed = render.closed_owner_paths(facts)
    for root in pol.roots:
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
    refusal = ripgrep_refusal(pol.ripgrep, pol.ripgrep_sha256, pol.start_roots, home_dir)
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
        pyenv.check_synced(Path(root), pyenv.check_environment(environ, session), roots=pol.start_roots)


def check_mcp_servers(pol: Policy) -> list[tuple[str, str]]:
    """The MCP servers the plugin roots declare that the policy's `mcp_servers` leaves out, as (plugin, server);
    refused when the policy names a server no plugin root declares. The roots are read as the adapter reads them."""
    # Imported here, after the command line has turned bytecode writing off.
    from toolframe.bridge import content

    declared: list[tuple[str, str]] = []
    for root in pol.plugin_roots:
        try:
            plugin = content.read_plugin(Path(root))
        except content.ContentError:
            continue
        declared += [(plugin['name'], server['name']) for server in plugin['mcp_servers']]
    names = {server for _, server in declared}
    for name in pol.mcp_servers:
        if name not in names:
            raise Refused(f'the policy field mcp_servers names {name}, an MCP server no plugin root declares')
    return [(plugin, server) for plugin, server in declared if server not in pol.mcp_servers]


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
         *, git_bash: Path = GIT_BASH, start_relay: bool = True, confirm: Callable[[str], None] | None = None) -> Plan:
    pol = policy_mod.load(policy_file, environ)
    check_policy_record(pol, confirm)
    check_bash(git_bash)
    facts = render.owner_facts(environ, git_bash)
    check_system_folder(facts)
    home_dir = Path(os.path.abspath(home_dir))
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
    mcp_left_out = check_mcp_servers(pol)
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
                          run=home.run, run_id=home.run_id)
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
        config = render.opencode_config(pol, home, facts, url, options, folders)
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
                mcp_left_out=mcp_left_out, session_folders=where, lock=lock)


def notices(found: Plan) -> list[str]:
    """The lines a start prints before the canary: each MCP server left out, and opencode's search without ripgrep."""
    lines = [f'launcher: loss: the MCP server {server} of {plugin} is left out: the policy field mcp_servers does not '
             'name it' for plugin, server in found.mcp_left_out]
    search = programs.ripgrep_notice(found.policy.ripgrep, found.env)
    if search:
        lines.append(search)
    return lines


def canary_config(found: Plan) -> dict:
    """The canary's copy of the session's configuration: its own data folder, its folders in `allowed_roots`."""
    config = json.loads(json.dumps(found.config))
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
    folders = [found.home.config_dir, BRIDGE, *found.policy.plugin_roots, found.facts.program_data / 'opencode']
    return Watch(folders, [*project_candidates(found.workdir),
                           *programs.planted_candidates(found.session_folders or [found.workdir])])


def evidence(found: Plan, **fields) -> None:
    path = found.home.run / 'launch.json'
    try:
        current = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        current = {}
    current.update(fields)
    homewrite.write(found.home.dir, path, json.dumps(current, indent=2, default=str) + '\n')


def start(found: Plan) -> int:
    """The canary, then opencode under the watch; the home is given back when the start ends, however it ends."""
    try:
        return _start(found)
    finally:
        found.release()


def _start(found: Plan) -> int:
    evidence(found, run_id=found.home.run_id, profile=found.policy.profile, workdir=str(found.workdir),
             env_names=sorted(found.env), removed_pycache=[str(p) for p in found.removed],
             repositories=found.repositories, argv=found.argv,
             mcp_left_out=[{'plugin': plugin, 'server': server} for plugin, server in found.mcp_left_out],
             ripgrep=str(found.policy.ripgrep) if found.policy.ripgrep else None)
    for line in notices(found):
        print(line, file=sys.stderr, flush=True)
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
        watch.stop()
        if found.relay is not None:
            found.relay.stop()
        evidence(found, stopped=watch.change)
        print(f'launcher: stopped: {watch.change}', file=sys.stderr, flush=True)
        return EXIT_STOPPED
    if not result['ok']:
        watch.stop()
        if found.relay is not None:
            found.relay.stop()
        raise Refused(result['reason'])
    if found.relay is not None:
        found.relay.start()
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
                print(f'launcher: stopped: {watch.change}', file=sys.stderr, flush=True)
                return EXIT_STOPPED
    finally:
        watch.stop()
        if found.relay is not None:
            found.relay.stop()
    evidence(found, exit_code=code)
    return code
