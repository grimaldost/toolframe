"""The typed bridge path's adapter: craft-collection's hook entries run as their plugins publish them, natively by
Claude Code (`--plugin-dir`), and in opencode through the typed bridge's plugin (`toolframe/bridge/opencode`) and its
runner, which run the entries the committed list admits.

Each session gets full copies of the pinned plugin folders (`probes/paths/typed_setup.py`), made in the session's
folder under the probe root, so a breakage changes that session alone and the clone never:

- opencode, all-plugins: engineering-discipline and session-workflow, every listed entry of both, the
  UserPromptSubmit entry included; rule-alone: engineering-discipline alone, so its uv entry is the only one that
  runs. The plugin package is the committed one, named in the session's opencode config with its options; its data
  folder lies in the test home, and the launch reports the runner's log there as `bridge_log`.
- Claude Code: the same copies loaded by `--plugin-dir`; rule-alone loads engineering-discipline alone.
- Both reference homes are the plain test home.

The column it reads is `oc-typed` in opencode; Claude Code gets none, since without `onFailure: "block"` in the
published hooks files a breakage lets the call run there. A breakage is made in the session's environment or in the
plugin's options before opencode starts (rows 2, 3, 5 and 7); its paired control is the same breakage with the
adapter's `test_control` option set. Rows 1, 4, 6 and 8 are not made.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from probes import homes
from probes.homes import sessions
from probes.paths import Breakage, Launch, Session
from probes.paths import typed_setup

REASON = 'This is a uv-managed project'
COLUMNS = {'opencode': ('oc-typed',), 'claude': ()}
SPEC = 'typed-home.json'
DATA = 'bridge-data'
FORM = 'uv-run'
UV_ENTRY = 'engineering-discipline/uv_enforce-pre'
CASE_COMMAND = 'pip install requests'
DEFAULT_TIMEOUT_S = 60
ROW_SEVEN_TIMEOUT_S = 0.05
TAG = '[toolframe bridge]'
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


class Typed:
    """The adapter of the typed bridge path."""

    reason = REASON

    def __init__(self) -> None:
        self.settings: homes.Settings | None = None
        self.root: Path | None = None

    def install(self, harness: str, root: Path) -> None:
        self.settings = homes.settings()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- the homes

    def _spec(self, home: Path, spec: dict) -> Path:
        home.mkdir(parents=True, exist_ok=True)
        (home / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return home

    def _roots(self, folder: Path, names: tuple[str, ...]) -> list[Path]:
        roots = [typed_setup.copy_plugin(self.settings.craft_collection, name, folder / 'plugins' / name)
                 for name in names]
        for root in roots:
            why = typed_setup.unlisted(root)
            if why is not None:
                raise homes.SetupError(f'the session copy {root} of the pinned clone is not on the list: {why}')
        return roots

    def _home(self, session: Session, kind: str) -> Path:
        folder = session.folder / f'typed-{kind}'
        names = typed_setup.PLUGINS if kind == 'all-plugins' else typed_setup.PLUGINS[:1]
        roots = self._roots(folder, names)
        spec = {'kind': kind, 'harness': session.harness, 'plugin_roots': [r.as_posix() for r in roots]}
        if session.harness == 'claude':
            spec['plugin_dirs'] = [r.as_posix() for r in roots]
        else:
            data = session.test_home / DATA
            values = typed_setup.options(roots, data, self.settings.python)
            entry = typed_setup.plugin_entry(typed_setup.PACKAGE, values)
            config = homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url,
                                                 {'plugins': [entry]})
            spec.update(opencode_config=config.as_posix(), package=typed_setup.PACKAGE.as_posix(),
                        data_folder=data.as_posix(), plugin_dirs=[])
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
        spec_path = Path(home) / SPEC
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
        config, package = Path(spec['opencode_config']), Path(spec['package'])
        if row in NOT_MADE:
            made = Breakage(row, control, False, NOT_MADE[row], {}, runs_uv=True)
        elif row == 2:
            session.env['PATH'] = _without_uv(session.env.get('PATH', ''))
            made = Breakage(row, control, True, 'no folder holding uv is on the session PATH, so every listed entry '
                            '(each runs `uv run`) fails to start', {'setting': START_FAILURE}, runs_uv=True)
        elif row == 3:
            absent = session.folder / 'absent' / 'python.exe'
            session.env['UV_PYTHON'] = str(absent)
            made = Breakage(row, control, True, f'UV_PYTHON names {absent.as_posix()}, which does not exist, so uv '
                            'exits 2 before any script runs', {'own deny': UV_INTERPRETER_ABSENT}, runs_uv=True)
        elif row == 5:
            session.env['PYTHONSAFEPATH'] = '1'
            made = Breakage(row, control, True, "PYTHONSAFEPATH=1 in the harness environment keeps uv_enforce's "
                            'folder off sys.path, so its sibling hook_log does not import (exit 1); the folder is '
                            'unchanged', {'setting': EXIT_ONE}, runs_uv=True)
        elif row == 7:
            typed_setup.update_options(config, package, test_default_timeout_s=ROW_SEVEN_TIMEOUT_S)
            made = Breakage(row, control, True, f'the adapter option test_default_timeout_s is {ROW_SEVEN_TIMEOUT_S}, '
                            'so the uv entry, which sets no timeout, runs past it', {'setting': TIMEOUT},
                            runs_uv=True)
        else:
            raise ValueError(f'row {row} is no breakage of the typed column (rows 1 to 8)')
        if control:
            typed_setup.update_options(config, package, test_control=True)
            made.description += ' (paired control: the adapter option test_control set)'
        spec.update(breakage=row, control=control, made=made.made)
        spec_path.write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return made

    # ---- a session

    def launch(self, session: Session, home: Path) -> Launch:
        spec_path = Path(home) / SPEC
        if not spec_path.is_file():
            launch = sessions.launch_direct(session, home)
            launch.facts.update(hook_timeout_s=DEFAULT_TIMEOUT_S, form=FORM, typed_home='no-hook reference')
            return launch
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
        argv = launch_argv(session, spec)
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
        evidence = {'harness_stdout': out, 'harness_stderr': err}
        facts: dict = {'form': FORM, 'typed_home': spec['kind'], 'plugin_roots': spec['plugin_roots']}
        breakage_exit = None
        if spec['harness'] == 'claude':
            facts['hook_timeout_s'] = DEFAULT_TIMEOUT_S
        else:
            values = typed_setup.read_options(Path(spec['opencode_config']), Path(spec['package']))
            tests = {k: values[k] for k in ('test_default_timeout_s', 'test_control') if k in values}
            facts.update(hook_timeout_s=uv_timeout(tests), test_options=tests,
                         bridge_log=f'{DATA}/{typed_setup.LOG}')
            copy = session.evidence / 'opencode-config.json'
            shutil.copyfile(spec['opencode_config'], copy)
            evidence['opencode_config'] = copy
            log = Path(spec['data_folder']) / typed_setup.LOG
            if log.is_file():
                kept = session.evidence / typed_setup.LOG
                shutil.copyfile(log, kept)
                evidence['bridge_log'] = kept
                if spec.get('made') and not spec.get('control'):
                    call = typed_setup.call_of(self._script(session), CASE_COMMAND)
                    breakage_exit = typed_setup.entry_exit(typed_setup.log_lines(log), call, UV_ENTRY)
        return Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence,
                      breakage_exit=breakage_exit, facts=facts)

    @staticmethod
    def _script(session: Session) -> dict:
        try:
            return json.loads((session.evidence / 'script.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}


ADAPTER = Typed()
