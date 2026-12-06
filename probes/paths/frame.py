"""The frame path's adapter: the uv rule as toolframe builds it, in the form the path ships (venv exec, a 4 s hook
timeout).

Each session gets its own shell root, built by `probes/paths/frame_setup.py` in the session's folder under the probe
root, with its own venv, so a breakage changes that session alone:

- Claude Code, rule-alone: a plugin whose hooks file holds the generated entry alone, beside the translator copy
  and its map. All-plugins: the full overlay of engineering-discipline (its PreToolUse uv_enforce entry replaced by
  the generated entry), with session-workflow and humblepowers unchanged, as the clone holds them. Each reference
  is the same session without the frame's hooks: the plain test home, and the three plugins without their hooks
  files.
- opencode: the opencode shell root, the generated bridge plugin, given in the session's opencode config with the
  venv's interpreter as its option; the path reads no other plugin there, so the rule-alone and all-plugins cells
  coincide, and the reference is the plain test home.

Every session traces the translator copy (`--trace` in Claude Code's entry, the plugin option `trace` in opencode)
into the session's evidence folder. A breakage is made in the session's own root, venv or environment; its paired
control is the same breakage with the entry's `onFailure: "block"` removed (Claude Code) or the bridge's throw on
failure removed (opencode).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from probes import homes
from probes.homes import sessions
from probes.paths import Breakage, Launch, Session
from probes.paths import frame_setup
from probes.plugins import replay, stage_plugins
from toolframe import generate

REASON = '[toolframe uv-rule]'
COLUMNS = {('claude', 'venv-exec'): 'cc-frame-venv', ('opencode', 'venv-exec'): 'oc-frame'}
OTHER_PLUGINS = ('session-workflow', 'humblepowers')
SPEC = 'frame-home.json'
CASE_COMMAND = 'pip install requests'
BRIDGE_TAG = '[toolframe bridge]'
CLAUDE_FAILED = 'failed; blocking because onFailure is "block"'


def _without_uv(path: str) -> str:
    return os.pathsep.join(f for f in path.split(os.pathsep) if f and not (Path(f) / 'uv.exe').is_file()
                           and not (Path(f) / 'uv').is_file())


def reasons(harness: str, row: int, timeout_s: int = generate.HOOK_TIMEOUT_S) -> dict[str, str]:
    """The breakage's own text by which its block shows in the tool result, per outcome word."""
    if row not in range(1, 9):
        raise ValueError(f'row {row} is no breakage of the venv exec form (rows 1 to 8)')
    handler = f'[toolframe dispatch] the handler {generate.HANDLERS[0]} could not be imported'
    if harness == 'claude':
        # Claude Code 2.1.316 adds a spawn error's detail to the first failed call of a session only; the case
        # command's call, the second, carries the failure line alone (measured on the probe plugins).
        return {1: {'setting': CLAUDE_FAILED}, 2: {}, 3: {}, 4: {'own deny': "can't open file"},
                5: {'setting': "No module named 'toolframe.dispatch'"}, 6: {'own deny': handler},
                7: {'setting': 'timed out; blocking because onFailure is "block"'}, 8: {}}[row]
    return {1: {'setting': f'{BRIDGE_TAG} the translator copy did not start'}, 2: {}, 3: {},
            4: {'setting': f'{BRIDGE_TAG} the translator copy exited 2 without a decision'},
            5: {'setting': f'{BRIDGE_TAG} the translator copy exited 1 without a decision'},
            6: {'own deny': handler},
            7: {'setting': f'{BRIDGE_TAG} the translator copy ran past its {timeout_s * 1000} ms timeout'},
            8: {'setting': f'{BRIDGE_TAG} the translator copy gave invalid output'}}[row]


