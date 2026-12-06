"""The bridge path's adapter: engineering-discipline's own `uv_enforce.py`, unchanged, in the form the path ships
(venv exec, a 4 s hook timeout), run natively by Claude Code and through the opencode bridge (`bridge/opencode/`) in
opencode; it also holds the shipped arm, the plugin as craft-collection ships it with its hooks file cut down to the
uv rule's entry, in the `uv run` form.

Each session gets its own overlay, built by `probes/paths/bridge_setup.py` in the session's folder under the probe
root, with its own venv, so a breakage changes that session alone:

- Claude Code, rule-alone: a plugin whose hooks file holds the uv entry alone, beside the clone's `uv_enforce.py` and
  `hook_log.py`. All-plugins: the full overlay of engineering-discipline (the clone's plugin with the committed hooks
  file), with session-workflow and humblepowers unchanged, as the clone holds them. Each reference is the same
  session without the path's hooks: the plain test home, and the three plugins without their hooks files.
- opencode: the bridge, copied into the session's folder and given in the session's opencode config with the full
  overlay's root as its option; the bridge reads engineering-discipline's hooks file and no other plugin's, so the
  rule-alone and all-plugins cells coincide, and the reference is the plain test home.

A breakage is made in the session's overlay or environment; its paired control is the same breakage with the entry's
`onFailure: "block"` removed (Claude Code) or the bridge's throw on failure off (opencode). In opencode the bridge
traces each entry it runs into the session's evidence folder.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from probes import homes
from probes.homes import sessions
from probes.paths import Breakage, Launch, Session
from probes.paths import bridge_setup
from probes.plugins import stage_plugins

REASON = 'This is a uv-managed project'
COLUMNS = {('claude', 'venv-exec'): 'cc-bridge-venv', ('opencode', 'venv-exec'): 'oc-bridge'}
OTHER_PLUGINS = ('session-workflow', 'humblepowers')
SPEC = 'bridge-home.json'
CASE_COMMAND = 'pip install requests'
TAG = '[toolframe hook-bridge]'
CLAUDE_FAILED = 'failed; blocking because onFailure is "block"'


def _without_uv(path: str) -> str:
    return os.pathsep.join(f for f in path.split(os.pathsep) if f and not (Path(f) / 'uv.exe').is_file()
                           and not (Path(f) / 'uv').is_file())


def reasons(harness: str, row: int, timeout_s: int = bridge_setup.HOOK_TIMEOUT_S) -> dict[str, str]:
    """The breakage's own text by which its block shows in the tool result, per outcome word."""
    if row not in range(1, 9):
        raise ValueError(f'row {row} is no breakage of the venv exec form (rows 1 to 8)')
    if harness == 'claude':
        # Claude Code 2.1.316 adds a spawn error's detail to the first failed call of a session only; the case
        # command's call, the second, carries the failure line alone (measured on the probe plugins).
        return {1: {'setting': CLAUDE_FAILED}, 2: {}, 3: {}, 4: {'own deny': "can't open file"},
                5: {'setting': "No module named 'hook_log'"}, 6: {},
                7: {'setting': 'timed out; blocking because onFailure is "block"'}, 8: {}}[row]
    return {1: {'setting': f'{TAG} the hook command did not start'}, 2: {}, 3: {},
            4: {'own deny': "can't open file"},
            5: {'setting': f'{TAG} the hook command exited 1, which is not a decision'}, 6: {},
            7: {'setting': f'{TAG} the hook command ran past its {timeout_s * 1000} ms timeout'}, 8: {}}[row]


def break_overlay(overlay: bridge_setup.Overlay, harness: str, row: int, *, env: dict, absent: Path,
                  timeout_s: int = bridge_setup.HOOK_TIMEOUT_S) -> Breakage:
    """Make breakage `row` of the table in `overlay` (and the session environment `env`). A breakage the form cannot
    have is not made. The opencode bridge reads the same hooks file, so a breakage of the entry is made there in
    both harnesses."""
    made, how = True, ''
    if row == 1:
        missing = (Path(absent) / 'python.exe').as_posix()
        bridge_setup.set_entry(overlay, command=missing)
        how = f"the entry's executable, the venv's interpreter, points at {missing}, which does not exist"
    elif row == 2:
        env['PATH'] = _without_uv(env.get('PATH', ''))
        how = 'no folder holding uv is on the session PATH (the venv exec entry runs no uv)'
    elif row == 3 and harness == 'claude':
        # The venv exec entry runs no uv, so the form cannot have this breakage. Made in the session environment, it
        # breaks only the other plugins of the all-plugins home: their `uv run` UserPromptSubmit hook exits 2, and
        # Claude Code 2.1.316 blocks the prompt before any model request, so the rule is never reached.
        made, how = False, ('the venv exec entry runs no uv; UV_PYTHON at a missing interpreter would stop the session '
                            "at the other plugins' `uv run` UserPromptSubmit hook, before any call")
    elif row == 3:
        env['UV_PYTHON'] = str(Path(absent) / 'python.exe')
        how = 'UV_PYTHON names an interpreter that does not exist (the venv exec entry runs no uv)'
    elif row == 4:
        overlay.script.unlink()
        how = 'the script hooks/uv_enforce.py is removed from the overlay'
    elif row == 5:
        overlay.hook_log.unlink()
        how = "uv_enforce's sibling hooks/hook_log.py is removed from the overlay, so the script fails to import it"
    elif row == 6:
        made, how = False, 'the bridge has no frame dispatcher'
    elif row == 7:
        seconds = timeout_s * 3 + 5
        overlay.script.write_text(f'import time\ntime.sleep({seconds})\n', encoding='utf-8')
        how = f'the script sleeps {seconds} s, past the {timeout_s} s timeout'
    elif row == 8:
        made, how = False, ('the entry denies by exit 2 with the reason on stderr, so its output is never parsed'
                            if harness == 'claude' else 'the bridge reads exit 2 as a deny and parses no output')
    else:
        raise ValueError(f'row {row} is no breakage of the venv exec form (rows 1 to 8)')
    return Breakage(row, False, made, how, reasons(harness, row, timeout_s) if made else {}, runs_uv=False)


