"""The bridge path's opencode bridge (`bridge/opencode/index.js`), run under Node with a stand-in of the plugin
context opencode hands a plugin: the mappings its documentation states, and the recorded opencode payloads replayed
through it, with engineering-discipline's `uv_enforce.py` unchanged behind it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from probes.paths import bridge_setup

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / 'bridge' / 'opencode' / 'index.js'
DOC = REPO / 'bridge' / 'opencode' / 'README.md'
PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5'
TAG = '[toolframe hook-bridge]'

# Imports the plugin, hands its setup a stand-in context, calls the one hook it registered with the event, and
# prints what happened as one JSON object.
DRIVER = r'''
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [plugin, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const module = await import(pathToFileURL(plugin).href);
const hooks = {};
const ctx = { location: { directory: spec.directory }, options: spec.options,
  tool: { hook: async (name, fn) => { hooks[name] = fn; } } };
await module.default.setup(ctx);
const out = { id: module.default.id, hooks: Object.keys(hooks), thrown: false, message: null };
try {
  await hooks["execute.before"](spec.event);
} catch (error) {
  out.thrown = true;
  out.message = String(error?.message ?? error);
}
console.log(JSON.stringify(out));
'''


def node() -> str:
    found = shutil.which('node')
    if not found:
        pytest.fail('node is not on PATH: the bridge is run under Node to test it outside opencode')
    return found


def run_bridge(tmp_path: Path, event: dict, directory: Path, options: dict, plugin: Path = PLUGIN) -> dict:
    driver = tmp_path / 'driver.mjs'
    driver.write_text(DRIVER, encoding='utf-8')
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps({'event': event, 'directory': str(directory), 'options': options}), encoding='utf-8')
    proc = subprocess.run([node(), str(driver), str(plugin), str(spec)], capture_output=True, text=True, timeout=120,
                          check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def recorded(name: str = 'shell-main-pip-install-requests') -> dict:
    """The `execute.before` event of one of the recorded opencode payloads, as the harness gave it."""
    return json.loads((PAYLOADS / f'{name}.json').read_text(encoding='utf-8'))['payload']


def expected_payload(event: dict, directory: Path) -> dict:
    """The Claude Code-shaped payload the bridge must build from `event` in `directory`: exactly these seven keys."""
    return {
        'hook_event_name': 'PreToolUse',
        'session_id': event['sessionID'],
        'tool_name': 'Bash',
        'tool_input': event['input'],
        'tool_use_id': event['id'],
        'cwd': str(directory),
        'harness': 'opencode',
    }


def plugin_root(tmp_path: Path, entries: list[dict], matcher: str = 'Bash|PowerShell') -> Path:
    """A plugin root whose hooks file holds `entries` in one PreToolUse group."""
    root = tmp_path / 'plugin'
    (root / 'hooks').mkdir(parents=True)
    hooks = {'hooks': {'PreToolUse': [{'matcher': matcher, 'hooks': entries}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    return root


def script_entry(root: Path, name: str, body: str, timeout: int | None = None) -> dict:
    """An exec-form entry running a small Python script by `${CLAUDE_PLUGIN_ROOT}`."""
    (root / 'hooks' / name).write_text(body, encoding='utf-8')
    entry = {'type': 'command', 'command': Path(sys.executable).as_posix(),
             'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/hooks/' + name]}
    if timeout is not None:
        entry['timeout'] = timeout
    return entry


def lines(trace: Path) -> list[dict]:
    return [json.loads(x) for x in trace.read_text(encoding='utf-8').splitlines() if x.strip()]


def run_recorded(tmp_path: Path, root: Path, directory: Path, options: dict | None = None,
                 name: str = 'shell-main-pip-install-requests') -> tuple[dict, list[dict]]:
    """The bridge run on a recorded event with a trace; every entry it ran was given the payload it must build."""
    trace = tmp_path / 'trace.jsonl'
    event = recorded(name)
    out = run_bridge(tmp_path, event, directory, {'root': str(root), **(options or {}), 'trace': str(trace)})
    traced = lines(trace) if trace.exists() else []
    for line in traced:
        assert line['payload'] == expected_payload(event, directory)
    return out, traced


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / 'work'
    folder.mkdir()
    (folder / 'uv.lock').write_bytes(b'')
    # The folder handed to the bridge as `location.directory` is not the test process's own folder.
    assert folder.resolve() != Path.cwd().resolve()
    return folder


# ---- the plugin's form


def test_the_bridge_is_a_promise_form_plugin_that_hooks_execute_before_only(tmp_path, work):
    root = plugin_root(tmp_path, [])
    out = run_bridge(tmp_path, recorded(), work, {'root': str(root)})
    assert out['id'] == 'toolframe-hook-bridge'
    assert out['hooks'] == ['execute.before']
    assert out['thrown'] is False


# ---- the payload it builds


def test_the_payload_is_claude_code_shaped_with_a_harness_marker_and_no_field_opencode_does_not_supply(tmp_path,
                                                                                                        work):
    root = tmp_path / 'plugin'
    (root / 'hooks').mkdir(parents=True)
    sink = tmp_path / 'payload.json'
    body = f'import sys, pathlib\npathlib.Path({str(sink)!r}).write_text(sys.stdin.read())\n'
    entry = script_entry(root, 'echo_payload.py', body)
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]}}), encoding='utf-8')
    # A recorded event, with one more key in its input to show the input is passed as given.
    native = recorded()
    native['input'] = {**native['input'], 'description': 'd'}
    out = run_bridge(tmp_path, native, work, {'root': str(root)})
    assert out['thrown'] is False
    payload = json.loads(sink.read_text(encoding='utf-8'))
    assert payload == {
        'hook_event_name': 'PreToolUse',
        'session_id': '<session-id>',
        'tool_name': 'Bash',
        'tool_input': {'command': 'pip install requests', 'description': 'd'},
        'tool_use_id': 'call_tf_main_0',
        'cwd': str(work),
        'harness': 'opencode',
    }


@pytest.mark.parametrize('tool', ['bash', 'shell'])
def test_opencode_s_shell_tools_are_claude_code_s_bash_for_the_matcher(tmp_path, work, tool):
    root = plugin_root(tmp_path, [], matcher='Bash')
    deny = script_entry(root, 'deny.py', 'import sys\nprint("denied by the entry", file=sys.stderr)\nsys.exit(2)\n')
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [deny]}]}}), encoding='utf-8')
    # Every recorded event names `shell`, the bash cells' too (opencode 2.2.5 runs a `bash` call as `shell`), so
    # `bash` is set on the recorded event.
    event = {**recorded('bash-main-pip-install-requests'), 'tool': tool}
    out = run_bridge(tmp_path, event, work, {'root': str(root)})
    assert (out['thrown'], out['message']) == (True, 'denied by the entry')


def test_a_tool_the_matcher_does_not_name_runs_no_entry(tmp_path, work):
    root = plugin_root(tmp_path, [])
    deny = script_entry(root, 'deny.py', 'import sys\nsys.exit(2)\n')
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [deny]}]}}), encoding='utf-8')
    out = run_bridge(tmp_path, {**recorded(), 'tool': 'edit'}, work, {'root': str(root)})
    assert out['thrown'] is False
    # The matcher is read whole, as a regular expression over the tool name: `Bas` does not match `Bash`.
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bas', 'hooks': [deny]}]}}), encoding='utf-8')
    assert run_bridge(tmp_path, recorded(), work, {'root': str(root)})['thrown'] is False


# ---- the plugin folder variables


def test_the_plugin_root_and_data_are_expanded_and_given_to_the_entry(tmp_path, work):
    root = plugin_root(tmp_path, [])
    data = tmp_path / 'data'
    sink = tmp_path / 'seen.json'
    body = ('import json, os, sys, pathlib\n'
            f'pathlib.Path({str(sink)!r}).write_text(json.dumps({{"argv": sys.argv, "cwd": os.getcwd(), '
            '"root": os.environ.get("CLAUDE_PLUGIN_ROOT"), "data": os.environ.get("CLAUDE_PLUGIN_DATA")}))\n')
    entry = script_entry(root, 'seen.py', body)
    entry['args'].append('${CLAUDE_PLUGIN_DATA}/x')
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]}}), encoding='utf-8')
    run_recorded(tmp_path, root, work, {'data': str(data)})
    seen = json.loads(sink.read_text(encoding='utf-8'))
    assert Path(seen['argv'][0]) == root / 'hooks' / 'seen.py'
    assert Path(seen['argv'][1]) == data / 'x'
    assert (Path(seen['root']), Path(seen['data']), Path(seen['cwd'])) == (root, data, work)
    assert data.is_dir()


def test_without_a_data_option_the_data_folder_is_in_the_plugin_root(tmp_path, work):
    root = plugin_root(tmp_path, [])
    sink = tmp_path / 'seen.txt'
    body = f'import os, pathlib\npathlib.Path({str(sink)!r}).write_text(os.environ["CLAUDE_PLUGIN_DATA"])\n'
    entry = script_entry(root, 'seen.py', body)
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]}}), encoding='utf-8')
    run_recorded(tmp_path, root, work)
    assert Path(sink.read_text(encoding='utf-8')) == root / '.plugin-data'


def test_without_a_root_option_every_call_is_refused(tmp_path, work):
    out = run_bridge(tmp_path, recorded(), work, {})
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the plugin option root is not set')


def test_a_hooks_file_that_cannot_be_read_refuses_every_call(tmp_path, work):
    out = run_bridge(tmp_path, recorded(), work, {'root': str(tmp_path / 'nowhere')})
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the hooks file')


# ---- how an entry's end is read


def entry_root(tmp_path: Path, body: str, timeout: int | None = None) -> Path:
    root = plugin_root(tmp_path, [])
    entry = script_entry(root, 'rule.py', body, timeout)
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]}}), encoding='utf-8')
    return root


def test_exit_0_lets_the_call_through_and_its_output_is_not_read(tmp_path, work):
    root = entry_root(tmp_path, 'print(\'{"hookSpecificOutput": {"permissionDecision": "deny"}}\')\n')
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is False and len(traced) == 1


def test_exit_2_is_a_throw_with_stderr_as_the_reason(tmp_path, work):
    root = entry_root(tmp_path, 'import sys\nprint("  the reason  ", file=sys.stderr)\nsys.exit(2)\n')
    out, traced = run_recorded(tmp_path, root, work, {'throw_on_failure': False})
    assert (out['thrown'], out['message']) == (True, 'the reason')
    assert len(traced) == 1


def test_exit_2_with_no_stderr_is_still_a_throw(tmp_path, work):
    root = entry_root(tmp_path, 'import sys\nsys.exit(2)\n')
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the hook command exited 2 with no reason')
    assert len(traced) == 1


def test_another_exit_code_is_a_failure_thrown_unless_the_throw_is_off(tmp_path, work):
    root = entry_root(tmp_path, 'import sys\nprint("broken", file=sys.stderr)\nsys.exit(1)\n')
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the hook command exited 1, which is not a decision')
    assert 'broken' in out['message']
    out, traced = run_recorded(tmp_path, root, work, {'throw_on_failure': False})
    assert out['thrown'] is False and len(traced) == 2


def test_a_spawn_failure_is_a_failure(tmp_path, work):
    root = plugin_root(tmp_path, [{'type': 'command', 'command': (tmp_path / 'absent' / 'python.exe').as_posix(),
                                   'args': ['-I', 'x.py']}])
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the hook command did not start')
    out, traced = run_recorded(tmp_path, root, work, {'throw_on_failure': False})
    assert out['thrown'] is False and len(traced) == 2


def test_a_run_past_the_entry_s_timeout_is_a_failure(tmp_path, work):
    root = entry_root(tmp_path, 'import time\ntime.sleep(20)\n', timeout=1)
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} the hook command ran past its 1000 ms timeout')
    assert len(traced) == 1 and traced[0]['timed_out'] is True


def test_an_entry_of_another_type_is_a_failure(tmp_path, work):
    root = plugin_root(tmp_path, [{'type': 'http', 'url': 'http://127.0.0.1:9/hook'}])
    out, traced = run_recorded(tmp_path, root, work)
    assert out['thrown'] is True
    assert out['message'].startswith(f'{TAG} a PreToolUse entry of type http cannot run here')
    assert len(traced) == 1


def test_several_entries_run_in_sequence_and_stop_at_the_first_block(tmp_path, work):
    root = plugin_root(tmp_path, [])
    order = tmp_path / 'order.txt'
    mark = 'import pathlib, sys\nwith open({!r}, "a") as f: f.write("{}")\n'
    first = script_entry(root, 'a.py', mark.format(str(order), 'a'))
    second = script_entry(root, 'b.py', mark.format(str(order), 'b') + 'print("b says no", file=sys.stderr)\n'
                                                                       'sys.exit(2)\n')
    third = script_entry(root, 'c.py', mark.format(str(order), 'c'))
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [first, second]},
                                  {'matcher': 'Bash', 'hooks': [third]}]}}), encoding='utf-8')
    out, traced = run_recorded(tmp_path, root, work)
    assert (out['thrown'], out['message']) == (True, 'b says no')
    assert order.read_text(encoding='utf-8') == 'ab'
    assert len(traced) == 2


def test_each_entry_run_is_traced_with_the_payload_it_was_given(tmp_path, work):
    root = entry_root(tmp_path, 'import sys\nsys.exit(1)\n')
    _, traced = run_recorded(tmp_path, root, work)
    (line,) = traced
    assert line['id'] == 'call_tf_main_0' and line['command'] == 'pip install requests'
    assert line['code'] == 1 and line['thrown'] is True and line['failure'].startswith(TAG)
    assert line['payload']['tool_use_id'] == 'call_tf_main_0'


# ---- the recorded payloads, replayed through the bridge and engineering-discipline's script unchanged


def payload_files() -> list[Path]:
    # The user shell's payload is left out: the bridge maps `execute.before` only, and the user shell's hook is
    # `shell.create.before`, a loss the comparison writes down.
    return sorted(p for p in PAYLOADS.glob('*.json') if p.name != 'user-shell.json')


def variable(name: str) -> Path:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f'{name} is unset: the replay builds the overlay from the pinned clone with that interpreter')
    return Path(value)


@pytest.fixture(scope='module')
def overlay(tmp_path_factory) -> bridge_setup.Overlay:
    root = tmp_path_factory.mktemp('bridge') / 'engineering-discipline'
    return bridge_setup.build_overlay(root, craft_collection=variable('TOOLFRAME_CRAFT_COLLECTION'),
                                      python=variable('TOOLFRAME_PYTHON'))


def test_every_recorded_command_payload_is_replayed():
    assert len(payload_files()) == 20


@pytest.mark.parametrize('payload_file', payload_files(), ids=lambda p: p.stem)
def test_an_opencode_payload_replays_through_the_bridge_with_its_expected_decision(tmp_path, work, overlay,
                                                                                  payload_file):
    data = json.loads(payload_file.read_text(encoding='utf-8'))
    trace = tmp_path / 'trace.jsonl'
    out = run_bridge(tmp_path, data['payload'], work,
                     {'root': str(overlay.root), 'data': str(tmp_path / 'data'), 'trace': str(trace)})
    if data['expected_decision'] == 'block':
        assert out['thrown'] is True
        assert 'This is a uv-managed project' in out['message']
        assert out['message'].startswith('Blocked `')
    else:
        assert (out['thrown'], out['message']) == (False, None)
    (line,) = lines(trace)
    assert line['code'] == (2 if data['expected_decision'] == 'block' else 0)
    # The payload the script was given: the recorded event mapped, `cwd` the directory handed to the bridge.
    assert line['payload'] == expected_payload(data['payload'], work)


# ---- the documentation


@pytest.mark.parametrize('mapping', [
    '${CLAUDE_PLUGIN_ROOT}', 'CLAUDE_PLUGIN_DATA', '`cwd`', 'location.directory', '`Bash|PowerShell`',
    'exit 2', 'stderr', 'spawn', 'timeout', 'in sequence', 'harness', 'user shell', 'shell.create.before',
])
def test_the_documentation_states_each_mapping(mapping):
    assert mapping in DOC.read_text(encoding='utf-8')


def mapping_rows() -> list[list[str]]:
    rows = []
    for line in DOC.read_text(encoding='utf-8').split('## The mappings', 1)[1].split('\n## ', 1)[0].splitlines():
        if line.startswith('| ') and not line.startswith('| Claude Code |'):
            rows.append([cell.strip() for cell in line.strip().strip('|').split(' | ')])
    return rows


def test_the_bridge_s_own_timeout_default_is_in_the_opencode_column_and_claude_code_s_is_not_mapped():
    rows = mapping_rows()
    assert rows and all(len(row) == 2 for row in rows)
    assert not any('60' in claude_code for claude_code, _ in rows)
    (bridge_side,) = [opencode for _, opencode in rows if '60 s' in opencode]
    assert "the bridge's own default" in bridge_side
    assert "Claude Code's own default is not mapped" in bridge_side


def test_the_documentation_says_a_root_or_hooks_file_failure_refuses_every_tool_call():
    text = DOC.read_text(encoding='utf-8')
    assert 'every shell call' not in text
    assert text.count('every tool call') >= 2


def test_the_documentation_says_the_tests_run_the_bridge_under_node():
    assert 'run the bridge under Node, which must be on PATH' in DOC.read_text(encoding='utf-8')


def test_the_documentation_names_claude_code_s_parallel_hooks_beside_the_bridge_s_sequence():
    text = DOC.read_text(encoding='utf-8')
    assert 'in parallel' in text and '(read, not measured)' in text
    assert 'stops at the first block' in text
