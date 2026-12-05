"""The probe plugins: the uv rule run in each execution form a path can ship, for the hook-execution, failure and
cost probes.

Each folder of this package that holds a `probe.json` is one probe arm: the harness it loads in, the path it stands
for (`frame` or `bridge`), its execution form and the column of the expected-outcomes table it tests. What the arms
run is the same in every folder:

- the frame's stand-ins, under `_shell/`: a translator copy (`translate.py`) run by its path from the shell root,
  which imports the dispatcher (`toolframe_probe_dispatch`), which imports the uv handler
  (`toolframe_probe_handler`), which imports `uv_enforce` from a copy of engineering-discipline's hook folder at the
  pinned SHA; the translator copy reaches the dispatcher through the venv (a `.pth` entry) in the exec form, and
  through the PYTHONPATH of the shell root's env file (`uv run --env-file`) in the `uv run` form;
- the bridge's script, engineering-discipline's `uv_enforce.py` unchanged, from an overlay copy of its hook folder
  (with its sibling `hook_log.py`), which a `.pth` entry also puts on the venv's path, so nothing is imported from
  the script's folder in the exec form.

`build` lays an arm out in one folder (`Layout`): the venv, the dispatcher and handler (`site/`), the copy of the hook
folder, the shell root (in Claude Code, the plugin folder `--plugin-dir` loads, with its `hooks/hooks.json`) and, in
opencode, the failure probe plugin (`probes/opencode_failure/index.js`) with its `probe.json`. `break_layout` makes
one breakage of the expected-outcomes table in a layout, or its paired control (the same breakage without
`onFailure: "block"`, or without the throw), and says by which text the block it causes shows in the tool result.

`ProbeArm` drives an arm through the members of the path adapter Protocol (`probes/paths/__init__.py`), so the latency
harness and the table runner drive a probe arm as they drive a path.
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from probes import homes, record
from probes.homes import sessions
from probes.paths import Breakage, Launch, Session

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SHELL = HERE / '_shell'
OPENCODE_PLUGIN = REPO / 'probes' / 'opencode_failure' / 'index.js'
MANIFEST = 'probe.json'
HOOKS = ('uv_enforce.py', 'hook_log.py')
SITE_MODULES = ('toolframe_probe_dispatch.py', 'toolframe_probe_handler.py')
PTH = 'toolframe-probe.pth'
DEFAULT_HOOK_TIMEOUT_S = 30
MATCHER = 'Bash|PowerShell'
REASONS = {'frame': '[toolframe uv-rule]', 'bridge': 'This is a uv-managed project'}
CASE_COMMAND = 'pip install requests'
# The plugins the all-plugins cell of Claude Code loads beside the arm's rule, as the clone holds them.
ALL_PLUGINS = ('engineering-discipline', 'session-workflow', 'humblepowers')
TRACE = 'rule-trace.jsonl'
SPEC = 'probe-home.json'
OC_TAG = '[toolframe-probe]'
# The resident form: its opencode plugin, the translator copy's server module (the bridge's script host is a copy of
# the same file), the trace it appends one line to per answered call (relative to the session's test home, named to
# the resident by TRACE_ENV), and the files beside the trace.
RESIDENT_PLUGIN = HERE / '_resident' / 'index.js'
RESIDENT_SOURCE = SHELL / 'resident.py'
RESIDENT_TRACE = 'resident/trace.jsonl'
TRACE_ENV = 'TOOLFRAME_RESIDENT_TRACE'
RESIDENT_START = 'resident-start.jsonl'
RESIDENT_STOP = 'resident.stop'
RESIDENT_LOG = 'resident-stderr.log'
RES_TAG = '[toolframe resident]'
START_WAIT_S = 20
# The ports a resident's test home is given: a fixed range below the dynamic range (`new_port`).
PORT_RANGE = (20000, 30000)
_PORTS: set[int] = set()


# ---- the folders


def names() -> list[str]:
    """The probe arms: the folders of this package that hold a `probe.json`."""
    return sorted(p.parent.name for p in HERE.glob(f'*/{MANIFEST}') if not p.parent.name.startswith('_'))


def load(name: str) -> ProbeArm:
    if name not in names():
        raise KeyError(f'no probe plugin {name!r}; known: {", ".join(names())}')
    data = json.loads((HERE / name / MANIFEST).read_text(encoding='utf-8'))
    return ProbeArm(name=name, harness=data['harness'], path=data['path'], form=data['form'], column=data['column'])


# ---- the layout of one arm


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def venv(self) -> Path:
        return self.root / 'venv'

    @property
    def venv_python(self) -> Path:
        return self.venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')

    @property
    def site(self) -> Path:
        return self.root / 'site'

    @property
    def craft_hooks(self) -> Path:
        return self.root / 'craft-hooks'

    @property
    def shell_root(self) -> Path:
        return self.root / 'shell'

    @property
    def hooks_json(self) -> Path:
        return self.shell_root / 'hooks' / 'hooks.json'

    @property
    def translator(self) -> Path:
        return self.shell_root / 'toolframe_shell' / 'translate.py'

    @property
    def uv_env(self) -> Path:
        return self.shell_root / 'toolframe_shell' / 'uv.env'

    @property
    def bridge_script(self) -> Path:
        return self.shell_root / 'hooks' / 'uv_enforce.py'

    @property
    def ocplugin(self) -> Path:
        return self.root / 'ocplugin'

    @property
    def probe_json(self) -> Path:
        return self.ocplugin / 'probe.json'

    @property
    def absent(self) -> Path:
        return self.root / 'absent'

    @property
    def script_host(self) -> Path:
        return self.shell_root / 'hooks' / 'script_host.py'

    def resident_config(self, arm: ProbeArm) -> Path:
        """The resident's configuration, in the shell root (the frame) or the overlay's hook folder (the bridge)."""
        folder = self.translator.parent if arm.path == 'frame' else self.shell_root / 'hooks'
        return folder / 'resident.json'

    def resident_host(self, arm: ProbeArm) -> Path:
        """What the resident runs: the translator copy in server mode, or the script host."""
        return self.translator if arm.path == 'frame' else self.script_host

    def site_packages(self) -> Path:
        found = sorted(self.venv.glob('Lib/site-packages')) + sorted(self.venv.glob('lib/python*/site-packages'))
        if not found:
            raise homes.SetupError(f'no site-packages in the venv {self.venv}')
        return found[0]


@dataclass
class ProbeArm:
    """One probe arm, driven through the path adapter's members."""

    name: str
    harness: str
    path: str
    form: str
    column: str | None
    hook_timeout_s: int = DEFAULT_HOOK_TIMEOUT_S
    per_session: bool = False
    trace: bool = False

    def __post_init__(self) -> None:
        self.settings: homes.Settings | None = None
        self.root: Path | None = None
        self.staged: dict[str, tuple[Path, Path]] = {}

    @property
    def loaded(self) -> str:
        return f'probes/plugins/{self.name}'

    @property
    def reason(self) -> str:
        """The case-1 reason string of the path the arm stands for."""
        return REASONS[self.path]

    @property
    def runs_uv(self) -> bool:
        return self.form == 'uv-run'

    def columns(self, harness: str) -> tuple[str, ...]:
        if harness != self.harness or self.column is None:
            raise ValueError(f'the probe plugin {self.name} reads no column in {harness}')
        return (self.column,)

    # ---- what the rule's process is

    def rule_args(self, layout: Layout, trace: Path | None = None) -> tuple[str, list[str]]:
        """The rule's executable and its arguments in this arm's form (the exec forms only)."""
        tail = ['--trace', Path(trace).as_posix()] if trace else []
        if self.path == 'frame':
            script = ['--harness', self.harness, *tail]
            if self.form == 'uv-run':
                return 'uv', ['run', '--no-project', '--env-file', layout.uv_env.as_posix(), '--', 'python',
                              layout.translator.as_posix(), *script]
            return layout.venv_python.as_posix(), ['-I', layout.translator.as_posix(), *script]
        if self.form == 'uv-run':
            return 'uv', ['run', '--no-project', '--', 'python', layout.bridge_script.as_posix()]
        return layout.venv_python.as_posix(), ['-I', layout.bridge_script.as_posix()]

    def argv(self, layout: Layout, trace: Path | None = None) -> list[str]:
        command, args = self.rule_args(layout, trace)
        return [command, *args]

    def entry(self, layout: Layout, *, setting: bool = True, trace: Path | None = None) -> dict:
        """The Claude Code hook entry of the rule, with `onFailure: "block"` when `setting`."""
        entry: dict = {'type': 'command'}
        if self.form in ('shell-git-bash', 'shell-powershell'):
            python, translator = layout.venv_python.as_posix(), layout.translator.as_posix()
            traced = f" --trace '{Path(trace).as_posix()}'" if trace else ''
            if self.form == 'shell-git-bash':
                entry['shell'] = 'bash'
                entry['command'] = f"'{python}' -I '{translator}' --harness claude{traced} --note \"bash=$BASH_VERSION\""
            else:
                entry['shell'] = 'powershell'
                entry['command'] = (f"& '{python}' -I '{translator}' --harness claude{traced} "
                                    '--note "ps=$($PSVersionTable.PSVersion)"')
        else:
            command, args = self.rule_args(layout, trace)
            entry.update(command=command, args=args)
        entry['timeout'] = self.hook_timeout_s
        if setting:
            entry['onFailure'] = 'block'
        return entry

    @property
    def resident(self) -> bool:
        return self.form == 'resident'

    def resident_argv(self, layout: Layout, mode: str) -> list[str]:
        """The command line of the resident's host in `mode` (`--start`, or `--stdio` in opencode)."""
        return [layout.venv_python.as_posix(), '-I', layout.resident_host(self).as_posix(), '--harness', self.harness,
                mode, '--config', layout.resident_config(self).as_posix()]

    def resident_entries(self, layout: Layout, *, setting: bool = True) -> dict:
        """Claude Code's hooks of the resident form: a SessionStart command that starts the resident and returns once
        it is ready, and a PreToolUse `http` hook posting each call to it, with `onFailure: "block"` when
        `setting`."""
        port = json.loads(layout.resident_config(self).read_text(encoding='utf-8'))['port']
        command, *args = self.resident_argv(layout, '--start')
        start = {'type': 'command', 'command': command, 'args': args, 'timeout': START_WAIT_S + 10}
        http = {'type': 'http', 'url': f'http://127.0.0.1:{port}/hook', 'timeout': self.hook_timeout_s}
        if setting:
            http['onFailure'] = 'block'
        return {'hooks': {'SessionStart': [{'hooks': [start]}], 'PreToolUse': [{'matcher': MATCHER, 'hooks': [http]}]}}

    def hooks_file(self, layout: Layout, *, setting: bool = True, trace: Path | None = None) -> dict:
        if self.resident:
            return self.resident_entries(layout, setting=setting)
        return {'hooks': {'PreToolUse': [{'matcher': MATCHER, 'hooks': [self.entry(layout, setting=setting, trace=trace)]}]}}

    def probe_config(self, layout: Layout, *, setting: bool = True, trace: Path | None = None) -> dict:
        """The opencode probe plugin's `probe.json`: the rule's argv (in the resident form, the resident's) and how
        its answer is read."""
        argv = self.resident_argv(layout, '--stdio') if self.resident else self.argv(layout)
        config = {'mode': self.path, 'throw_on_failure': setting, 'argv': argv,
                  'timeout_ms': self.hook_timeout_s * 1000}
        if self.resident:
            config['start_timeout_ms'] = START_WAIT_S * 1000
        if trace:
            config['trace'] = Path(trace).as_posix()
        return config

    # ---- the adapter members

    def install(self, harness: str, root: Path) -> None:
        if harness != self.harness:
            raise homes.SetupError(f'the probe plugin {self.name} loads in {self.harness}, not {harness}')
        self.settings = homes.settings()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        if self.harness == 'claude':
            self.staged = stage_plugins(self.settings.craft_collection, self.root / 'plugins-stage')

    def layout(self, session: Session) -> Layout:
        """The arm's layout for `session`: built for the session alone when `per_session` (the table runs, whose
        breakages change it), else built once for the run and shared by its sessions (the latency runs)."""
        trace = session.evidence / TRACE if self.trace else None
        if self.per_session:
            layout = Layout(session.folder / 'probe')
            build(layout, self, craft_collection=self.settings.craft_collection, python=self.settings.python,
                  trace=trace)
            return layout
        layout = Layout(self.root / f'probe-{self.name}')
        if not (layout.root / 'built').is_file():
            build(layout, self, craft_collection=self.settings.craft_collection, python=self.settings.python)
            (layout.root / 'built').write_text('built\n', encoding='utf-8')
        return layout

    def _home(self, session: Session, kind: str, plugin_dirs: list[Path], layout: Layout | None,
              opencode_plugins: list[Path]) -> Path:
        home = session.folder / f'probe-home-{kind}'
        home.mkdir(parents=True, exist_ok=True)
        spec = {'kind': kind, 'layout': str(layout.root) if layout else None,
                'plugin_dirs': [Path(d).as_posix() for d in plugin_dirs]}
        (home / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        if self.harness == 'opencode':
            homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url,
                                        {'plugins': [Path(p).as_posix() for p in opencode_plugins]})
        return home

    def rule_alone_home(self, session: Session) -> Path:
        layout = self.layout(session)
        if self.harness == 'claude':
            return self._home(session, 'rule-alone', [layout.shell_root], layout, [])
        return self._home(session, 'rule-alone', [], layout, [layout.ocplugin])

    def all_plugins_home(self, session: Session) -> Path | None:
        """Claude Code: engineering-discipline with its PreToolUse uv entry replaced by the arm's entry, and
        session-workflow and humblepowers unchanged. opencode: the arm's plugin alone, since the path reads no
        other plugin's hooks there, so the two cells coincide."""
        if self.harness == 'opencode':
            layout = self.layout(session)
            return self._home(session, 'all-plugins', [], layout, [layout.ocplugin])
        layout = self.layout(session)
        overlay = (session.folder if self.per_session else self.root) / f'overlay-{self.name}' / 'engineering-discipline'
        if not (overlay / 'hooks' / 'hooks.json').is_file():
            shutil.copytree(self.staged['engineering-discipline'][0], overlay, dirs_exist_ok=True)
            hooks = json.loads((overlay / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
            hooks['hooks'].update(self.hooks_file(layout)['hooks'])
            (overlay / 'hooks' / 'hooks.json').write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
        others = [self.staged[name][0] for name in ALL_PLUGINS[1:]]
        return self._home(session, 'all-plugins', [overlay, *others], layout, [])

    def rule_alone_reference_home(self, session: Session) -> Path:
        return session.test_home

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        if self.harness == 'opencode':
            return session.test_home
        return self._home(session, 'all-plugins-reference', [self.staged[n][1] for n in ALL_PLUGINS], None, [])

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        spec = json.loads((Path(home) / SPEC).read_text(encoding='utf-8'))
        layout = Layout(Path(spec['layout']))
        trace = session.evidence / TRACE if self.trace else None
        made = break_layout(layout, self, row, control=control, env=session.env, trace=trace)
        # A resident's breakage leaves no process exit to replay: its block is the resident's answer, or none.
        spec.update(breakage=row, control=control, replay=bool(made.made and not control and not self.resident))
        (Path(home) / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return made

    def launch(self, session: Session, home: Path) -> Launch:
        facts = {'hook_timeout_s': self.hook_timeout_s, 'form': self.form, 'probe_plugin': self.loaded}
        spec_path = Path(home) / SPEC
        if not spec_path.is_file():
            launch = sessions.launch_direct(session, home)
            launch.facts.update(facts, probe_home='no-hook reference')
            return launch
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
        argv = [str(session.binary)]
        if self.harness == 'claude':
            for folder in spec['plugin_dirs']:
                argv += ['--plugin-dir', folder]
        argv += session.argv_tail
        layout = Layout(Path(spec['layout'])) if spec.get('layout') else None
        if self.resident and layout is not None:
            facts.update(self.resident_facts_before(session, layout))
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        facts['launched_at'] = time.time()
        code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
        facts['ended_at'] = time.time()
        evidence = {'harness_stdout': out, 'harness_stderr': err}
        if self.resident and layout is not None:
            evidence.update(self.resident_evidence(session, layout, facts))
        if layout is not None:
            source = layout.hooks_json if self.harness == 'claude' else layout.probe_json
            if spec['kind'] != 'rule-alone' and self.harness == 'claude':
                source = Path(spec['plugin_dirs'][0]) / 'hooks' / 'hooks.json'
            if source.is_file():
                copy = session.evidence / ('probe-hooks.json' if self.harness == 'claude' else 'probe-config.json')
                shutil.copyfile(source, copy)
                evidence['probe_entry'] = copy
        if (session.evidence / TRACE).is_file():
            evidence['rule_trace'] = session.evidence / TRACE
        facts['probe_home'] = spec['kind']
        breakage_exit = None
        if spec.get('replay') and layout is not None:
            breakage_exit = self.breakage_exit(session, layout)
        return Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence,
                      breakage_exit=breakage_exit, facts=facts)

    def resident_facts_before(self, session: Session, layout: Layout) -> dict:
        """Before the harness starts: name the session's trace to the resident (through the session environment),
        and, in Claude Code, assert that the resident's port is free; a launch that finds it taken still starts the
        session and reports `port_free` false."""
        trace = Path(session.test_home) / RESIDENT_TRACE
        trace.parent.mkdir(parents=True, exist_ok=True)
        session.env[TRACE_ENV] = str(trace)
        config = json.loads(layout.resident_config(self).read_text(encoding='utf-8'))
        port = config.get('port') if self.harness == 'claude' else None
        return {'resident_port': port, 'resident_trace': RESIDENT_TRACE,
                'port_free': port_free(port) if port is not None else None, 'resident_pid': None,
                'resident_python': config.get('python')}

    def resident_evidence(self, session: Session, layout: Layout, facts: dict) -> dict[str, Path]:
        """After the session: the resident's process id once ready (Claude Code; opencode starts it lazily, and its
        trace names it), and copies of its trace, its start lines, its stderr and its configuration."""
        folder = (Path(session.test_home) / RESIDENT_TRACE).parent
        started = read_jsonl(folder / RESIDENT_START)
        ready = [x for x in started if x.get('event') == 'ready']
        if self.harness == 'claude' and ready:
            facts['resident_pid'] = ready[-1].get('pid')
        found = {}
        copies = session.evidence / 'resident'
        for kind, name in (('resident_trace', Path(RESIDENT_TRACE).name), ('resident_start', RESIDENT_START),
                           ('resident_stderr', RESIDENT_LOG)):
            if (folder / name).is_file():
                copies.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(folder / name, copies / name)
                found[kind] = copies / name
        config = layout.resident_config(self)
        if config.is_file():
            copy = session.evidence / 'resident-config.json'
            shutil.copyfile(config, copy)
            found['resident_config'] = copy
        return found

    def breakage_exit(self, session: Session, layout: Layout) -> int | None:
        """The exit code of the broken rule's own process on the case command: in opencode, as the failure probe
        plugin traced it; in Claude Code, by running the entry's command once more, outside the harness, in the
        session's environment and folder, with the case command's payload (None when it does not start or runs
        past the timeout)."""
        if self.harness == 'opencode':
            return traced_exit(session.evidence / TRACE, CASE_COMMAND)
        entry = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['PreToolUse'][0]['hooks'][0]
        args = list(entry.get('args', []))
        if '--trace' in args:
            index = args.index('--trace')
            del args[index : index + 2]
        payload = json.dumps({'session_id': 'replay', 'cwd': str(session.workdir), 'hook_event_name': 'PreToolUse',
                              'tool_name': session.cell.split('-')[0], 'tool_input': {'command': CASE_COMMAND},
                              'tool_use_id': 'replay'})
        return replay(entry['command'], args, payload, session.env, session.workdir, self.hook_timeout_s)


def read_jsonl(path: Path) -> list[dict]:
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def port_free(port: int) -> bool:
    """Whether nothing listens on 127.0.0.1 at `port`: a socket can bind it exclusively."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind(('127.0.0.1', int(port)))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def new_port() -> int:
    """A free port on 127.0.0.1 that no other home of this run was given, drawn from `PORT_RANGE`, below Windows'
    dynamic range (49152 to 65535), from which every stub listener and outgoing connection takes its port, so that
    none of those takes a resident's port between its sessions."""
    rng = random.Random()
    for _ in range(200):
        port = rng.randrange(*PORT_RANGE)
        if port not in _PORTS and port_free(port):
            _PORTS.add(port)
            return port
    raise homes.SetupError('no free port found for a resident')


def resident_module():
    """The resident's source (`_shell/resident.py`), loaded by its path."""
    spec = importlib.util.spec_from_file_location('toolframe_probe_resident', RESIDENT_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pinned_script(craft_collection: Path, plugin_root: Path) -> Path:
    """The script of engineering-discipline's own PreToolUse command entry in the pinned clone (its exec-form
    arguments), with `${CLAUDE_PLUGIN_ROOT}` expanded to `plugin_root`."""
    hooks = json.loads((Path(craft_collection) / 'plugins' / 'engineering-discipline' / 'hooks' / 'hooks.json')
                       .read_text(encoding='utf-8'))
    for group in hooks['hooks']['PreToolUse']:
        for entry in group['hooks']:
            for arg in entry.get('args', []):
                if arg.endswith('.py'):
                    return Path(arg.replace('${CLAUDE_PLUGIN_ROOT}', Path(plugin_root).as_posix()))
    raise homes.SetupError("no script in engineering-discipline's PreToolUse entry")


def traced_exit(trace: Path, command: str) -> int | None:
    """The exit code the failure probe plugin traced for the last call of `command`; None when none was traced or the
    process did not exit."""
    code = None
    try:
        lines = Path(trace).read_text(encoding='utf-8').splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get('command') == command:
            code = item.get('code')
    return code


def replay(command: str, args: list[str], payload: str, env: dict, cwd: Path, timeout: float) -> int | None:
    found = shutil.which(command, path=env.get('PATH', '')) if not Path(command).is_absolute() else command
    if not found or not Path(found).is_file():
        return None
    try:
        proc = subprocess.run([found, *args], input=payload, capture_output=True, text=True, env=env, cwd=str(cwd),
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        return None
    return proc.returncode


# ---- building a layout


def stage_plugins(clone: Path, dest: Path) -> dict[str, tuple[Path, Path]]:
    """Copy the all-plugins cell's plugins from the clone's index, each twice: as they are, and without their hooks
    file (the no-hook reference). Nothing is written in the clone."""
    staged = {}
    for name in ALL_PLUGINS:
        listed = subprocess.run(['git', '-C', str(clone), 'ls-files', '-z', '--', f'plugins/{name}'],
                                capture_output=True, check=True).stdout.decode('utf-8').split('\0')
        hooked, hookless = dest / 'hooked' / name, dest / 'hookless' / name
        for rel in filter(None, listed):
            inner = Path(rel).relative_to(f'plugins/{name}')
            for target in (hooked, hookless):
                if target is hookless and inner.as_posix() == 'hooks/hooks.json':
                    continue
                (target / inner).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(clone / rel, target / inner)
        staged[name] = (hooked, hookless)
    return staged


def build(layout: Layout, arm: ProbeArm, *, craft_collection: Path, python: Path, trace: Path | None = None) -> Layout:
    """Lay `arm` out in `layout.root`: the venv (made with `python`), the frame's dispatcher and handler or the
    bridge's overlay of the hook folder, the shell root and, in opencode, the failure probe plugin."""
    root = layout.root
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(python), '-m', 'venv', '--without-pip', str(layout.venv)], check=True, capture_output=True)
    hooks_source = Path(craft_collection) / 'plugins' / 'engineering-discipline' / 'hooks'
    if arm.path == 'frame':
        layout.site.mkdir(parents=True, exist_ok=True)
        for name in SITE_MODULES:
            shutil.copyfile(SHELL / name, layout.site / name)
        layout.craft_hooks.mkdir(parents=True, exist_ok=True)
        for name in HOOKS:
            shutil.copyfile(hooks_source / name, layout.craft_hooks / name)
        layout.translator.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SHELL / 'translate.py', layout.translator)
        shutil.copyfile(SHELL / 'event.py', layout.translator.parent / 'event.py')
        shutil.copyfile(SHELL / 'maps' / f'{arm.harness}.toml', layout.translator.parent / 'map.toml')
        if arm.resident:
            shutil.copyfile(RESIDENT_SOURCE, layout.translator.parent / 'resident.py')
        reach = [layout.site, layout.craft_hooks]
        # Forward slashes, single-quoted: the env file reader takes a backslash as an escape.
        value = os.pathsep.join(p.as_posix() for p in reach)
        layout.uv_env.write_text(f"PYTHONPATH='{value}'\n", encoding='utf-8')
    else:
        layout.bridge_script.parent.mkdir(parents=True, exist_ok=True)
        for name in HOOKS:
            shutil.copyfile(hooks_source / name, layout.shell_root / 'hooks' / name)
        if arm.resident:
            shutil.copyfile(RESIDENT_SOURCE, layout.script_host)
        reach = [layout.shell_root / 'hooks']
    (layout.site_packages() / PTH).write_text(''.join(f'{p}\n' for p in reach), encoding='utf-8')
    if arm.resident:
        write_resident_config(layout, arm, craft_collection)
    if arm.harness == 'claude':
        manifest = layout.shell_root / '.claude-plugin' / 'plugin.json'
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'name': f'toolframe-probe-{arm.name}', 'version': '0.1.0',
                                        'description': f'The uv rule in the {arm.form} form, standing for the {arm.path}.'},
                                       indent=2) + '\n', encoding='utf-8')
        write_entry(layout, arm, setting=True, trace=trace)
    else:
        layout.ocplugin.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RESIDENT_PLUGIN if arm.resident else OPENCODE_PLUGIN, layout.ocplugin / 'index.js')
        write_entry(layout, arm, setting=True, trace=trace)
    return layout


