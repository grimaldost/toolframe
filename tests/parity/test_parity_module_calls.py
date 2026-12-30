"""How the replay takes a call from a plugin's own test module: what it completes, that each side starts from the same
folder, that a script a test calls in its own process is run as Claude Code runs it, and which stamps may differ."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from toolframe.bridge.parity import convert, drivers, reading


def raw(payload: object) -> bytes:
    return json.dumps(payload).encode('utf-8')


def corpus(name: str) -> drivers.Corpus:
    return next(c for c in drivers.CORPORA if c.name == name)


# ---- what a unit test leaves out and Claude Code always sends


def test_a_formatter_call_gets_the_event_and_the_session_claude_code_sends():
    given = drivers.complete(corpus('ruff'), raw({'tool_calls': [{}]}))
    assert json.loads(given) == {'tool_calls': [{}], 'hook_event_name': 'PostToolBatch', 'session_id': 'parity-session'}
    assert convert.classify(given) == 'replay'


def test_a_governance_start_with_no_source_is_a_startup_and_a_prompt_gets_none():
    start = {'session_id': 's', 'hook_event_name': 'SessionStart'}
    assert json.loads(drivers.complete(corpus('governance'), raw(start))) == {**start, 'source': 'startup'}
    prompt = {'session_id': 's', 'hook_event_name': 'UserPromptSubmit', 'prompt': 'x'}
    assert json.loads(drivers.complete(corpus('governance'), raw(prompt))) == prompt


@pytest.mark.parametrize('data', [b'', b'not json', b'[1]', raw({'session_id': 7, 'tool_calls': 'x',
                                                                'hook_event_name': 'PostToolBatch'})])
def test_what_a_call_gives_is_never_changed(data):
    assert drivers.complete(corpus('ruff'), data) == data


def test_another_corpus_completes_nothing():
    data = raw({'hook_event_name': 'SessionStart'})
    assert drivers.complete(corpus('anchor'), data) == data


@pytest.mark.parametrize('session', ['', '.', '..'])
def test_a_session_start_whose_id_names_no_session_is_skipped(session):
    # opencode never makes such an id; its prompt hook, which carries the start, refuses one
    start = {'session_id': session, 'hook_event_name': 'SessionStart', 'source': 'startup'}
    assert convert.classify(raw(start)) == 'skip_no_session'
    assert convert.classify(raw({**start, 'session_id': 's.'})) == 'replay'


@pytest.mark.parametrize('calls', [[], None, 'x'])
def test_a_batch_of_no_call_is_skipped(calls):
    batch = {'session_id': 's', 'hook_event_name': 'PostToolBatch', 'tool_calls': calls}
    assert convert.classify(raw(batch)) == 'skip_foreign_tool'


# ---- each side starts from the same folder


def test_a_folder_is_put_back_as_it_was(tmp_path):
    anchors = tmp_path / '.claude' / 'anchors'
    anchors.mkdir(parents=True)
    kept, gone = anchors / 'run.md', anchors / 'gone.md'
    kept.write_bytes(b'one')
    gone.write_bytes(b'two')
    os.utime(kept, ns=(10**18, 10**18))
    call = raw({'cwd': str(tmp_path), 'hook_event_name': 'SessionStart'})
    before = drivers.folder_state(call)
    kept.write_bytes(b'changed')
    gone.unlink()
    (anchors / 'new').mkdir()
    (anchors / 'new' / 'log.ndjson').write_bytes(b'line')
    after = drivers.folder_state(call)
    before.restore()
    assert (kept.read_bytes(), kept.stat().st_mtime_ns, gone.read_bytes()) == (b'one', 10**18, b'two')
    assert not (anchors / 'new').exists()
    after.restore()
    assert kept.read_bytes() == b'changed' and not gone.exists()
    assert (anchors / 'new' / 'log.ndjson').read_bytes() == b'line'


class Recorder:
    """The part of a run a driver uses; `on_call` stands for the opencode side."""

    def __init__(self, work: Path, on_call=lambda: None) -> None:
        self.python, self.work, self.calls, self.on_call = sys.executable, work, [], on_call

    def starting(self, env: dict) -> None:
        pass

    def twins_for(self, env: dict, side: str = 'opencode') -> dict:
        return dict(env)

    def replay_call(self, corpus, key, data, env, code, stdout, stderr, *, cwd=None, left=None) -> None:
        self.on_call()
        self.calls.append((data, code, stdout))


SCRIPT = """import json, sys
from pathlib import Path
def answer(): return 'the real text'
def main(argv=None):
    payload = json.loads(sys.stdin.read())
    log = Path(payload['cwd']) / '.claude' / 'anchors' / 'log.ndjson'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('a') as out: out.write('line\\n')
    print(answer()); print('second')
    return 0