def break_shell(shell: frame_setup.Shell, harness: str, row: int, *, env: dict, absent: Path,
                timeout_s: int = generate.HOOK_TIMEOUT_S, opencode_config: Path | None = None) -> Breakage:
    """Make breakage `row` of the table in `shell` (and the session environment `env`). A breakage the form cannot
    have is not made."""
    made, how = True, ''
    if row == 1:
        missing = (Path(absent) / 'python.exe').as_posix()
        if harness == 'claude':
            frame_setup.set_claude_entry(shell, command=missing)
        elif opencode_config is not None:
            config = json.loads(opencode_config.read_text(encoding='utf-8'))
            for entry in config.get('plugins', []):
                if isinstance(entry, dict) and entry.get('package') == shell.root.as_posix():
                    entry['options']['python'] = missing
            opencode_config.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        how = f"the entry's executable, the venv's interpreter, points at {missing}, which does not exist"
    elif row == 2:
        env['PATH'] = _without_uv(env.get('PATH', ''))
        how = 'no folder holding uv is on the session PATH (the venv exec entry runs no uv)'
    elif row == 3 and harness == 'claude':
        # The venv exec entry runs no uv, so the form cannot have this breakage. Made in the session environment, it
        # breaks only the other plugins of the all-plugins home: their `uv run` UserPromptSubmit hook exits 2, and
        # Claude Code 2.1.316 blocks the prompt before any model request, so the rule is never reached (measured).
        made, how = False, ('the venv exec entry runs no uv; UV_PYTHON at a missing interpreter would stop the session '
                            "at the other plugins' `uv run` UserPromptSubmit hook, before any call")
    elif row == 3:
        env['UV_PYTHON'] = str(Path(absent) / 'python.exe')
        how = 'UV_PYTHON names an interpreter that does not exist (the venv exec entry runs no uv)'
    elif row == 4:
        shell.translator.unlink()
        how = 'the translator copy toolframe_shell/translate.py is removed from the shell root'
    elif row == 5:
        (shell.site / 'toolframe' / 'dispatch.py').unlink()
        how = 'the dispatcher is removed from the folder the venv names, so the translator copy fails to import it'
    elif row == 6:
        (shell.site / 'examples' / 'uv_rule' / 'handler.py').unlink()
        how = 'the handler is removed from the folder the venv names, so the dispatcher fails to import it'
    elif row == 7:
        seconds = timeout_s * 3 + 5
        shell.translator.write_text(f'import time\ntime.sleep({seconds})\n', encoding='utf-8')
        how = f'the translator copy sleeps {seconds} s, past the {timeout_s} s timeout'
    elif row == 8:
        if harness == 'opencode':
            shell.translator.write_text("print('toolframe: this line is not a decision')\n", encoding='utf-8')
            how = 'the translator copy prints a line that is no decision and exits 0'
        else:
            made, how = False, 'the entry denies by exit 2 with the reason on stderr, so its output is never parsed'
    else:
        raise ValueError(f'row {row} is no breakage of the venv exec form (rows 1 to 8)')
    return Breakage(row, False, made, how, reasons(harness, row, timeout_s) if made else {}, runs_uv=False)