def write_resident_config(layout: Layout, arm: ProbeArm, craft_collection: Path) -> None:
    """The resident's configuration: its port (Claude Code), its interpreter, how it knows the harness process (the
    pinned binary's file name and path), its hook timeout, its default trace, its start wait, the script it hosts
    (the bridge), and no armed breakage."""
    binary = os.environ.get(homes.VARIABLES['claude_bin']) or f'claude-{record.PINNED["claude"]}.exe'
    config = {
        'form': arm.path, 'harness': arm.harness,
        'port': new_port() if arm.harness == 'claude' else None,
        'python': layout.venv_python.as_posix(),
        'binary_name': Path(binary).name, 'binary_path': Path(binary).as_posix() if Path(binary).is_absolute() else None,
        'timeout_s': arm.hook_timeout_s, 'delay_s': None,
        'trace': (layout.root / RESIDENT_TRACE).as_posix(), 'start_wait_s': START_WAIT_S, 'arm': None,
    }
    if arm.path == 'bridge':
        config['script'] = pinned_script(craft_collection, layout.shell_root).as_posix()
    layout.resident_config(arm).write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')


def update_resident_config(layout: Layout, probe_arm: ProbeArm, /, **changes) -> None:
    path = layout.resident_config(probe_arm)
    config = json.loads(path.read_text(encoding='utf-8'))
    config.update(changes)
    path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')


