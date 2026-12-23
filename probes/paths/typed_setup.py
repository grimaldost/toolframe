"""The typed bridge path's setup in a test home: the session copies of the plugins, the adapter's options, and what
the live cells add around a session.

- The plugin copies: each session gets full copies of the four plugins (engineering-discipline, experiment-discipline,
  humblepowers and session-workflow), the files the craft-collection tree under test (`TOOLFRAME_CRAFT_COLLECTION`)
  tracks, under one parent folder, so a breakage edits that session's copy and never the tree. `unlisted` says why a
  copy has no row on the list (its version, or its hooks digest), or None when it has one.
- The launcher's policy: a `test` profile policy file (`test_policy`) whose test root is the session's working
  folder, whose plugin roots are the copies, whose relay goes nowhere (`upstream = "none"`, the endpoint the session's
  stub), recorded with its SHA-256 beside it, and the folder the launcher renders the home into, outside the test
  root. The launcher writes the adapter's options; a cell's changes to them (the test-only options of a paired control
  or a breakage, another interpreter, another plugin package) are applied to the rendered configuration after the
  launcher's plan. A session copy of the adapter folder serves the cell whose type table has no row for the running
  version, the committed table unchanged.
- Around a session: the stand-in `gh` and `claude` (sh scripts and `.cmd` files that write each call to a calls file
  and do nothing else), the fixture
  repository whose origin is never fetched, a test plugin with an entry that would deny if it ran, and an opencode
  test plugin that registers a tool of its own.
- The runner's log: its lines, and the exit of one entry on one call.

Nothing here starts a harness; `probes/paths/typed.py` (through the launcher) and `probes/guard_cells.py` do.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from probes import stub_model

REPO = Path(__file__).resolve().parents[2]
BRIDGE = REPO / 'toolframe' / 'bridge'
PACKAGE = BRIDGE / 'opencode'
LIST = BRIDGE / 'allowed' / 'opencode.toml'
PLUGINS = ('engineering-discipline', 'experiment-discipline', 'humblepowers', 'session-workflow')
RULE_ALONE = ('engineering-discipline',)
UNLISTED_VERSION = '99.0.0'
UNLISTED_PLUGIN = 'toolframe-unlisted-probe'
ORIGIN = 'https://github.com/example/fixture.git'
PULL_URL = 'https://github.com/example/fixture/pull/1'
PROBE_TOOL = 'toolframe_probe_tool'
PROBE_TOOL_ANSWER = 'toolframe-probe-tool answered'
LOG = 'bridge-log.jsonl'
OPTIONS_FILE = 'bridge-options.json'


def _entries():
    from toolframe.bridge import entries

    return entries


# ---- the plugin copies


def copy_plugin(craft_collection: Path, name: str, dest: Path) -> Path:
    """The plugin `name` of the clone copied into `dest`: every file the clone's index lists under it, nothing else
    (no bytecode, no file the clone ignores). Nothing is written in the clone."""
    listed = subprocess.run(['git', '-C', str(craft_collection), 'ls-files', '-z', '--', f'plugins/{name}'],
                            capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    dest = Path(dest)
    for rel in filter(None, listed):
        target = dest / Path(rel).relative_to(f'plugins/{name}')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(craft_collection) / rel, target)
    return dest


def unlisted(root: Path, listing: Path = LIST) -> str | None:
    """Why the plugin at `root` has no row on the list `listing` that admits it as it is, or None when one does."""
    entries = _entries()
    plugin = entries.read_plugin(Path(root))
    rows = [row for row in entries.read_list(Path(listing)) if row['plugin'] == plugin.name]
    if not rows:
        return 'the plugin has no row on the list'
    listed = [row for row in rows if row['plugin_version'] == plugin.version]
    if not listed:
        return f'version {plugin.version} has no row on the list'
    if any(row['hooks_digest'] != plugin.digest for row in listed):
        return f'its hooks digest {plugin.digest} is not the listed one'
    return None


def home_refusal(root: Path, listing: Path = LIST) -> str | None:
    """Why the plugin at `root` may not be a member of a session home, or None. A plugin the list has no row for
    belongs (its skills load, its entries are unlisted and do not run); one whose rows admit neither its version nor
    its hooks digest does not, since a home of the candidate set must match the list."""
    why = unlisted(root, listing)
    return None if why == 'the plugin has no row on the list' else why


def edit_hooks_file(root: Path) -> Path:
    """Append one comment line to the copy's `hooks/hook_log.py`, which changes its hooks digest and nothing it
    does; the file edited."""
    path = Path(root) / 'hooks' / 'hook_log.py'
    with open(path, 'a', encoding='utf-8', newline='\n') as handle:
        handle.write('# edited in a test home of the typed bridge\n')
    return path


def set_version(root: Path, version: str) -> Path:
    """Write `version` into the copy's `.claude-plugin/plugin.json`; the file written."""
    path = Path(root) / '.claude-plugin' / 'plugin.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['version'] = version
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8', newline='\n')
    return path


