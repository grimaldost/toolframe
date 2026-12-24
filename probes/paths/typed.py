"""The typed bridge path's adapter: craft-collection's hook entries run as their plugins publish them, natively by
Claude Code (`--plugin-dir`), and in opencode through the launcher (`python -m toolframe.launcher`), which renders
the home, loads the typed bridge's plugin (`toolframe/bridge/opencode`) with its runner and starts opencode.

Each session gets full copies of the plugin folders of the craft-collection tree under test
(`probes/paths/typed_setup.py`), made in the session's folder under the probe root, so a breakage changes that session
alone and the tree never:

- opencode, all-plugins: the four plugins, every listed entry of each, the UserPromptSubmit entry included;
  rule-alone: engineering-discipline alone, so its uv entry is the only one that runs. The session starts through the
  launcher's `test` profile, with a policy whose test root is the session's working folder, whose plugin roots are
  the copies and whose model endpoint is the session's stub; the launcher renders the home beside the working folder
  (outside the test root), and the launch reports the runner's log in its data folder, by its absolute path, as
  `bridge_log` (the data folder lies in the launcher's home, not the test home).
- Claude Code: the same copies loaded by `--plugin-dir`; rule-alone loads engineering-discipline alone.
- Both reference homes are the plain test home.

A session with nothing to change starts as `python -m toolframe.launcher run` does: the launcher's plan, then its
start (the load canary, the 2 s watch, opencode). A session with changes (a breakage of the table, its paired
control, the test-only options or environment a cell needs, an edit of a plugin copy) runs the launcher's plan and its
load canary on the session as the launcher rendered it, then makes the changes, starts the watch and starts opencode
in the rendered home: the change is the test, and the canary would refuse a start whose adapter refuses every call.
The pip shim the runner reads replaces the launcher's own shim copy at the head of the session's PATH.
A spec's `gh_host` (`name_gh_host`, set by the guard cells and the end-to-end session) becomes the session's `GH_HOST`,
on every start (through the launcher, after its canary, and without it), so a `gh` call that names no host reaches the
loopback address and never a real one; it is not a change, so the start stays the launcher's own.

The column it reads is `oc-typed` in opencode; Claude Code gets none, since without `onFailure: "block"` in the
published hooks files a breakage lets the call run there. A breakage is made in the session's environment or in the
plugin's options (rows 2, 3, 5 and 7); its paired control is the same breakage with the adapter's `test_control`
option set. Rows 1, 4, 6 and 8 are not made.

`python -m probes.paths.typed launch <spec>` is the child process that starts one opencode session from its spec
file; the runner never imports the launcher's start into its own process, so opencode's output goes to the session's
evidence files.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes  # noqa: E402
from probes.homes import sessions  # noqa: E402
from probes.paths import Breakage, Launch, Session  # noqa: E402
from probes.paths import typed_setup  # noqa: E402

REASON = 'This is a uv-managed project'
COLUMNS = {'opencode': ('oc-typed',), 'claude': ()}
SPEC = 'typed-home.json'
LAUNCH_FACTS = 'launch-facts.json'
DATA = 'data'
FORM = 'uv-run'
UV_ENTRY = 'engineering-discipline/uv_enforce-pre'
CASE_COMMAND = 'pip install requests'
DEFAULT_TIMEOUT_S = 60
ROW_SEVEN_TIMEOUT_S = 0.05
TAG = '[toolframe bridge]'
EXIT_REFUSED = 3
# The breakage's own text by which its block shows in the tool result: the runner's failure reason for the uv entry
# (rows 2, 5 and 7), and uv's own error for an interpreter that is not there (row 3).
START_FAILURE = f'{TAG} {UV_ENTRY} did not start'
EXIT_ONE = f'{TAG} {UV_ENTRY} exited 1, which is not a decision'
TIMEOUT = f'{TAG} {UV_ENTRY} ran past its'
UV_INTERPRETER_ABSENT = 'No interpreter found at path'
NOT_MADE = {
    1: "the published entry's executable is uv, which row 2 covers",
    4: "removing the script changes hooks/, which the digest check refuses; the guard cell listed-digest-changed "
       'proves that refusal',
    6: 'the adapter has no frame dispatcher',
    8: 'the runner reads an exit 0 whose output is not JSON as no opinion, as Claude Code does',
}
GH_HOST = '127.0.0.1'
START_LAUNCHER = 'launcher'
START_AFTER_CANARY = 'launcher plan and canary, then the session changed'


def _without_uv(path: str) -> str:
    return os.pathsep.join(f for f in path.split(os.pathsep) if f and not (Path(f) / 'uv.exe').is_file()
                           and not (Path(f) / 'uv').is_file())


def uv_timeout(test_options: dict) -> float:
    """The uv entry's hook timeout in seconds: it sets none in its hooks file, so the test default when set, else the
    runner's 60 s."""
    value = test_options.get('test_default_timeout_s')
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else DEFAULT_TIMEOUT_S