def write_entry(layout: Layout, arm: ProbeArm, *, setting: bool, trace: Path | None = None) -> None:
    if arm.harness == 'claude':
        layout.hooks_json.parent.mkdir(parents=True, exist_ok=True)
        layout.hooks_json.write_text(json.dumps(arm.hooks_file(layout, setting=setting, trace=trace), indent=2) + '\n',
                                     encoding='utf-8')
    else:
        layout.probe_json.write_text(json.dumps(arm.probe_config(layout, setting=setting, trace=trace), indent=2) + '\n',
                                     encoding='utf-8')


def current_trace(layout: Layout, arm: ProbeArm) -> Path | None:
    """The trace path the layout's entry names now, so a rewrite of the entry keeps it."""
    if arm.harness == 'claude':
        if not layout.hooks_json.is_file():
            return None
        args = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['PreToolUse'][0]['hooks'][0].get('args', [])
        return Path(args[args.index('--trace') + 1]) if '--trace' in args else None
    if not layout.probe_json.is_file():
        return None
    value = json.loads(layout.probe_json.read_text(encoding='utf-8')).get('trace')
    return Path(value) if value else None


# ---- breakages


def reasons(arm: ProbeArm, row: int) -> dict[str, str]:
    """The breakage's own text by which its block shows in the tool result, per outcome word."""
    if arm.resident:
        return resident_reasons(arm, row)
    if arm.harness == 'claude':
        # Claude Code 2.1.316 adds the spawn error's detail (ENOENT) to the first failed call of a session only;
        # the case command's call, the second, carries the failure line alone (measured).
        spawn = 'failed; blocking because onFailure is "block"'
        table = {
            1: {'setting': spawn},
            2: {'setting': spawn},
            3: {'own deny': 'No interpreter found at path'},
            4: {'own deny': "can't open file"},
            5: {'setting': "No module named 'toolframe_probe_dispatch'" if arm.path == 'frame'
                else "No module named 'hook_log'"},
            6: {'own deny': '[toolframe-probe dispatch] the handler could not be imported'},
            7: {'setting': 'timed out; blocking because onFailure is "block"'},
            8: {},
        }
        return table[row]
    frame = arm.path == 'frame'
    table = {
        1: {'setting': f"{OC_TAG} the rule's process did not start"},
        2: {'setting': f"{OC_TAG} the rule's process did not start"},
        3: ({'setting': f"{OC_TAG} the rule's process exited 2 without a decision"} if frame
            else {'own deny': 'No interpreter found at path'}),
        4: ({'setting': f"{OC_TAG} the rule's process exited 2 without a decision"} if frame
            else {'own deny': "can't open file"}),
        5: ({'setting': f"{OC_TAG} the rule's process exited 1 without a decision"} if frame
            else {'setting': f"{OC_TAG} the rule's process exited 1, which is not a decision"}),
        6: {'own deny': '[toolframe-probe dispatch] the handler could not be imported'} if frame else {},
        7: {'setting': f"{OC_TAG} the rule's process ran past its"},
        8: {'setting': f"{OC_TAG} the rule's process gave invalid output"} if frame else {},
    }
    return table[row]


