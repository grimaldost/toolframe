"""Controls of the comparison itself: a copy of the committed adapter with one real difference planted where the replay
was changed to read it, run with the published scripts. The untouched copy passes; each planted one must fail."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import guard_cells
from tests.parity.test_parity_classes import explain, run_parity
from tests.parity.test_parity_delivery import BRIDGE, CRAFT, both, both_ways  # noqa: F401
from toolframe.bridge.parity import classes, drivers, engine, judging

START, PROMPT = 'session-workflow/governance_notice-session-start', 'session-workflow/governance_notice-prompt'
SIZE = 'session-workflow/anchor_inject-post'

# file of the adapter, and the code added at its end
ENDING = ('entries.py', '''
_real_ending = read_ending
def read_ending(*args, **kwargs):
    import datetime, re
    ending = _real_ending(*args, **kwargs)
    text = ending.get('context')
    {plant}
    return ending
''')
PAYLOAD = ('payload.py', '''
_real_{name} = {name}
def {name}(*args, **kwargs):
    body = _real_{name}(*args, **kwargs)
    {plant}
    return body
''')
LOG = ('datafolder.py', '''
_real_append = append_log
def append_log(data, line):
    if line.get('command') != {command!r}: _real_append(data, line)
''')


def ending(plant: str) -> tuple[str, str]:
    return ENDING[0], ENDING[1].format(plant=plant)


def body(name: str, plant: str) -> tuple[str, str]:
    return PAYLOAD[0], PAYLOAD[1].format(name=name, plant=plant)


def unlogged(command: str) -> tuple[str, str]:
    return LOG[0], LOG[1].format(command=command)


def shifted(seconds: int) -> tuple[str, str]:
    """Every time in the text the adapter hands on, moved by `seconds` and written in the same form."""
    return ending("""ending['context'] = text and re.sub(r'\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d[+-]\\d\\d:\\d\\d', lambda m: (
        datetime.datetime.fromisoformat(m.group()) + datetime.timedelta(seconds=%d)).isoformat(), text)""" % seconds)


TEXT = ending("ending['context'] = text and text + '.'")
CUT = ending("ending['context'] = text and text[:-1]")
LOST = ending("ending['context'] = None")
EXIT = ending("ending['exit_code'] = 1")

# what is planted, by the call it is planted in
PLANTS = {
    'start': {'text': TEXT, 'cut': CUT, 'lost': LOST, 'exit': EXIT, 'record': unlogged('session-start'),
              'folder': body('session_start', "body['cwd'] = str(Path(body['cwd']).parent)")},
    # the script tells a startup, which leaves an old anchor's body out, by the source, and the first folder of a session
    # that moved by the adapter's own field
    'old': {'source': body('session_start', "body.pop('source')")},
    'moved': {'folder': body('session_start', "body['toolframe'].pop('start_folder')")},
    'size': {'text': TEXT, 'lost': LOST, 'exit': EXIT, 'record': unlogged('post')},
    'governed': {'text': TEXT, 'lost': LOST, 'exit': EXIT, 'record': unlogged('prompt'),
                 'session': body('user_prompt_submit', "import time; body['session_id'] = str(time.time_ns())"),
                 'early': shifted(-120), 'late': shifted(120)},
    'stop': {'text': TEXT, 'lost': LOST, 'exit': EXIT, 'record': unlogged('stop'),
             'message': body('stop', "body.pop('last_assistant_message')")},
    'dispatch': {'text': TEXT, 'lost': LOST, 'exit': EXIT, 'record': unlogged('prompt'),
                 'prompt': body('user_prompt_submit', "body.pop('prompt')")},
    'batch': {'exit': EXIT, 'record': unlogged('batch'), 'reason': ending("ending['reason'] = 'said something'")},
}


def scene(name: str, tmp: Path) -> tuple[list[str], list, dict, list[str]]:
    """The entries a call sequence replays, its payloads and environment, and the entries judged by it."""
    project = tmp / 'project'
    if name in ('start', 'old', 'moved'):
        folder = tmp / 'started' if name == 'moved' else project
        folder.mkdir(exist_ok=True)
        anchor = guard_cells.write_anchor(folder, 'MARK')
        start = {'hook_event_name': 'SessionStart', 'source': 'resume'}
        if name == 'old':
            os.utime(anchor, (time.time() - 10 * 3600,) * 2)
            return ([guard_cells.ANCHOR_ENTRY], [start, {**start, 'source': 'startup'}], {},
                    [guard_cells.ANCHOR_ENTRY])
        if name == 'moved':
            log = tmp / 'session.jsonl'
            log.write_text('{"cwd": "%s"}\n' % folder.as_posix(), encoding='utf-8')
            start['transcript_path'] = str(log)
        return [guard_cells.ANCHOR_ENTRY], [start], {}, [guard_cells.ANCHOR_ENTRY]
    if name == 'size':
        from probes import e2e_session
        anchor = guard_cells.write_anchor(project, 'MARK')
        anchor.write_text(e2e_session.large_anchor(), encoding='utf-8', newline='\n')
        write = {'hook_event_name': 'PostToolUse', 'tool_name': 'Write', 'tool_response': {'type': 'update'},
                 'tool_input': {'file_path': str(anchor), 'content': 'x'}}
        return [SIZE], [write], {}, [SIZE]
    if name == 'governed':
        governed = tmp / 'governed' / 'CLAUDE.md'
        governed.parent.mkdir()
        governed.write_text('alpha\n', encoding='utf-8')
        prompt = {'hook_event_name': 'UserPromptSubmit', 'prompt': 'go on'}

        def gone() -> dict:
            governed.unlink()
            return prompt
        return ([START, PROMPT], [{'hook_event_name': 'SessionStart', 'source': 'startup'}, gone],
                {'SESSION_WORKFLOW_GOVERNED_HOME': str(governed.parent)}, [PROMPT])
    if name == 'stop':
        stops = [{'hook_event_name': 'Stop', 'last_assistant_message': text, 'background_tasks': []}
                 for text in (guard_cells.ASK, guard_cells.REPORT)]
        return ([guard_cells.STOP_ENTRY], stops, {guard_cells.FINAL_BLOCK_SWITCH: 'on'}, [guard_cells.STOP_ENTRY])
    if name == 'dispatch':
        prompt = {'hook_event_name': 'UserPromptSubmit', 'prompt': guard_cells.DISPATCH_PROMPT}
        return [guard_cells.DISPATCH_ENTRY], [prompt], {}, [guard_cells.DISPATCH_ENTRY]
    path = project / 'a.py'
    path.write_text('x = 1\n', encoding='utf-8')
    batch = {'hook_event_name': 'PostToolBatch', 'tool_calls': [
        {'tool_name': 'Write', 'tool_input': {'file_path': str(path), 'content': 'x = 1\n'}, 'tool_response': 'ok'}]}
    return [guard_cells.RUFF_ENTRY], [batch], {}, [guard_cells.RUFF_ENTRY]


def planted(tmp: Path, plant: tuple[str, str] | None) -> Path:
    copy = tmp / 'adapter' / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    if plant is not None:
        name, code = plant
        path = copy / name
        path.write_text(path.read_text(encoding='utf-8') + '\nfrom pathlib import Path\n' + code, encoding='utf-8',
                        newline='\n')
    return copy


def verdicts(both, tmp: Path, name: str, plant: tuple[str, str] | None) -> dict[str, dict]:  # noqa: F811
    selected, payloads, env, judged = scene(name, tmp)
    calls = both(selected, payloads, env, adapter=planted(tmp, plant))
    return {entry: judging.judge(entry, calls[entry], {}, listed_rows=[], pinned=None, pre_passed=None,
                                 classes=classes.ENTRIES[entry].classes, acceptance=('x', 'x.json'))
            for entry in judged}


@both_ways
@pytest.mark.parametrize('name', list(PLANTS))
def test_the_copy_with_nothing_planted_passes(both, tmp_path, name):  # noqa: F811
    for entry, result in verdicts(both, tmp_path, name, None).items():
        assert result['verdict'] == 'pass', (entry, result['problems'])


@both_ways
@pytest.mark.parametrize(('name', 'plant'), [(name, plant) for name, plants in PLANTS.items() for plant in plants])
def test_a_real_difference_planted_in_the_adapter_fails(both, tmp_path, name, plant):  # noqa: F811
    for entry, result in verdicts(both, tmp_path, name, PLANTS[name][plant]).items():
        assert result['verdict'] == 'fail', (entry, plant, result)


# Each way the replay runs the published tests: a test's call of `main`, of a method, and of a helper.
DRIVEN = {'main': (guard_cells.DISPATCH_ENTRY, TEXT), 'method': (PROMPT, shifted(120)),
          'helper': (guard_cells.STOP_ENTRY, LOST)}


# What the anchor script writes in the project's folder, which its published tests' `Write` calls make it do.
WRITES = 'session-workflow/anchor_inject-post'
LEFT = {'the owner': body('post_tool_use', "body['session_id'] = 'another-session'"),
        'no owner': body('post_tool_use', "body.pop('session_id', None)")}


@both_ways
@pytest.mark.parametrize('plant', [None, *LEFT])
def test_what_the_adapter_side_writes_beside_an_anchor_is_compared(tmp_path, monkeypatch, plant):
    # one of the published tests is enough, the one whose call makes the script write an owner
    one, every = 'test_post_write_records_the_last_writer_of_an_open_anchor', drivers.run_tests
    monkeypatch.setattr(drivers, 'run_tests', lambda module: every(SimpleNamespace(**{one: vars(module)[one]})))
    only = [next(c for c in drivers.CORPORA if c.name == 'anchor-ownership')]
    (tmp_path / 'work').mkdir()
    run = engine.Run(Path(CRAFT), planted(tmp_path, LEFT.get(plant)), tmp_path / 'work', [WRITES],
                     targets=classes.ENTRIES, corpora=only,
                     roots=[Path(CRAFT) / 'plugins' / name for name in engine.PLUGIN_FOLDERS], run_id='r')
    try:
        run.replay_module(only[0])
    finally:
        run.close()
    unlike = [call['opencode'] for call in run.calls[WRITES] if 'unlike the direct side' in call['opencode']]
    assert run.calls[WRITES]
    assert bool(unlike) == (plant is not None), unlike[:3]
    assert all('.owners.json' in each for each in unlike)


@both_ways
@pytest.mark.parametrize('way', list(DRIVEN))
def test_a_planted_difference_fails_the_replay_of_the_published_tests(tmp_path, way):
    entry, plant = DRIVEN[way]
    corpus = next(c for c in drivers.CORPORA if entry in c.entries)
    assert corpus.kind == way
    result = run_parity(Path(CRAFT), planted(tmp_path, plant), tmp_path / 'out', tmp_path / 'records', '--entry', entry,
                        '--no-cache')
    assert result['code'] == 1, explain(result)
    [record] = [r for name, r in result['records'].items() if name.startswith(entry.replace('/', '--'))]
    assert record['verdict'] == 'fail' and any('must be the same text' in p for p in record['problems']), explain(result)