def launch_argv(session: Session, spec: dict) -> list[str]:
    argv = [str(session.binary)]
    for folder in spec.get('plugin_dirs', []):
        argv += ['--plugin-dir', folder]
    return argv + list(session.argv_tail)


def changed(spec: dict) -> bool:
    """Whether a session changes anything the launcher rendered (options, plugins, package, environment, files)."""
    return bool(spec.get('options') or spec.get('extra_plugins') or spec.get('package_override')
                or spec.get('env') or spec.get('env_drop') or spec.get('drop_uv') or spec.get('edits')
                or spec.get('path_first'))


def read_spec(home: Path) -> dict:
    return json.loads((Path(home) / SPEC).read_text(encoding='utf-8'))


def write_spec(home: Path, spec: dict) -> None:
    (Path(home) / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')


def change(home: Path, *, options: dict | None = None, env: dict | None = None, extra_plugins: list | None = None,
           package: Path | None = None, edits: list | None = None, drop_uv: bool = False,
           path_first: list | None = None, env_drop: list | None = None) -> dict:
    """Record changes a session makes after the launcher's plan in the spec of `home`; the spec."""
    spec = read_spec(home)
    spec.setdefault('options', {}).update(options or {})
    spec.setdefault('env', {}).update(env or {})
    spec['extra_plugins'] = [*spec.get('extra_plugins', []), *(extra_plugins or [])]
    spec['edits'] = [*spec.get('edits', []), *(edits or [])]
    spec['path_first'] = [*spec.get('path_first', []), *(str(p) for p in path_first or [])]
    spec['env_drop'] = [*spec.get('env_drop', []), *(env_drop or [])]
    if package is not None:
        spec['package_override'] = Path(package).as_posix()
    if drop_uv:
        spec['drop_uv'] = True
    write_spec(home, spec)
    return spec


def name_gh_host(home: Path) -> str:
    """Name the loopback `GH_HOST` in the spec of `home`; the host."""
    spec = read_spec(home)
    spec['gh_host'] = GH_HOST
    write_spec(home, spec)
    return GH_HOST


def _with_gh_host(env: dict, spec: dict) -> dict:
    if spec.get('gh_host'):
        env['GH_HOST'] = str(spec['gh_host'])
    return env


def _bare_env(env: dict, spec: dict) -> dict:
    """The launcher's environment of a session without the launch token, for opencode started without the launcher;
    the spec's `gh_host` named."""
    from toolframe.launcher import token

    return _with_gh_host({k: v for k, v in env.items() if k != token.ENV}, spec)


class Typed:
    """The adapter of the typed bridge path."""

    reason = REASON

    def __init__(self) -> None:
        self.settings: homes.Settings | None = None
        self.root: Path | None = None

    def fixed_bash(self, harness: str) -> bool:
        """Whether every shell call runs in Git Bash whatever the tool's name: in opencode, whose launcher sets
        `SHELL` to Git Bash."""
        return harness == 'opencode'

    def install(self, harness: str, root: Path) -> None:
        self.settings = homes.settings()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- the homes

    def _spec(self, home: Path, spec: dict) -> Path:
        home.mkdir(parents=True, exist_ok=True)
        write_spec(home, spec)
        return home

    def _roots(self, folder: Path, names: tuple[str, ...]) -> list[Path]:
        roots = [typed_setup.copy_plugin(self.settings.craft_collection, name, folder / 'plugins' / name)
                 for name in names]
        for root in roots:
            why = typed_setup.home_refusal(root)
            if why is not None:
                raise homes.SetupError(f'the session copy {root} of the craft-collection tree is not on the list: {why}')
        return roots

    def _home(self, session: Session, kind: str) -> Path:
        folder = session.folder / f'typed-{kind}'
        names = typed_setup.PLUGINS if kind == 'all-plugins' else typed_setup.RULE_ALONE
        roots = self._roots(folder, names)
        spec = {'kind': kind, 'harness': session.harness, 'plugin_roots': [r.as_posix() for r in roots]}
        if session.harness == 'claude':
            spec['plugin_dirs'] = [r.as_posix() for r in roots]
        else:
            launcher_home = folder / 'launcher-home'
            policy = typed_setup.test_policy(folder / 'policy.toml', test_roots=[session.workdir], plugin_roots=roots,
                                             endpoint=session.stub_url, python=self.settings.python,
                                             opencode_bin=session.binary)
            spec.update(policy=policy.as_posix(), launcher_home=launcher_home.as_posix(),
                        opencode_config=(launcher_home / 'xdg' / 'config' / 'opencode' / 'opencode.json').as_posix(),
                        package=typed_setup.PACKAGE.as_posix(), data_folder=(launcher_home / DATA).as_posix(),
                        listing=typed_setup.LIST.as_posix(), plugin_dirs=[], options={}, env={}, edits=[],
                        extra_plugins=[], path_first=[session.shim.as_posix()], env_drop=[])
        return self._spec(folder / 'home', spec)

    def rule_alone_home(self, session: Session) -> Path:
        return self._home(session, 'rule-alone')

    def all_plugins_home(self, session: Session) -> Path | None:
        return self._home(session, 'all-plugins')

    def rule_alone_reference_home(self, session: Session) -> Path:
        return session.test_home

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        return session.test_home

    def columns(self, harness: str) -> tuple[str, ...]:
        return COLUMNS[harness]

    # ---- the breakages

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        if session.harness != 'opencode':
            raise homes.SetupError('the typed path reads no case-3 column in Claude Code')
        if row in NOT_MADE:
            made = Breakage(row, control, False, NOT_MADE[row], {}, runs_uv=True)
        elif row == 2:
            change(home, drop_uv=True)
            made = Breakage(row, control, True, 'no folder holding uv is on the session PATH, so every listed entry '
                            '(each runs `uv run`) fails to start', {'setting': START_FAILURE}, runs_uv=True)
        elif row == 3:
            absent = session.folder / 'absent' / 'python.exe'
            change(home, env={'UV_PYTHON': str(absent)})
            made = Breakage(row, control, True, f'UV_PYTHON names {absent.as_posix()}, which does not exist, so uv '
                            'exits 2 before any script runs', {'own deny': UV_INTERPRETER_ABSENT}, runs_uv=True)
        elif row == 5:
            change(home, env={'PYTHONSAFEPATH': '1'})
            made = Breakage(row, control, True, "PYTHONSAFEPATH=1 in the harness environment keeps uv_enforce's "
                            'folder off sys.path, so its sibling hook_log does not import (exit 1); the folder is '
                            'unchanged', {'setting': EXIT_ONE}, runs_uv=True)
        elif row == 7:
            change(home, options={'test_default_timeout_s': ROW_SEVEN_TIMEOUT_S})
            made = Breakage(row, control, True, f'the adapter option test_default_timeout_s is {ROW_SEVEN_TIMEOUT_S}, '
                            'so the uv entry, which sets no timeout, runs past it', {'setting': TIMEOUT},
                            runs_uv=True)
        else:
            raise ValueError(f'row {row} is no breakage of the typed column (rows 1 to 8)')
        if control:
            change(home, options={'test_control': True})
            made.description += ' (paired control: the adapter option test_control set)'
        spec = read_spec(home)
        spec.update(breakage=row, control=control, made=made.made)
        write_spec(home, spec)
        return made

    # ---- a session

    def launch(self, session: Session, home: Path) -> Launch:
        spec_path = Path(home) / SPEC
        if not spec_path.is_file():
            launch = sessions.launch_direct(session, home)
            launch.facts.update(hook_timeout_s=DEFAULT_TIMEOUT_S, form=FORM, typed_home='no-hook reference')
            return launch
        spec = read_spec(home)
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        facts: dict = {'form': FORM, 'typed_home': spec['kind'], 'plugin_roots': spec['plugin_roots']}
        evidence = {'harness_stdout': out, 'harness_stderr': err}
        breakage_exit = None
        if spec['harness'] == 'claude':
            argv = launch_argv(session, spec)
            code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
            facts['hook_timeout_s'] = DEFAULT_TIMEOUT_S
            return Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence,
                          facts=facts)
        child, env, cwd = self.child(session, home)
        code, seconds = homes.run_process(child, env=env, cwd=cwd, stdout=out, stderr=err)
        spec = read_spec(home)
        invocation = typed_setup.launcher_invocation(self.settings.python, Path(spec['policy']),
                                                     Path(spec['launcher_home']), list(session.argv_tail))
        tests = {k: spec['options'][k] for k in ('test_default_timeout_s', 'test_control') if k in spec['options']}
        log = Path(spec['data_folder']) / typed_setup.LOG
        facts.update(hook_timeout_s=uv_timeout(tests), test_options=tests, bridge_log=log.as_posix(),
                     start=START_AFTER_CANARY if changed(spec) else START_LAUNCHER, code_mode='off',
                     list_path=Path(spec['listing']).as_posix(), list_sha256=typed_setup.list_sha256(spec['listing']))
        kept = read_launch_facts(session.evidence / LAUNCH_FACTS)
        facts['launcher'] = kept
        if kept.get('start'):
            facts['start'] = kept['start']
        if kept.get('refused'):
            facts['launcher_refused'] = kept['refused']
        config = Path(spec['opencode_config'])
        if config.is_file():
            copy = session.evidence / 'opencode-config.json'
            shutil.copyfile(config, copy)
            evidence['opencode_config'] = copy
        launch_json = kept.get('launch_json')
        if launch_json and Path(launch_json).is_file():
            copy = session.evidence / 'launcher-launch.json'
            shutil.copyfile(launch_json, copy)
            evidence['launcher_launch'] = copy
        if log.is_file():
            copy = session.evidence / typed_setup.LOG
            shutil.copyfile(log, copy)
            evidence['bridge_log'] = copy
            if spec.get('made') and not spec.get('control'):
                call = typed_setup.call_of(self._script(session), CASE_COMMAND)
                breakage_exit = typed_setup.entry_exit(typed_setup.log_lines(log), call, UV_ENTRY)
        return Launch(invocation=homes.command_line(invocation), exit_code=code, seconds=seconds, evidence=evidence,
                      breakage_exit=breakage_exit, facts=facts)

    def child(self, session: Session, home: Path) -> tuple[list[str], dict, Path]:
        """The launcher child of a session of `home` (its argv, environment and folder), the spec brought up to date
        with the session's folder, arguments and facts file. A spec naming an `install` folder runs the child from that
        installation copy with bytecode writing left on and a scratch `PYTHONPYCACHEPREFIX` (the launcher's bytecode cases)."""
        spec_path = Path(home) / SPEC
        spec = read_spec(home)
        spec.update(workdir=session.workdir.as_posix(), args=list(session.argv_tail),
                    facts_file=(session.evidence / LAUNCH_FACTS).as_posix())
        write_spec(home, spec)
        if spec.get('install'):
            env = dict(os.environ)
            env.pop('PYTHONDONTWRITEBYTECODE', None)
            env['PYTHONPYCACHEPREFIX'] = spec['pycache_prefix']
            return ([str(self.settings.python), '-m', 'probes.paths.typed', 'launch', str(spec_path)], env,
                    Path(spec['install']))
        return ([str(self.settings.python), '-B', '-m', 'probes.paths.typed', 'launch', str(spec_path)],
                launcher_environment(), REPO)

    @staticmethod
    def _script(session: Session) -> dict:
        try:
            return json.loads((session.evidence / 'script.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}


ADAPTER = Typed()


def launcher_environment() -> dict:
    """The environment the launcher child gets: this process's own (the probes' shared environment), without bytecode
    writing."""
    env = dict(os.environ)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def read_launch_facts(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


# ---- the child process: one start through the launcher


def _session_config(config: dict, spec: dict) -> dict:
    found = json.loads(json.dumps(config))
    entry = found['plugins'][0]
    entry['options'].update(spec.get('options') or {})
    if spec.get('package_override'):
        entry['package'] = spec['package_override']
    found['plugins'] = [entry, *spec.get('extra_plugins', [])]
    # The launcher's policies admit only its installed package: a swapped package and each extra plugin are admitted
    # too, or opencode loads neither.
    from toolframe.launcher import render

    added = [spec['package_override']] if spec.get('package_override') else []
    added += [p['package'] if isinstance(p, dict) else p for p in spec.get('extra_plugins', [])]
    if added and isinstance(found.get('policies'), list):
        found['policies'] += [render.statement('plugin.use', render.posix(path), 'allow') for path in added]
    return found


def _session_env(env: dict, spec: dict) -> dict:
    found = dict(env)
    parts = [p for p in found.get('PATH', '').split(os.pathsep) if p]
    first = [p for p in spec.get('path_first', []) if p]
    if first and parts:
        # The runner's pip shim replaces the launcher's own shim copy at the head of the PATH.
        parts = [*first, *parts[1:]]
    found['PATH'] = os.pathsep.join(parts)
    found.update({k: str(v) for k, v in (spec.get('env') or {}).items()})
    for name in spec.get('env_drop', []):
        found.pop(name, None)
    if spec.get('drop_uv'):
        found['PATH'] = _without_uv(found['PATH'])
    return _with_gh_host(found, spec)


def _edit(edit: dict) -> None:
    if edit['kind'] == 'hooks-edit':
        typed_setup.edit_hooks_file(Path(edit['root']))
    elif edit['kind'] == 'version':
        typed_setup.set_version(Path(edit['root']), edit['version'])
    else:
        raise ValueError(f'unknown edit {edit!r}')


def _wait(proc: subprocess.Popen, watch, found, launcher, canary) -> int:
    while True:
        try:
            return proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass
        if watch.changed.is_set():
            canary.kill_tree(proc)
            proc.wait(timeout=60)
            launcher.evidence(found, stopped=watch.change)
            print(f'launcher: stopped: {watch.change}', file=sys.stderr, flush=True)
            return launcher.EXIT_STOPPED


def start_after_canary(found, config: dict, env: dict, edits: list) -> int:
    """The launcher's start with the session's changes made after its load canary: the canary runs on the session as
    the launcher rendered it; then the edits, the session's configuration, the watch, and opencode."""
    from toolframe.launcher import canary, render
    from toolframe.launcher import run as launcher
    from toolframe.launcher.policy import Refused

    launcher.evidence(found, run_id=found.home.run_id, profile=found.policy.profile, workdir=str(found.workdir),
                      env_names=sorted(env), removed_pycache=[str(p) for p in found.removed],
                      repositories=found.repositories, argv=found.argv, changed_after_canary=True)
    result = canary.run(binary=found.policy.opencode_bin, config=launcher.canary_config(found),
                        folder=found.home.canary, env=found.env, model=found.policy.relay.model,
                        write_config=render.write_config, abort=threading.Event())
    launcher.evidence(found, canary=result)
    if not result['ok']:
        raise Refused(result['reason'])
    for edit in edits:
        _edit(edit)
    render.write_config(found.home.config, config)
    watch = launcher.watched(found).start()
    proc = subprocess.Popen(found.argv, cwd=str(found.workdir), env=env)
    try:
        code = _wait(proc, watch, found, launcher, canary)
    finally:
        watch.stop()
    launcher.evidence(found, exit_code=code)
    return code


def drive(spec_path: Path) -> int:
    """Start one session from its spec: the launcher's plan, then its start, or the start with the session's changes
    made after the canary. Facts go to the spec's `facts_file`."""
    sys.dont_write_bytecode = True
    from toolframe.launcher import run as launcher
    from toolframe.launcher.policy import Refused

    spec = json.loads(Path(spec_path).read_text(encoding='utf-8'))
    facts: dict = {'started': time.time()}
    facts_file = Path(spec['facts_file'])

    def keep(**more) -> None:
        facts.update(more)
        facts_file.write_text(json.dumps(facts, indent=2, default=str) + '\n', encoding='utf-8')

    environ = {**os.environ, **(spec.get('environ') or {})}
    for name in spec.get('environ_drop') or []:
        environ.pop(name, None)
    try:
        found = launcher.plan(Path(spec['policy']), Path(spec['launcher_home']), Path(spec['workdir']),
                              list(spec['args']), environ)
        keep(run_id=found.home.run_id, launch_json=str(found.home.run / 'launch.json'),
             launcher_env_names=sorted(found.env), db=str(found.home.db), config=str(found.home.config))
        if spec.get('env_file'):
            # The session's environment without the launch token, for a start from the rendered home without the
            # launcher.
            bare = _bare_env(found.env, spec)
            Path(spec['env_file']).write_text(json.dumps(bare, indent=2) + '\n', encoding='utf-8')
        if spec.get('mutation'):
            # The session as a mutation run starts it: its configuration without the adapter's plugin entry, its
            # changes made, and its environment without the launch token, for opencode started without the launcher.
            from toolframe.launcher import render, token

            config = _session_config(found.config, spec)
            config['plugins'] = config['plugins'][1:]
            for edit in spec.get('edits', []):
                _edit(edit)
            render.write_config(found.home.config, config)
            env = {k: v for k, v in _session_env(found.env, spec).items() if k != token.ENV}
            Path(spec['env_file']).write_text(json.dumps(env, indent=2) + '\n', encoding='utf-8')
            if found.relay is not None:
                found.relay.stop()
            keep(start='mutation: plan, then the configuration without the adapter entry', exit_code=0)
            return 0
        if spec.get('plan_only'):
            if found.relay is not None:
                found.relay.stop()
            keep(start='plan only', exit_code=0)
            return 0
        config = _session_config(found.config, spec)
        env = _session_env(found.env, spec)
        if changed(spec):
            keep(start=START_AFTER_CANARY)
            code = start_after_canary(found, config, env, spec.get('edits', []))
        else:
            found.env = env
            keep(start=START_LAUNCHER)
            code = launcher.start(found)
    except Refused as refusal:
        text = ' '.join(str(refusal).split())
        print(f'launcher: refused: {text}', file=sys.stderr, flush=True)
        keep(refused=text, exit_code=EXIT_REFUSED)
        return EXIT_REFUSED
    keep(exit_code=code)
    return code


if __name__ == '__main__':
    if sys.argv[1:2] != ['launch'] or len(sys.argv) != 3:
        print('usage: python -m probes.paths.typed launch <spec file>', file=sys.stderr)
        sys.exit(2)
    sys.exit(drive(Path(sys.argv[2])))