# ---- the launcher's policy


def _toml_string(value: object) -> str:
    return json.dumps(str(value))


def test_policy(path: Path, *, test_roots: list[Path], plugin_roots: list[Path], endpoint: str, python: Path,
                opencode_bin: Path, listing: Path = LIST, model: str = 'stub-model') -> Path:
    """Write a `test` profile policy at `path` and record its SHA-256 beside it; the policy file. `model` is the
    model id the rendered configuration names (opencode offers `patch` in place of `write` and `edit` under a `gpt-5`
    id)."""
    from toolframe.launcher import policy as launcher_policy

    lines = [
        'profile = "test"',
        f'test_roots = [{", ".join(_toml_string(Path(r).as_posix()) for r in test_roots)}]',
        f'plugin_roots = [{", ".join(_toml_string(Path(r).as_posix()) for r in plugin_roots)}]',
        f'allowed_list = {_toml_string(Path(listing).as_posix())}',
        f'python = {_toml_string(Path(python).as_posix())}',
        f'opencode_bin = {_toml_string(Path(opencode_bin).as_posix())}',
        f'state_dir = {_toml_string((Path(path).parent / "relay-state").as_posix())}',
        '',
        '[relay]',
        'upstream = "none"',
        f'endpoint = {_toml_string(endpoint)}',
        'run_usd = 1',
        'day_usd = 1',
        'month_usd = 1',
        f'model = {_toml_string(model)}',
        '',
    ]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines), encoding='utf-8', newline='\n')
    launcher_policy.record(path)
    return path


def list_sha256(listing: Path | str) -> str:
    """The SHA-256 of the list file `listing`, lowercase hex."""
    import hashlib

    return hashlib.sha256(Path(listing).read_bytes()).hexdigest()


def launcher_invocation(python: Path | str, policy: Path, home: Path, tail: list[str]) -> list[str]:
    """The launcher's command line for a start with `policy` into `home`, opencode's arguments `tail`."""
    return [str(python), '-m', 'toolframe.launcher', 'run', '--policy', Path(policy).as_posix(), '--home',
            Path(home).as_posix(), '--', *tail]


# ---- the adapter's options in an opencode config


def options(roots: list[Path], data: Path, python: Path, listing: Path = LIST) -> dict:
    return {'plugin_roots': [Path(r).as_posix() for r in roots], 'data_folder': Path(data).as_posix(),
            'python': Path(python).as_posix(), 'allowed_list': Path(listing).as_posix()}


def plugin_entry(package: Path, values: dict) -> dict:
    return {'package': Path(package).as_posix(), 'options': dict(values)}


def _bridge_entry(data: dict, package: Path) -> dict:
    for entry in data.get('plugins', []):
        if isinstance(entry, dict) and entry.get('package') == Path(package).as_posix():
            return entry
    raise ValueError(f'the config names no plugin {Path(package).as_posix()}')


def read_options(config: Path, package: Path) -> dict:
    return dict(_bridge_entry(json.loads(Path(config).read_text(encoding='utf-8')), package)['options'])


def update_options(config: Path, package: Path, **changes) -> dict:
    """Set `changes` in the options of the plugin entry `package` of the opencode config `config`; the options."""
    data = json.loads(Path(config).read_text(encoding='utf-8'))
    entry = _bridge_entry(data, package)
    entry['options'].update(changes)
    Path(config).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    return dict(entry['options'])


# ---- a session copy of the adapter