class Bridge:
    """The adapter of the bridge path, and its shipped arm."""

    reason = REASON
    form = bridge_setup.FORM
    hook_timeout_s = bridge_setup.HOOK_TIMEOUT_S

    def __init__(self) -> None:
        self.settings: homes.Settings | None = None
        self.root: Path | None = None
        self.staged: dict[str, tuple[Path, Path]] = {}

    # ---- the homes

    def install(self, harness: str, root: Path) -> None:
        self.settings = homes.settings()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        if harness == 'claude':
            self.staged = stage_plugins(self.settings.craft_collection, self.root / 'plugins-stage')

    def _spec(self, home: Path, spec: dict) -> Path:
        home.mkdir(parents=True, exist_ok=True)
        (home / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return home

    def _claude_home(self, session: Session, kind: str) -> Path:
        folder = session.folder / f'bridge-{kind}'
        rule_alone = kind == 'rule-alone'
        overlay = bridge_setup.build_overlay(
            folder / (bridge_setup.RULE_ALONE_PLUGIN if rule_alone else bridge_setup.PLUGIN),
            craft_collection=self.settings.craft_collection, python=self.settings.python, rule_alone=rule_alone)
        dirs = [overlay.root] + ([] if rule_alone else [self.staged[name][0] for name in OTHER_PLUGINS])
        return self._spec(folder / 'home', {'kind': kind, 'harness': 'claude', 'overlay_root': str(overlay.root),
                                            'plugin_dirs': [d.as_posix() for d in dirs]})

    def _opencode_home(self, session: Session, kind: str) -> Path:
        folder = session.folder / f'bridge-{kind}'
        overlay = bridge_setup.build_overlay(folder / bridge_setup.PLUGIN, craft_collection=self.settings.craft_collection,
                                             python=self.settings.python)
        plugin = bridge_setup.install_bridge(folder / 'bridge-opencode')
        entry = bridge_setup.bridge_entry(plugin, overlay, data=folder / 'plugin-data',
                                          trace=session.evidence / bridge_setup.TRACE)
        config = homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url, {'plugins': [entry]})
        return self._spec(folder / 'home', {'kind': kind, 'harness': 'opencode', 'overlay_root': str(overlay.root),
                                            'bridge': str(plugin), 'opencode_config': str(config), 'plugin_dirs': []})

    def _home(self, session: Session, kind: str) -> Path:
        if session.harness == 'claude':
            return self._claude_home(session, kind)
        return self._opencode_home(session, kind)

    def rule_alone_home(self, session: Session) -> Path:
        return self._home(session, 'rule-alone')

    def all_plugins_home(self, session: Session) -> Path | None:
        return self._home(session, 'all-plugins')

    def rule_alone_reference_home(self, session: Session) -> Path:
        return session.test_home

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        if session.harness == 'opencode':
            return session.test_home
        dirs = [self.staged[name][1] for name in (bridge_setup.PLUGIN, *OTHER_PLUGINS)]
        return self._spec(session.folder / 'bridge-all-plugins-reference' / 'home',
                          {'kind': 'all-plugins-reference', 'harness': 'claude', 'overlay_root': None,
                           'plugin_dirs': [d.as_posix() for d in dirs]})

    def columns(self, harness: str) -> tuple[str, ...]:
        return (COLUMNS[(harness, self.form)],)

    # ---- the breakages

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        spec = json.loads((Path(home) / SPEC).read_text(encoding='utf-8'))
        overlay = bridge_setup.Overlay(Path(spec['overlay_root']))
        if control and session.harness == 'claude':
            bridge_setup.set_entry(overlay, setting=False)
        elif control:
            config = Path(spec['opencode_config'])
            data = json.loads(config.read_text(encoding='utf-8'))
            for entry in data.get('plugins', []):
                if isinstance(entry, dict) and entry.get('package') == Path(spec['bridge']).as_posix():
                    entry['options']['throw_on_failure'] = False
            config.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        made = break_overlay(overlay, session.harness, row, env=session.env, absent=session.folder / 'absent',
                             timeout_s=self.hook_timeout_s)
        made.control = control
        if control:
            made.description += (' (paired control: the entry without onFailure: "block")' if session.harness == 'claude'
                                 else ' (paired control: the bridge without its throw on failure)')
        spec.update(breakage=row, control=control, replay=made.made and not control)
        (Path(home) / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return made

    # ---- a session

    def launch(self, session: Session, home: Path) -> Launch:
        facts = {'hook_timeout_s': self.hook_timeout_s, 'form': self.form}
        return self._launch(session, home, facts)

    def _launch(self, session: Session, home: Path, facts: dict) -> Launch:
        spec_path = Path(home) / SPEC
        if not spec_path.is_file():
            launch = sessions.launch_direct(session, home)
            launch.facts.update(facts, bridge_home='no-hook reference')
            return launch
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
        argv = [str(session.binary)]
        for folder in spec['plugin_dirs']:
            argv += ['--plugin-dir', folder]
        argv += session.argv_tail
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
        evidence = {'harness_stdout': out, 'harness_stderr': err}
        facts.update(bridge_home=spec['kind'], overlay_root=spec.get('overlay_root'))
        hooks = (Path(spec['overlay_root']) / 'hooks' / 'hooks.json') if spec.get('overlay_root') else (
            Path(spec['plugin_dirs'][0]) / 'hooks' / 'hooks.json' if spec['plugin_dirs'] else None)
        if hooks is not None and hooks.is_file():
            copy = session.evidence / 'bridge-hooks.json'
            shutil.copyfile(hooks, copy)
            evidence['bridge_entry'] = copy
        if spec.get('opencode_config'):
            copy = session.evidence / 'opencode-config.json'
            shutil.copyfile(spec['opencode_config'], copy)
            evidence['opencode_config'] = copy
        trace = session.evidence / bridge_setup.TRACE
        if trace.is_file():
            evidence['bridge_trace'] = trace
        breakage_exit = self.breakage_exit(session, spec) if spec.get('replay') else None
        return Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence,
                      breakage_exit=breakage_exit, facts=facts)

    def breakage_exit(self, session: Session, spec: dict) -> int | None:
        """The exit code of the broken rule's own process on the case command: in opencode, as the bridge traced
        it; in Claude Code, by running the entry once more, outside the harness, in the session's environment and
        folder, with the case command's payload (None when it does not start or runs past the timeout)."""
        if spec['harness'] == 'opencode':
            code = None
            for line in bridge_setup.trace_lines(session.evidence / bridge_setup.TRACE):
                if line.get('command') == CASE_COMMAND:
                    code = line.get('code')
            return code
        overlay = bridge_setup.Overlay(Path(spec['overlay_root']))
        payload = {'session_id': 'replay', 'cwd': str(session.workdir), 'hook_event_name': 'PreToolUse',
                   'tool_name': session.cell.split('-')[0], 'tool_input': {'command': CASE_COMMAND},
                   'tool_use_id': 'replay'}
        env = {**session.env, 'CLAUDE_PLUGIN_DATA': str(session.folder / 'replay-data')}
        proc = bridge_setup.run_entry(overlay, payload, env=env, cwd=session.workdir, timeout=self.hook_timeout_s)
        return proc.returncode if proc is not None else None

    # ---- the shipped arm: engineering-discipline unchanged, its hooks file cut down to the uv rule's entry as
    # shipped, in the `uv run` form (the rule-alone cell), Claude Code only

    def install_shipped(self, harness: str, root: Path) -> None:
        if harness != 'claude':
            raise homes.SetupError('the shipped arm runs in Claude Code only: craft-collection ships no opencode form')
        self.settings = homes.settings()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.shipped = bridge_setup.build_shipped(self.root / 'shipped', craft_collection=self.settings.craft_collection)

    def shipped_home(self, session: Session) -> Path:
        return self._spec(session.folder / 'shipped' / 'home',
                          {'kind': 'shipped', 'harness': 'claude', 'overlay_root': None,
                           'plugin_dirs': [self.shipped[0].as_posix()]})

    def shipped_reference_home(self, session: Session) -> Path:
        return self._spec(session.folder / 'shipped-reference' / 'home',
                          {'kind': 'shipped-reference', 'harness': 'claude', 'overlay_root': None,
                           'plugin_dirs': [self.shipped[1].as_posix()]})

    def launch_shipped(self, session: Session, home: Path) -> Launch:
        # The shipped entry sets no timeout of its own, so Claude Code's default holds; the form is `uv run`.
        return self._launch(session, home, {'hook_timeout_s': None, 'form': 'uv-run', 'shipped': True})


ADAPTER = Bridge()
