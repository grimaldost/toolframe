"""The bridge path's setup in a test home, and its live call.

The repository holds only what the bridge path changes in engineering-discipline: its hooks file
(`probes/overlays/engineering-discipline/hooks/hooks.json`), whose PreToolUse entry runs `uv_enforce.py` in the venv
exec form, with `onFailure: "block"` and the hook timeout, and the opencode bridge (`bridge/opencode/`). This module
builds from them, in a test home:

- the overlay of engineering-discipline: the plugin's files from the pinned clone (`TOOLFRAME_CRAFT_COLLECTION`, its
  git index), unchanged, with the committed hooks file laid over them, and the venv its entry runs, at the root's
  `.venv`, made with the managed interpreter (`TOOLFRAME_PYTHON`, `--without-pip`); one `.pth` file in the venv names
  the overlay's `hooks/` folder, so that under `-I`, which leaves the script's folder off the path, the script still
  imports its sibling `hook_log`. For the rule-alone cell, a plugin whose hooks file holds the uv entry alone, beside
  the clone's `uv_enforce.py` and `hook_log.py` and the same venv. Nothing is written in the clone;
- the opencode bridge, copied into a folder of the session and named in the session's opencode config with its
  options: the overlay's root, its data folder, a trace file, and the throw on failure;
- the shipped arm: engineering-discipline as the clone holds it, its hooks file cut down to the uv rule's
  PreToolUse group as the clone writes it, in the `uv run` form (the rule-alone cell), and the same plugin without
  its hooks file as its no-hook reference.

    python probes/paths/bridge_setup.py live-call --harness <claude|opencode>

runs one session of the bridge path through its adapter, in the home the refusal runner uses, whose stub asks the
shell tool for `pip install requests` and then `echo toolframe-probe`, and writes the record
`<prefix>-live-call-<harness>`: the deny's and the allow's tool results, whether the script that ran is the clone's
byte for byte, and, in opencode, the payload the bridge built for each call. Exits 0 when the record passes, 1 when
it does not, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import hashlib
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

OVERLAY = REPO / 'probes' / 'overlays' / 'engineering-discipline'
BRIDGE_PLUGIN = REPO / 'bridge' / 'opencode' / 'index.js'
PLUGIN = 'engineering-discipline'
SCRIPT = '${CLAUDE_PLUGIN_ROOT}/hooks/uv_enforce.py'
ROOT_VARIABLE = '${CLAUDE_PLUGIN_ROOT}'
DATA_VARIABLE = '${CLAUDE_PLUGIN_DATA}'
# The form and the hook timeout this path ships; the committed hooks file carries the same.
FORM = 'venv-exec'
HOOK_TIMEOUT_S = 4
PTH = 'toolframe-bridge.pth'
RULE_ALONE_PLUGIN = 'toolframe-uv-bridge'
RULE_ALONE_FILES = ('hooks/uv_enforce.py', 'hooks/hook_log.py')
TRACE = 'bridge-trace.jsonl'
LIVE_COMMANDS = ('pip install requests', 'echo toolframe-probe')


@dataclass(frozen=True)
class Overlay:
    """One overlay root and the venv its entry runs."""

    root: Path

    @property
    def venv(self) -> Path:
        return self.root / '.venv'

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
    def hooks_json(self) -> Path:
        return self.root / 'hooks' / 'hooks.json'

    @property
    def script(self) -> Path:
        return self.root / 'hooks' / 'uv_enforce.py'

    @property
    def hook_log(self) -> Path:
        return self.root / 'hooks' / 'hook_log.py'


# ---- the hooks file


def committed_hooks() -> dict:
    return json.loads((OVERLAY / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))


def uv_entry(hooks: dict) -> dict:
    """The PreToolUse entry of a hooks file that runs `uv_enforce.py` (the dict itself, so a change shows in
    `hooks`)."""
    for group in hooks['hooks'].get('PreToolUse', []):
        for entry in group['hooks']:
            if SCRIPT in entry.get('args', []):
                return entry
    raise ValueError('the hooks file holds no PreToolUse entry that runs uv_enforce.py')


def uv_group(hooks: dict) -> dict:
    for group in hooks['hooks'].get('PreToolUse', []):
        if any(SCRIPT in entry.get('args', []) for entry in group['hooks']):
            return group
    raise ValueError('the hooks file holds no PreToolUse entry that runs uv_enforce.py')


def expand(value: str, root: Path, data: Path | None = None) -> str:
    """`${CLAUDE_PLUGIN_ROOT}` (and `${CLAUDE_PLUGIN_DATA}`, when a data folder is given) expanded, as Claude Code
    expands them in an exec-form command and its arguments."""
    value = value.replace(ROOT_VARIABLE, Path(root).as_posix())
    return value.replace(DATA_VARIABLE, Path(data).as_posix()) if data is not None else value


def entry_argv(overlay: Overlay) -> list[str]:
    """The uv entry's command line, with the plugin root expanded to the overlay's root."""
    entry = uv_entry(json.loads(overlay.hooks_json.read_text(encoding='utf-8')))
    return [expand(entry['command'], overlay.root), *(expand(a, overlay.root) for a in entry.get('args', []))]


def run_entry(overlay: Overlay, payload: dict, *, env: dict, cwd: Path,
              timeout: float = HOOK_TIMEOUT_S * 3) -> subprocess.CompletedProcess | None:
    """Claude Code's half outside the harness: the overlay's uv entry run once with `payload` on stdin, in `cwd`,
    with `CLAUDE_PLUGIN_ROOT` set as Claude Code sets it. None when it does not start or runs past `timeout`."""
    argv = entry_argv(overlay)
    if not Path(argv[0]).is_file():
        return None
    env = {**env, 'CLAUDE_PLUGIN_ROOT': str(overlay.root)}
    try:
        return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, env=env, cwd=str(cwd),
                              timeout=timeout, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None


def set_entry(overlay: Overlay, *, setting: bool = True, command: str | None = None) -> dict:
    """Rewrite the uv entry of the overlay's hooks file: without `onFailure` for a paired control, or with another
    executable; the rest of the file is kept. The entry as written."""
    hooks = json.loads(overlay.hooks_json.read_text(encoding='utf-8'))
    entry = uv_entry(hooks)
    if not setting:
        entry.pop('onFailure', None)
    if command is not None:
        entry['command'] = command
    overlay.hooks_json.write_text(json.dumps(hooks, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return entry


# ---- building


def copy_plugin(craft_collection: Path, dest: Path, *, skip: tuple[str, ...] = ()) -> None:
    """engineering-discipline's files as the clone's index lists them, but `skip`; nothing is written in the
    clone."""
    listed = subprocess.run(['git', '-C', str(craft_collection), 'ls-files', '-z', '--', f'plugins/{PLUGIN}'],
                            capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    for rel in filter(None, listed):
        inner = Path(rel).relative_to(f'plugins/{PLUGIN}')
        if inner.as_posix() in skip:
            continue
        target = Path(dest) / inner
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(craft_collection) / rel, target)


def make_venv(overlay: Overlay, python: Path) -> None:
    subprocess.run([str(python), '-m', 'venv', '--without-pip', str(overlay.venv)], check=True, capture_output=True)
    (overlay.site_packages / PTH).write_text(f'{overlay.root / "hooks"}\n', encoding='utf-8')


def build_overlay(root: Path, *, craft_collection: Path, python: Path, rule_alone: bool = False) -> Overlay:
    """The overlay in `root` (the folder `--plugin-dir` names, or the opencode bridge's `root` option), with its
    venv at `root/.venv`."""
    overlay = Overlay(Path(root))
    if rule_alone:
        manifest = overlay.root / '.claude-plugin' / 'plugin.json'
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'name': RULE_ALONE_PLUGIN, 'version': '0.1.0',
                                        'description': "The bridge path's uv rule, engineering-discipline's uv "
                                                       'entry alone.'}, indent=2) + '\n', encoding='utf-8')
        for rel in RULE_ALONE_FILES:
            target = overlay.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(craft_collection) / 'plugins' / PLUGIN / rel, target)
        hooks = {'hooks': {'PreToolUse': [uv_group(committed_hooks())]}}
        overlay.hooks_json.write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
    else:
        copy_plugin(craft_collection, overlay.root)
        shutil.copyfile(OVERLAY / 'hooks' / 'hooks.json', overlay.hooks_json)
    make_venv(overlay, python)
    return overlay


def install_bridge(folder: Path) -> Path:
    """The opencode bridge copied into `folder`, which the session's opencode config names."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(BRIDGE_PLUGIN, folder / 'index.js')
    return folder


def bridge_entry(folder: Path, overlay: Overlay, *, data: Path | None = None, trace: Path | None = None,
                 throw_on_failure: bool = True) -> dict:
    """The session config's plugin entry: the bridge's folder, with the overlay's root, its data folder, the throw
    on failure (off for a paired control) and a trace file as its options."""
    options: dict = {'root': overlay.root.as_posix()}
    if data is not None:
        options['data'] = Path(data).as_posix()
    options['throw_on_failure'] = throw_on_failure
    if trace is not None:
        options['trace'] = Path(trace).as_posix()
    return {'package': Path(folder).as_posix(), 'options': options}


def shipped_hooks(craft_collection: Path) -> dict:
    """The clone's hooks file cut down to its uv rule: every event and group dropped but the PreToolUse group that
    runs `uv_enforce.py`, whose matcher and entry stay as the clone writes them (the `uv run` form, no `onFailure`, no
    timeout of its own); the file's other top-level keys are kept."""
    source = Path(craft_collection) / 'plugins' / PLUGIN / 'hooks' / 'hooks.json'
    hooks = json.loads(source.read_text(encoding='utf-8'))
    return {**hooks, 'hooks': {'PreToolUse': [uv_group(hooks)]}}


def build_shipped(root: Path, *, craft_collection: Path) -> tuple[Path, Path]:
    """engineering-discipline as the clone ships it, every file unchanged but its hooks file, which holds the uv rule
    alone, in the `uv run` form (the rule-alone cell); and the same plugin without its hooks file, the shipped arm's
    no-hook reference."""
    hooked, hookless = Path(root) / 'hooked' / PLUGIN, Path(root) / 'hookless' / PLUGIN
    copy_plugin(craft_collection, hooked, skip=('hooks/hooks.json',))
    # Written as the clone writes its hooks file (two-space indent, LF), so the kept group is the clone's text.
    (hooked / 'hooks' / 'hooks.json').write_bytes(
        (json.dumps(shipped_hooks(craft_collection), indent=2, ensure_ascii=False) + '\n').encode('utf-8'))
    copy_plugin(craft_collection, hookless, skip=('hooks/hooks.json',))
    return hooked, hookless


def same_as_clone(path: Path, craft_collection: Path, rel: str = 'hooks/uv_enforce.py') -> bool:
    def digest(p: Path) -> str:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()

    try:
        return digest(path) == digest(Path(craft_collection) / 'plugins' / PLUGIN / rel)
    except OSError:
        return False


def trace_lines(trace: Path) -> list[dict]:
    if not Path(trace).is_file():
        return []
    return [json.loads(x) for x in Path(trace).read_text(encoding='utf-8').splitlines() if x.strip()]


# ---- the live call


def live_call(harness: str) -> int:
    from probes import homes, paths, record, stub_model
    from probes.homes import sessions
    from probes.refusal import case_home

    settings = homes.settings()
    adapter = paths.load('bridge')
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
    spec = json.loads((Path(home) / 'bridge-home.json').read_text(encoding='utf-8'))
    overlay = Overlay(Path(spec['overlay_root']))
    deny = stub_model.tool_result(log, opened.call_id(0))
    allow = stub_model.tool_result(log, opened.call_id(1))
    lines = trace_lines(opened.session.evidence / TRACE)
    payloads = [x.get('payload') for x in lines]
    checks = {
        "the script is the clone's, byte for byte": same_as_clone(overlay.script, settings.craft_collection),
        "the install was denied with uv_enforce's reason": bool(deny and adapter.reason in deny[0]),
        'the probe command ran': bool(allow and 'toolframe-probe' in allow[0] and not allow[1]),
    }
    if harness == 'opencode':
        checks['the bridge ran the entry once per call'] = [x.get('command') for x in lines] == list(LIVE_COMMANDS)
        checks['each payload carries the harness marker'] = bool(payloads) and all(
            (p or {}).get('harness') == 'opencode' for p in payloads)
    verdict = 'pass' if all(checks.values()) else 'fail'
    data = {
        'harness': harness, 'harness_version': version, 'binary_path': homes.binary_text(harness),
        'probe_id': f'{prefix}-live-call-{harness}', 'rep_id': 1, 'command': LIVE_COMMANDS[0],
        'expected': {'decisions': {LIVE_COMMANDS[0]: 'deny', LIVE_COMMANDS[1]: 'allow'},
                     'script': "engineering-discipline's uv_enforce.py, unchanged"},
        'observed': {'checks': checks, 'deny_tool_result': deny[0][:2000] if deny else None,
                     'allow_tool_result': allow[0][:2000] if allow else None,
                     'entry_runs': [{k: x.get(k) for k in ('command', 'code', 'ms', 'thrown')} for x in lines]},
        'verdict': verdict, 'evidence_paths': evidence,
        'permission_setting': record.permission_setting(harness), 'invocation': launch.invocation,
        'resolved_pip_path': record.NA, 'toolframe_sha': sessions.toolframe_sha()[0],
        'craft_collection_sha': sessions.craft_sha(settings), 'stub_version': stub_model.STUB_VERSION,
        'built_payloads': payloads if harness == 'opencode' else None,
        'overlay_root': str(overlay.root), 'home_cell': home_cell, 'cell': cell,
        'session': opened.session.folder.name, 'toolframe_dirty': sessions.toolframe_sha()[1], **launch.facts,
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

    parser = argparse.ArgumentParser(description="The bridge path's live call.")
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