def copy_bridge(dest: Path) -> Path:
    """The adapter folder copied into `dest`, without bytecode."""
    shutil.copytree(BRIDGE, dest, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    return Path(dest)


def drop_version_row(bridge: Path, version: str) -> Path:
    """Rename the copy's type-table row for opencode `version`, so the copy's table holds no row for it; the table."""
    path = Path(bridge) / 'tables' / 'opencode.toml'
    text = path.read_text(encoding='utf-8')
    line = f'opencode = "{version}"'
    if line not in text:
        raise ValueError(f'the type table holds no row for opencode {version}')
    path.write_text(text.replace(line, 'opencode = "0.0.0-no-row"'), encoding='utf-8', newline='\n')
    return path


# ---- around a session


_GH_SH = f"""if [ "$1" = "pr" ] && [ "$2" = "create" ]; then
  echo {PULL_URL}
fi
"""
_GH_CMD = f'if "%~1"=="pr" if "%~2"=="create" echo {PULL_URL}\r\n'


def _stand_in_sh(name: str, calls: Path, then: str) -> str:
    return f'#!/bin/sh\nprintf \'%s\\n\' "{name} $*" >> \'{Path(calls).as_posix()}\'\n{then}exit 0\n'


def _stand_in_cmd(name: str, calls: Path, then: str) -> str:
    return f'@echo off\r\n>>"{Path(calls)}" echo {name} %*\r\n{then}exit /b 0\r\n'


def write_stand_ins(folder: Path, calls: Path) -> Path:
    """The stand-in `gh` (prints the fixture's pull request URL on `pr create`, nothing else) and `claude` (does
    nothing), each as a sh script and a `.cmd` file, in `folder`, which a session puts on its PATH. Each appends one
    line, its name and its arguments, to the file `calls`, so a cell can show which calls ran."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    Path(calls).parent.mkdir(parents=True, exist_ok=True)
    for name, text in (('gh', _stand_in_sh('gh', calls, _GH_SH)), ('gh.cmd', _stand_in_cmd('gh', calls, _GH_CMD)),
                       ('claude', _stand_in_sh('claude', calls, '')),
                       ('claude.cmd', _stand_in_cmd('claude', calls, ''))):
        (folder / name).write_bytes(text.encode('ascii'))
    return folder


def fixture_repository(work: Path, env: dict) -> None:
    """Make `work` a git repository whose origin is the example fixture's URL, with no push URL (the launcher's test
    profile refuses a start whose repository can push); nothing is fetched."""
    for args in (['init', '-q'], ['remote', 'add', 'origin', ORIGIN],
                 ['remote', 'set-url', '--push', 'origin', 'no_push']):
        subprocess.run(['git', '-C', str(work), *args], env=env, capture_output=True, check=True)


_DENY_SCRIPT = """import sys
sys.stdin.read()
print('the unlisted test entry ran', file=sys.stderr)
sys.exit(2)
"""


def unlisted_plugin(root: Path, python: Path) -> Path:
    """A plugin with no row on the list, whose one PreToolUse entry denies every call if it runs."""
    root = Path(root)
    (root / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    (root / 'hooks').mkdir(parents=True, exist_ok=True)
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps(
        {'name': UNLISTED_PLUGIN, 'version': '0.1.0', 'description': 'A test plugin with no row on the list.'},
        indent=2) + '\n', encoding='utf-8')
    hooks = {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [
        {'type': 'command', 'command': Path(python).as_posix(), 'args': ['${CLAUDE_PLUGIN_ROOT}/hooks/deny.py']}]}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
    (root / 'hooks' / 'deny.py').write_text(_DENY_SCRIPT, encoding='utf-8')
    return root


_TOOL_PLUGIN = """// A test plugin of the typed bridge's live cells: it registers one tool of its own, which the bridge's type
// table does not know, and answers every call of it with a fixed text.
export default {
  id: "toolframe-probe-tool",
  async setup(ctx) {
    await ctx.tool.transform((tools) => {
      tools.add({
        name: "%(tool)s",
        options: { codemode: false },
        description: "Answers with a fixed text. Takes one string, text.",
        input: { type: "object", properties: { text: { type: "string" } }, required: ["text"] },
        execute: async (input) => ({ content: "%(answer)s " + String((input && input.text) || "") }),
      });
    });
  },
};
"""


def tool_plugin(folder: Path) -> Path:
    """The opencode test plugin that registers `PROBE_TOOL`, in `folder` (its `index.js`)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'index.js').write_text(_TOOL_PLUGIN % {'tool': PROBE_TOOL, 'answer': PROBE_TOOL_ANSWER},
                                     encoding='utf-8')
    return folder


# ---- the runner's log, and the stub script


def log_lines(path: Path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding='utf-8')
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def entry_exit(lines: list[dict], call_id: str, entry: str) -> int | None:
    """The exit code of `entry` on the `pre` of call `call_id`, as the runner logged it; None when not logged."""
    for line in lines:
        if line.get('command') != 'pre' or line.get('call_id') != call_id:
            continue
        for ending in line.get('entries') or []:
            if isinstance(ending, dict) and ending.get('entry') == entry:
                return ending.get('exit_code')
    return None


def call_of(script: dict, command: str, wire: str = 'chat') -> str | None:
    """The stub's call id of the first step of `script` that asks a shell tool for `command`."""
    for conversation, steps in script.items():
        for index, step in enumerate(steps):
            if (step.get('args') or {}).get('command') == command:
                return stub_model.call_id(wire, conversation, index)
    return None