if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
"""


@pytest.fixture
def scripted(tmp_path, monkeypatch):
    """`(module, script)`: a script of its own name in a folder on the path, and an empty test module beside it."""
    name = f'parity_script_{tmp_path.name}'.replace('-', '_')
    (tmp_path / f'{name}.py').write_text(SCRIPT, encoding='utf-8')
    (tmp_path / f'test_{name}.py').write_text('', encoding='utf-8')
    monkeypatch.syspath_prepend(str(tmp_path))
    yield drivers.import_from(tmp_path, f'test_{name}'), drivers.import_from(tmp_path, name), name
    sys.modules.pop(name, None), sys.modules.pop(f'test_{name}', None)


def test_a_script_called_in_the_test_s_process_is_compared_as_a_process_of_its_own(scripted, tmp_path, monkeypatch):
    module, script, name = scripted
    import io

    def test_it():
        script.answer = lambda: ''  # what a test puts in the module reaches no other process
        monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'cwd': str(tmp_path)})))
        assert script.main([]) == 0
    module.test_it = test_it
    run = Recorder(tmp_path)
    assert drivers.drive_main(run, drivers.Corpus('x', 'p', 'm.py', (), 'main', f'{name}.main', name), module) == []
    [(_, code, stdout)] = run.calls
    assert (code, stdout) == (0, f'the real text{os.linesep}second{os.linesep}'.encode())


@pytest.mark.parametrize('swapped', ['run', 'reader'])
def test_what_a_test_puts_in_its_own_process_does_not_reach_the_comparison(scripted, tmp_path, monkeypatch, swapped):
    module, script, name = scripted
    import io
    import subprocess

    def test_it():
        monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'cwd': str(tmp_path)})))
        if swapped == 'run':
            monkeypatch.setattr(subprocess, 'run', lambda *a, **k: None)
        else:
            monkeypatch.setattr(Path, 'read_text', lambda *a, **k: 1 / 0)
        assert script.main([]) == 0
    module.test_it = test_it
    run = Recorder(tmp_path)
    assert drivers.drive_main(run, drivers.Corpus('x', 'p', 'm.py', (), 'main', f'{name}.main', name), module) == []
    assert [code for _, code, _ in run.calls] == ([0] if swapped == 'run' else [])


def test_a_copy_of_the_script_elsewhere_is_not_compared(tmp_path):
    import types
    ran = []

    class Rig:
        env: dict = {}

        def run(self, flag, payload, script=tmp_path / 'gate.py'):
            ran.append(script)
            return types.SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    def test_it():
        Rig().run('--x', {'n': 1})
        Rig().run('--x', {'n': 2}, script=tmp_path / 'lone' / 'gate.py')
    module = types.ModuleType('m')
    module.Rig, module.test_it = Rig, test_it
    run = Recorder(tmp_path)
    assert drivers.drive_method(run, drivers.Corpus('x', 'p', 'm.py', (), 'method', 'Rig.run', 'gate'), module) == []
    assert len(ran) == 2 and len(run.calls) == 1


def test_the_other_side_s_writes_in_the_project_folder_reach_no_test(scripted, tmp_path):
    import subprocess
    module, script, name = scripted
    log = tmp_path / 'project' / '.claude' / 'anchors' / 'log.ndjson'
    seen = []

    def other_side():
        seen.append(log.exists())
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text('from the other side')

    def helper():
        return subprocess.run([sys.executable, script.__file__], capture_output=True,
                              input=raw({'cwd': str(tmp_path / 'project')}))

    def test_it():
        module.helper()
        assert log.read_text() == 'line\n'
    (tmp_path / 'project').mkdir()
    module.helper, module.test_it = helper, test_it
    spec = drivers.Corpus('x', 'p', 'm.py', (), 'helper', 'helper', name, folder=True)
    assert drivers.drive_helper(Recorder(tmp_path, other_side), spec, module) == []
    assert seen == [False]


# ---- a stamp each side reads from its own clock

NOW = 1_800_000_000.5  # 2027-01-15T08:00:00Z: the direct side runs 2 s from here, then the opencode side 3 s


@pytest.mark.parametrize(('other', 'same'), [
    ('context:gone (noticed 2027-01-15T08:00:03+00:00), changed at 2027-01-15T08:00:01+00:00', True),
    ('context:gone (noticed 2027-01-15T08:00:02+00:00), changed at 2027-01-15T08:00:01+00:00', True),
    ('context:gone (noticed 2027-01-15T08:00:00+00:00), changed at 2027-01-15T08:00:01+00:00', False),  # before its run
    ('context:gone (noticed 2027-01-15T08:00:06+00:00), changed at 2027-01-15T08:00:01+00:00', False),  # after it
    ('context:gone (noticed 2027-01-15T05:00:03-03:00), changed at 2027-01-15T08:00:01+00:00', False),  # another form
    ('context:gone (noticed 2027-01-15T08:00:03Z), changed at 2027-01-15T08:00:01+00:00', False),
    ('context:gone (noticed 08:00:03), changed at 2027-01-15T08:00:01+00:00', False),
    ('context:gone (noticed ), changed at 2027-01-15T08:00:01+00:00', False),
    ('context:gone (noticed 2027-01-15T08:00:03+00:00), changed at 2027-01-15T08:00:03+00:00', False),  # no clock's
    ('context:left (noticed 2027-01-15T08:00:03+00:00), changed at 2027-01-15T08:00:01+00:00', False),
    ('none', False)])
def test_only_the_time_a_side_noticed_may_differ_and_only_within_its_own_run(other, same):
    text = 'context:gone (noticed 2027-01-15T08:00:01+00:00), changed at 2027-01-15T08:00:01+00:00'
    assert reading.same_but_clock(text, other, NOW, NOW + 2, NOW + 5) is same
    assert not reading.same_but_clock(text, other.replace('T08:00:01+00:00)', 'T07:59:59+00:00)'), None, NOW, NOW)
    assert reading.same_but_clock(text, text, None, NOW, NOW)


def test_the_direct_side_s_own_time_is_held_to_its_run_too():
    late = 'context:(noticed 2027-01-15T08:00:04+00:00)'
    assert not reading.same_but_clock(late, late.replace(':04', ':05'), NOW, NOW + 2, NOW + 5)
