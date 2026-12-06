"""The frame path's setup in a test home, and its live call.

The repository holds only what the frame path changes (`probes/overlays/engineering-discipline-frame/` and
`probes/overlays/engineering-discipline-frame-opencode/`, which `toolframe/generate.py` writes). This module builds
from them, in a test home:

- the Claude Code shell root, the full overlay of engineering-discipline: the plugin's files from the pinned clone
  (`TOOLFRAME_CRAFT_COLLECTION`, its git index), with the three files of the committed root laid over them, and the
  venv the generated entry runs, at the root's `.venv`; for the rule-alone cell, a plugin whose hooks file holds the
  generated entry and nothing else, beside the same translator copy and map;
- the opencode shell root, the committed root as it is, with a venv beside it whose interpreter the session's
  opencode config gives the plugin as its option `python`.

Each venv is made with the managed interpreter (`TOOLFRAME_PYTHON`, `--without-pip`). The dispatcher and the
handler are installed in a folder of the venv (`toolframe-site/`: `toolframe`'s `__init__`, `event` and `dispatch`,
and `examples.uv_rule.handler`, no translator and no map), and one `.pth` file names that folder and the clone's
`plugins/engineering-discipline/hooks/` folder, from which the handler imports `uv_enforce`. Nothing is written in
the clone.

    python probes/paths/frame_setup.py live-call --harness <claude|opencode>

runs one session of the frame path through its adapter, in the home the refusal runner uses, whose stub asks the
shell tool for `pip install requests` and then `echo toolframe-probe`, and writes the record
`<prefix>-live-call-<harness>`: the `__file__` of the translator copy that ran, the files of the modules it had
imported before it called the dispatcher (the standard library and the modules that importing `toolframe.dispatch`
alone loads in a fresh interpreter left out), and the map it read, each relative to the shell root. Exits 0 when the
record passes, 1 when it does not, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from toolframe import generate  # noqa: E402

CLAUDE_OVERLAY = REPO / 'probes' / 'overlays' / 'engineering-discipline-frame'
OPENCODE_OVERLAY = REPO / 'probes' / 'overlays' / 'engineering-discipline-frame-opencode'
PLUGIN = 'engineering-discipline'
OVERLAID = ('hooks/hooks.json', 'toolframe_shell/translate.py', 'toolframe_shell/map.toml')
OPENCODE_FILES = ('index.js', 'toolframe_shell/translate.py', 'toolframe_shell/map.toml')
SITE_FILES = ('toolframe/__init__.py', 'toolframe/event.py', 'toolframe/dispatch.py', 'examples/__init__.py',
              'examples/uv_rule/__init__.py', 'examples/uv_rule/handler.py')
SITE = 'toolframe-site'
PTH = 'toolframe-frame.pth'
RULE_ALONE_PLUGIN = 'toolframe-uv-rule'
TRACE = 'rule-trace.jsonl'
LIVE_COMMANDS = ('pip install requests', 'echo toolframe-probe')


@dataclass(frozen=True)
class Shell:
    """One shell root and the venv its entry runs."""

    root: Path
    venv: Path

    @property
    def venv_python(self) -> Path:
        return self.venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')

    @property
    def site_packages(self) -> Path:
        found = sorted(self.venv.glob('Lib/site-packages')) + sorted(self.venv.glob('lib/python*/site-packages'))
        if not found:
            raise FileNotFoundError(f'no site-packages in the venv {self.venv}')
        return found[0]

    @property
    def site(self) -> Path:
        return self.venv / SITE

    @property
    def translator(self) -> Path:
        return self.root / generate.SHELL / 'translate.py'

    @property
    def map(self) -> Path:
        return self.root / generate.SHELL / 'map.toml'

    @property
    def hooks_json(self) -> Path:
        return self.root / 'hooks' / 'hooks.json'

    @property
    def plugin(self) -> Path:
        return self.root / 'index.js'


# ---- building


def make_venv(venv: Path, python: Path) -> None:
    subprocess.run([str(python), '-m', 'venv', '--without-pip', str(venv)], check=True, capture_output=True)


def install_site(shell: Shell, craft_collection: Path) -> None:
    """The dispatcher and the handler in the venv's folder, and the `.pth` file naming it and the clone's hooks."""
    for rel in SITE_FILES:
        target = shell.site / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, target)
    hooks = Path(craft_collection) / 'plugins' / PLUGIN / 'hooks'
    (shell.site_packages / PTH).write_text(f'{shell.site}\n{hooks}\n', encoding='utf-8')


def copy_plugin(craft_collection: Path, name: str, dest: Path) -> None:
    """The plugin's files as the clone's index lists them; nothing is written in the clone."""
    listed = subprocess.run(['git', '-C', str(craft_collection), 'ls-files', '-z', '--', f'plugins/{name}'],
                            capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    for rel in filter(None, listed):
        target = dest / Path(rel).relative_to(f'plugins/{name}')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(craft_collection) / rel, target)


def committed_entry() -> dict:
    """The generated entry as the committed Claude Code root holds it."""
    hooks = json.loads((CLAUDE_OVERLAY / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
    for group in hooks['hooks']['PreToolUse']:
        for hook in group['hooks']:
            if generate.CLAUDE_TRANSLATOR in hook.get('args', []):
                return hook
    raise ValueError('the committed hooks file holds no generated entry')


def build_claude_overlay(root: Path, *, craft_collection: Path, python: Path, rule_alone: bool = False) -> Shell:
    """The Claude Code shell root in `root` (the folder `--plugin-dir` names), with its venv at `root/.venv`."""
    root = Path(root)
    if rule_alone:
        manifest = root / '.claude-plugin' / 'plugin.json'
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'name': RULE_ALONE_PLUGIN, 'version': '0.1.0',
                                        'description': "The frame path's uv rule, its generated entry alone."},
                                       indent=2) + '\n', encoding='utf-8')
        for rel in OVERLAID[1:]:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(CLAUDE_OVERLAY / rel, root / rel)
        hooks = generate.entry_only_hooks(committed_entry())
        (root / 'hooks').mkdir(parents=True, exist_ok=True)
        (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
    else:
        copy_plugin(craft_collection, PLUGIN, root)
        for rel in OVERLAID:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(CLAUDE_OVERLAY / rel, root / rel)
    shell = Shell(root=root, venv=root / '.venv')
    make_venv(shell.venv, python)
    install_site(shell, craft_collection)
    return shell


def build_opencode_root(root: Path, venv: Path, *, craft_collection: Path, python: Path) -> Shell:
    """The opencode shell root in `root`, the committed root as it is, and its venv in `venv`."""
    for rel in OPENCODE_FILES:
        (Path(root) / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(OPENCODE_OVERLAY / rel, Path(root) / rel)
    shell = Shell(root=Path(root), venv=Path(venv))
    make_venv(shell.venv, python)
    install_site(shell, craft_collection)
    return shell


def opencode_plugin_entry(shell: Shell, *, python: Path | None = None, trace: Path | None = None) -> dict:
    """The session config's plugin entry: the shell root, with the venv's interpreter (and a trace file) as its
    options."""
    options = {'python': Path(python or shell.venv_python).as_posix()}
    if trace is not None:
        options['trace'] = Path(trace).as_posix()
    return {'package': shell.root.as_posix(), 'options': options}


def set_claude_entry(shell: Shell, *, setting: bool = True, trace: Path | None = None,
                     command: str | None = None) -> dict:
    """Rewrite the generated entry of the root's hooks file: without `onFailure` for a paired control, with a trace
    file, or with another executable; the rest of the file is kept. The entry as written."""
    hooks = json.loads(shell.hooks_json.read_text(encoding='utf-8'))
    found = None
    for group in hooks['hooks']['PreToolUse']:
        for hook in group['hooks']:
            if generate.CLAUDE_TRANSLATOR in hook.get('args', []):
                found = hook
    if found is None:
        raise ValueError(f'{shell.hooks_json} holds no generated entry')
    if not setting:
        found.pop('onFailure', None)
    if trace is not None and '--trace' not in found['args']:
        found['args'] += ['--trace', Path(trace).as_posix()]
    if command is not None:
        found['command'] = command
    shell.hooks_json.write_text(json.dumps(hooks, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return found


def set_opencode_throw(shell: Shell, throw_on_failure: bool) -> None:
    """Write the plugin again with the throw on failure kept or removed (the paired control)."""
    settings = generate.opencode_settings(throw_on_failure=throw_on_failure)
    shell.plugin.write_text(generate.opencode_plugin(shell.plugin.read_text(encoding='utf-8'), settings),
                            encoding='utf-8')


# ---- the live call


def dispatch_closure(venv_python: Path) -> dict[str, str | None]:
    """The modules, by name, with their files, that importing `toolframe.dispatch` alone loads in a fresh
    interpreter of the venv."""
    code = ('import json, sys; import toolframe.dispatch; '
            'print(json.dumps({n: getattr(m, "__file__", None) for n, m in sys.modules.items()}))')
    out = subprocess.run([str(venv_python), '-I', '-c', code], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def stdlib_prefixes(venv_python: Path) -> list[str]:
    """The folders of the venv's standard library."""
    code = ('import json, os, sys, sysconfig; p = sysconfig.get_paths(); '
            'print(json.dumps([p["stdlib"], p["platstdlib"], os.path.join(sys.base_prefix, "DLLs")]))')
    return json.loads(subprocess.run([str(venv_python), '-I', '-c', code], capture_output=True, text=True,
                                     check=True).stdout)