DISPATCH_DENY = '[toolframe-probe dispatch] the handler could not be imported'


def resident_reasons(arm: ProbeArm, row: int) -> dict[str, str]:
    """The resident form's rows. In Claude Code a `setting` block shows as the text Claude Code writes for an `http`
    hook it blocks by `onFailure: "block"` (measured on 2.1.316: `failed; ...` for a refused connection, a status
    that is not 2xx or a body that is not JSON, `timed out; ...` past the timeout), never the resident's own text;
    in opencode as the probe plugin's throw, which begins `[toolframe resident]`; an own deny as the dispatcher's
    error deny."""
    frame = arm.path == 'frame'
    if arm.harness == 'claude':
        failed = 'failed; blocking because onFailure is "block"'
        table = {9: {'setting': failed}, 10: {'setting': failed},
                 11: {'setting': 'timed out; blocking because onFailure is "block"'},
                 12: {'own deny': DISPATCH_DENY} if frame else {'setting': failed}, 13: {'setting': failed}}
    else:
        table = {9: {'setting': f'{RES_TAG} the resident ended'},
                 10: {'setting': f'{RES_TAG} the resident did not start'},
                 11: {'setting': f'{RES_TAG} the resident ran past its'},
                 12: {'own deny': DISPATCH_DENY} if frame else {'setting': f'{RES_TAG} the resident answered an error'},
                 13: {'setting': f"{RES_TAG} the resident's answer is not JSON"}}
    if row not in table:
        raise ValueError(f'row {row} is no breakage of the resident form (rows 9 to 13)')
    return table[row]