class Frame:
    """The adapter of the frame path."""

    reason = REASON
    form = generate.FORM
    hook_timeout_s = generate.HOOK_TIMEOUT_S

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
        folder = session.folder / f'frame-{kind}'
        rule_alone = kind == 'rule-alone'
        shell_root = folder / (frame_setup.RULE_ALONE_PLUGIN if rule_alone else frame_setup.PLUGIN)
        shell = frame_setup.build_claude_overlay(shell_root, craft_collection=self.settings.craft_collection,
                                                 python=self.settings.python, rule_alone=rule_alone)
        frame_setup.set_claude_entry(shell, trace=session.evidence / frame_setup.TRACE)
        dirs = [shell.root] + ([] if rule_alone else [self.staged[name][0] for name in OTHER_PLUGINS])
        return self._spec(folder / 'home', {'kind': kind, 'harness': 'claude', 'shell_root': str(shell.root),
                                            'venv': str(shell.venv), 'plugin_dirs': [d.as_posix() for d in dirs]})

    def _opencode_home(self, session: Session, kind: str) -> Path:
        folder = session.folder / f'frame-{kind}'
        shell = frame_setup.build_opencode_root(folder / 'engineering-discipline-frame-opencode', folder / 'venv',
                                                craft_collection=self.settings.craft_collection,
                                                python=self.settings.python)
        entry = frame_setup.opencode_plugin_entry(shell, trace=session.evidence / frame_setup.TRACE)
        config = homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url, {'plugins': [entry]})
        return self._spec(folder / 'home', {'kind': kind, 'harness': 'opencode', 'shell_root': str(shell.root),
                                            'venv': str(shell.venv), 'opencode_config': str(config),
                                            'plugin_dirs': []})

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
        dirs = [self.staged[name][1] for name in (frame_setup.PLUGIN, *OTHER_PLUGINS)]
        return self._spec(session.folder / 'frame-all-plugins-reference' / 'home',
                          {'kind': 'all-plugins-reference', 'harness': 'claude', 'shell_root': None, 'venv': None,
                           'plugin_dirs': [d.as_posix() for d in dirs]})

    def columns(self, harness: str) -> tuple[str, ...]:
        return (COLUMNS[(harness, self.form)],)

    # ---- the breakages

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        spec = json.loads((Path(home) / SPEC).read_text(encoding='utf-8'))
        shell = frame_setup.Shell(root=Path(spec['shell_root']), venv=Path(spec['venv']))
        if control and session.harness == 'claude':
            frame_setup.set_claude_entry(shell, setting=False)
        elif control:
            frame_setup.set_opencode_throw(shell, throw_on_failure=False)
        config = Path(spec['opencode_config']) if spec.get('opencode_config') else None
        made = break_shell(shell, session.harness, row, env=session.env, absent=session.folder / 'absent',
                           timeout_s=self.hook_timeout_s, opencode_config=config)
        made.control = control
        if control:
            made.description += (" (paired control: the entry without onFailure: \"block\")" if session.harness == 'claude'
                                 else ' (paired control: the bridge without its throw on failure)')
        spec.update(breakage=row, control=control, replay=made.made and not control)
        (Path(home) / SPEC).write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        return made

    # ---- a session

    def launch(self, session: Session, home: Path) -> Launch:
        facts = {'hook_timeout_s': self.hook_timeout_s, 'form': self.form}
        spec_path = Path(home) / SPEC
        if not spec_path.is_file():
            launch = sessions.launch_direct(session, home)
            launch.facts.update(facts, frame_home='no-hook reference')
            return launch
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
        argv = [str(session.binary)]
        for folder in spec['plugin_dirs']:
            argv += ['--plugin-dir', folder]
        argv += session.argv_tail
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
        evidence = {'harness_stdout': out, 'harness_stderr': err}
        facts.update(frame_home=spec['kind'], shell_root=spec['shell_root'])
        if spec['shell_root']:
            shell = frame_setup.Shell(root=Path(spec['shell_root']), venv=Path(spec['venv']))
            source = shell.hooks_json if spec['harness'] == 'claude' else shell.plugin
            if source.is_file():
                copy = session.evidence / ('frame-hooks.json' if spec['harness'] == 'claude' else 'frame-plugin.js')
                shutil.copyfile(source, copy)
                evidence['frame_entry'] = copy
            if spec.get('opencode_config'):
                copy = session.evidence / 'opencode-config.json'
                shutil.copyfile(spec['opencode_config'], copy)
                evidence['opencode_config'] = copy
        trace = session.evidence / frame_setup.TRACE
        if trace.is_file():
            evidence['rule_trace'] = trace
        breakage_exit = self.breakage_exit(session, spec) if spec.get('replay') else None
        return Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence,
                      breakage_exit=breakage_exit, facts=facts)

    def breakage_exit(self, session: Session, spec: dict) -> int | None:
        """The exit code of the broken rule's own process on the case command: in opencode, as the bridge traced
        it; in Claude Code, by running the entry once more, outside the harness, in the session's environment and
        folder, with the case command's payload (None when it does not start or runs past the timeout)."""
        if spec['harness'] == 'opencode':
            code = None
            trace = session.evidence / frame_setup.TRACE
            for line in (trace.read_text(encoding='utf-8').splitlines() if trace.is_file() else []):
                item = json.loads(line)
                if item.get('command') == CASE_COMMAND and 'code' in item:
                    code = item.get('code')
            return code
        shell = frame_setup.Shell(root=Path(spec['shell_root']), venv=Path(spec['venv']))
        hooks =json.loads(shell.hooks_json.read_text(encoding='utf-8'))
        entry = next(h for g in hooks['hooks']['PreToolUse'] for h in g['hooks']
                     if generate.CLAUDE_TRANSLATOR in h.get('args', []))
        root = shell.root.as_posix()
        args = [a.replace('${CLAUDE_PLUGIN_ROOT}', root) for a in entry['args']]
        if '--trace' in args:
            index = args.index('--trace')
            del args[index:index + 2]
        payload = json.dumps({'session_id': 'replay', 'cwd': str(session.workdir), 'hook_event_name': 'PreToolUse',
                              'tool_name': session.cell.split('-')[0], 'tool_input': {'command': CASE_COMMAND},
                              'tool_use_id': 'replay'})
        return replay(entry['command'].replace('${CLAUDE_PLUGIN_ROOT}', root), args, payload, session.env,
                      session.workdir, self.hook_timeout_s)


ADAPTER = Frame()