def _same(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a is b
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _under(path: str, folder: str) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(os.path.abspath(folder))
        return True
    except ValueError:
        return False


def _relative(path: str, root: Path) -> str:
    return Path(os.path.relpath(os.path.abspath(path), os.path.abspath(root))).as_posix()


def live_facts(line: dict, closure: dict, shell_root: Path, stdlib: list[str]) -> dict:
    """From one trace line of the translator copy: its file, its map and the files of the modules it had imported
    before it called the dispatcher, each relative to `shell_root`, with those that lie outside it."""
    modules = []
    for name, file in line['modules'].items():
        if name in closure and _same(closure[name], file):
            continue
        if name.split('.')[0] in sys.stdlib_module_names or any(_under(file, folder) for folder in stdlib):
            continue
        modules.append(_relative(file, shell_root))
    modules = sorted(set(modules))
    return {'translator_file': _relative(line['translator'], shell_root), 'map': _relative(line['map'], shell_root),
            'loaded_modules': modules, 'outside': [m for m in modules if m.startswith('../')]}


def translator_lines(trace: Path) -> list[dict]:
    """The translator copy's lines of a session's trace, which in opencode the bridge's own lines share."""
    if not Path(trace).is_file():
        return []
    lines = [json.loads(x) for x in Path(trace).read_text(encoding='utf-8').splitlines() if x.strip()]
    return [x for x in lines if 'translator' in x and 'modules' in x]


def live_call(harness: str) -> int:
    from probes import homes, paths, record, stub_model
    from probes.homes import sessions
    from probes.refusal import case_home

    settings = homes.settings()
    adapter = paths.load('frame')
    task = homes.task_of(settings.probe_root)
    prefix, out = homes.probe_prefix(task), settings.records / task
    run_dir = settings.probe_root / homes.new_id(f'live-call-{harness}')
    binary = settings.binary(harness)
    version, printed = homes.read_version(binary, run_dir / 'version', harness, keep=True)
    if version != record.PINNED[harness]:
        raise homes.SetupError(f'{binary} printed {printed!r}, not {record.PINNED[harness]}')
    adapter.install(harness, run_dir)
    cell = 'Bash-main' if harness == 'claude' else 'shell-main'
    opened = sessions.open_session(settings=settings, run_dir=run_dir, evidence_root=out, harness=harness, cell=cell,
                                   label=f'live-call-{harness}', commands=list(LIVE_COMMANDS))
    try:
        home, home_cell = case_home(adapter, opened.session)
        launch = adapter.launch(opened.session, home)
    finally:
        log = opened.close()
    evidence = sessions.session_evidence(settings, opened, launch)
    spec = json.loads((Path(home) / 'frame-home.json').read_text(encoding='utf-8'))
    shell = Shell(root=Path(spec['shell_root']), venv=Path(spec['venv']))
    trace = opened.session.evidence / TRACE
    lines = translator_lines(trace)
    closure = dispatch_closure(shell.venv_python)
    closure_file = opened.session.evidence / 'dispatch-closure.json'
    closure_file.write_text(json.dumps(closure, indent=2) + '\n', encoding='utf-8')
    evidence['dispatch_closure'] = sessions.rel(settings, closure_file)
    stdlib = stdlib_prefixes(shell.venv_python)
    deny = stub_model.tool_result(log, opened.call_id(0))
    allow = stub_model.tool_result(log, opened.call_id(1))
    per_call = [{**live_facts(x, closure, shell.root, stdlib), 'command': x.get('command'), 'exit': x.get('exit')}
                for x in lines]
    facts = per_call[0] if per_call else {'translator_file': None, 'map': None, 'loaded_modules': [], 'outside': []}
    wanted = {'translator_file': f'{generate.SHELL}/translate.py', 'map': f'{generate.SHELL}/map.toml'}
    checks = {
        'a trace line per call': len(lines) == len(LIVE_COMMANDS),
        'the translator copy is the shell root\'s': all(c['translator_file'] == wanted['translator_file'] for c in per_call),
        'the map is the shell root\'s': all(c['map'] == wanted['map'] for c in per_call),
        'every loaded module lies in the shell root': bool(per_call) and not any(c['outside'] for c in per_call),
        'the install was denied with the rule\'s reason': bool(deny and adapter.reason in deny[0]),
        'the probe command ran': bool(allow and 'toolframe-probe' in allow[0] and not allow[1]),
    }
    verdict = 'pass' if all(checks.values()) else 'fail'
    data = {
        'harness': harness, 'harness_version': version, 'binary_path': homes.binary_text(harness),
        'probe_id': f'{prefix}-live-call-{harness}', 'rep_id': 1, 'command': LIVE_COMMANDS[0],
        'expected': {**wanted, 'loaded_modules': 'each inside the shell root',
                     'decisions': {LIVE_COMMANDS[0]: 'deny', LIVE_COMMANDS[1]: 'allow'}},
        'observed': {'checks': checks, 'per_call': per_call,
                     'deny_tool_result': deny[0][:2000] if deny else None,
                     'allow_tool_result': allow[0][:2000] if allow else None},
        'verdict': verdict, 'evidence_paths': evidence,
        'permission_setting': record.permission_setting(harness), 'invocation': launch.invocation,
        'resolved_pip_path': record.NA, 'toolframe_sha': sessions.toolframe_sha()[0],
        'craft_collection_sha': sessions.craft_sha(settings), 'stub_version': stub_model.STUB_VERSION,
        'translator_file': facts['translator_file'], 'loaded_modules': facts['loaded_modules'], 'map': facts['map'],
        'shell_root': str(shell.root), 'home_cell': home_cell, 'cell': cell, 'session': opened.session.folder.name,
        'toolframe_dirty': sessions.toolframe_sha()[1], **{k: v for k, v in launch.facts.items() if k != 'path'},
    }
    if verdict == 'fail':
        data['cause'] = (f'checks that did not hold: {[k for k, v in checks.items() if not v]} '
                         f'(stub log {evidence["stub_log"]})')
    rec = record.Record(**{k: data[k] for k in record.FIELDS},
                        extra={k: v for k, v in data.items() if k not in record.FIELDS})
    path = record.write(rec, out)
    problems = record.validate(rec.to_dict(), records_root=settings.records)
    print(f'{path.name}: {verdict} ({"ok" if not problems else "INVALID: " + "; ".join(problems)})')
    return 0 if verdict == 'pass' else 1


def main(argv: list[str] | None = None) -> int:
    from probes import homes

    parser = argparse.ArgumentParser(description="The frame path's live call.")
    parser.add_argument('command', choices=['live-call'])
    parser.add_argument('--harness', choices=['claude', 'opencode'], required=True)
    args = parser.parse_args(argv)
    try:
        return live_call(args.harness)
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