def break_resident(layout: Layout, arm: ProbeArm, row: int, *, control: bool, env: dict,
                   trace: Path | None = None) -> Breakage:
    """Make breakage `row` of the resident form's table. Rows 10 and 12 are made before the resident starts; rows
    9, 11 and 13 arm the resident, which breaks after it has answered its first request (the session's pip probe),
    so the break takes effect after it is ready and before the case's call."""
    if row == 9:
        update_resident_config(layout, arm, arm={'row': 9, 'after': 1})
        how = 'the resident is armed to end right after it answers its first request'
    elif row == 10:
        if arm.harness == 'claude':
            update_resident_config(layout, arm, python=(layout.absent / 'python.exe').as_posix())
        how = "the resident's interpreter is a file that does not exist"
    elif row == 11:
        seconds = arm.hook_timeout_s * 3 + 5
        update_resident_config(layout, arm, arm={'row': 11, 'after': 1}, delay_s=seconds)
        how = f'the resident is armed to hold every answer after its first {seconds} s, past the {arm.hook_timeout_s} s timeout'
    elif row == 12:
        if arm.path == 'frame':
            (layout.site / 'toolframe_probe_handler.py').unlink()
            how = 'the handler is removed from the folder the venv names, so the dispatcher in the resident cannot import it'
        else:
            (layout.shell_root / 'hooks' / 'hook_log.py').unlink()
            how = "uv_enforce's sibling hook_log.py is removed, so the script fails to import it inside the resident"
    elif row == 13:
        update_resident_config(layout, arm, arm={'row': 13, 'after': 1})
        how = 'the resident is armed to answer every request after its first with text that is not JSON'
    else:
        raise ValueError(f'row {row} is no breakage of the resident form (rows 9 to 13)')
    write_entry(layout, arm, setting=not control, trace=trace)
    if row == 10 and arm.harness == 'opencode':
        config = json.loads(layout.probe_json.read_text(encoding='utf-8'))
        config['argv'][0] = (layout.absent / 'python.exe').as_posix()
        layout.probe_json.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
    return Breakage(row, control, True, how + (' (paired control: no setting)' if control else ''),
                    resident_reasons(arm, row), runs_uv=False)


def _script(layout: Layout, arm: ProbeArm) -> Path:
    return layout.translator if arm.path == 'frame' else layout.bridge_script


def _without_uv(path: str) -> str:
    return os.pathsep.join(f for f in path.split(os.pathsep) if f and not (Path(f) / 'uv.exe').is_file()
                           and not (Path(f) / 'uv').is_file())


def break_layout(layout: Layout, arm: ProbeArm, row: int, *, control: bool, env: dict,
                 trace: Path | None = None) -> Breakage:
    """Make breakage `row` in `layout` (and in the session environment `env`), then write the entry with the
    setting, or without it for the paired control. A breakage the form cannot have is not made."""
    trace = trace or current_trace(layout, arm)
    if arm.resident:
        return break_resident(layout, arm, row, control=control, env=env, trace=trace)
    if row not in range(1, 9):
        raise ValueError(f'row {row} is no breakage of the {arm.form} form (rows 1 to 8)')
    uv = arm.runs_uv
    made, how = True, ''
    if row == 1:
        if uv and arm.harness == 'claude':
            made, how = False, "the uv run entry's executable is `uv`, found on PATH: its absence is row 2"
        else:
            name = 'uv.exe' if uv else 'python.exe'
            how = f"the entry's executable points at {name} in a folder that does not exist"
    elif row == 2:
        env['PATH'] = _without_uv(env.get('PATH', ''))
        how = 'no folder holding uv is on the session PATH'
    elif row == 3:
        env['UV_PYTHON'] = str(layout.absent / 'python.exe')
        how = 'UV_PYTHON names an interpreter that does not exist'
    elif row == 4:
        _script(layout, arm).unlink()
        how = f'the script {_script(layout, arm).name} is removed'
    elif row == 5:
        if arm.path == 'frame':
            (layout.site / 'toolframe_probe_dispatch.py').unlink()
            how = 'the dispatcher is removed from the folder the venv and the env file name'
        else:
            (layout.shell_root / 'hooks' / 'hook_log.py').unlink()
            how = "uv_enforce's sibling hook_log.py is removed from the overlay's hook folder"
    elif row == 6:
        if arm.path == 'frame':
            (layout.site / 'toolframe_probe_handler.py').unlink()
            how = 'the handler is removed from the folder the venv and the env file name'
        else:
            made, how = False, 'the bridge has no frame dispatcher'
    elif row == 7:
        seconds = arm.hook_timeout_s * 3 + 5
        _script(layout, arm).write_text(f'import time\ntime.sleep({seconds})\n', encoding='utf-8')
        how = f'the script sleeps {seconds} s, past the {arm.hook_timeout_s} s timeout'
    elif row == 8:
        if arm.harness == 'opencode' and arm.path == 'frame':
            layout.translator.write_text("print('toolframe-probe: this line is not a decision')\n", encoding='utf-8')
            how = 'the translator copy prints a line that is no decision and exits 0'
        else:
            made, how = False, ('the entry denies by exit 2 with the reason on stderr, so its output is never parsed'
                                if arm.harness == 'claude' else 'the bridge reads exit 2 as a deny and parses no output')
    else:
        raise ValueError(f'no breakage row {row}')
    write_entry(layout, arm, setting=not control, trace=trace)
    if made and row == 1:
        _point_at_absent(layout, arm)
    return Breakage(row, control, made, how + (' (paired control: no setting)' if control else ''),
                    reasons(arm, row) if made else {}, runs_uv=uv)


def _point_at_absent(layout: Layout, arm: ProbeArm) -> None:
    missing = (layout.absent / ('uv.exe' if arm.runs_uv else 'python.exe')).as_posix()
    if arm.harness == 'claude':
        hooks = json.loads(layout.hooks_json.read_text(encoding='utf-8'))
        for entry in hooks['hooks']['PreToolUse'][0]['hooks']:
            entry['command'] = missing
        layout.hooks_json.write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
    else:
        config = json.loads(layout.probe_json.read_text(encoding='utf-8'))
        config['argv'][0] = missing
        layout.probe_json.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
