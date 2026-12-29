"""The floor's cells, offline: each run whole (`guard_cells.Run.one`) over a stand-in of opencode that drives the real
stub model (`tests/mini_opencode.py`), with every hook working, with each one missing, and as a mutation run; the
readers of a request, against the shapes opencode 2.2.5 was recorded to send; the served session, over a stand-in
server; and the scratch list."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import guard_cells, homes, record
from probes.paths import typed, typed_setup
from tests.mini_opencode import EFFECTS, Mini, MiniAdapter, patch

FLOOR = record.GUARD_CELLS_FLOOR
SHA = '0123456789abcdef0123456789abcdef01234567'
# The effect each cell needs, by the check that goes red without it.
NEEDS = {
    'anchor-reinjection': {'startup': 'the first request holds the anchor as it was then, under the startup key',
                           'resume': "the second process's first request holds the anchor as it was then, under the "
                                     'resume key',
                           'compact': 'the first request after the manual compaction holds the anchor as it was then, '
                                      'under the compact key'},
    'dispatch-hint': {'dispatch': "the prompt's own message carries the dispatch hint naming "
                                  'humblepowers:systematic-debugging'},
    'ruff-after-write': {'ruff': 'the file `write` left badly formatted is formatted'},
    'final-block-advice': {'advice': 'the turn that dropped the ask goes on with the advice naming it'},
    'owner-acts-file-deny': {'gate': "every call was denied with owner_acts_gate's reason"},
}


@pytest.fixture
def cell_run(tmp_path, monkeypatch):
    """`cell_run(cell, effects, mutation=...)`: the record one rep of the cell writes over the stand-in, written to
    the task's records folder."""
    records = tmp_path / 'records'
    out = records / 'w2'

    def go(cell, effects=EFFECTS, *, mutation=False, mini=None, crash=False):
        mini = mini or Mini(effects)
        patch(monkeypatch, mini, crash=crash)
        run = object.__new__(guard_cells.Run)
        run.__dict__.update(
            harness='opencode', cell=cell, reps=1, first_rep=1, mutation=mutation, prefix='w2', task='w2', out=out,
            settings=SimpleNamespace(records=records, python=Path(sys.executable), craft_collection=tmp_path / 'craft',
                                     binary=lambda harness: Path('C:/Users/me/bin/opencode.exe')),
            run_dir=tmp_path / homes.new_id('run'), sha=SHA, dirty=False, craft='833b568', craft_dirty=False,
            version=record.PINNED['opencode'], adapter=MiniAdapter(mini))

        data = run.one((record.latest_rep(out, run.probe()) or 0) + 1)
        run.write(data)
        return data

    go.records, go.out = records, out
    return go


def problems(cell_run, data) -> list[str]:
    return record.validate(data, records_root=cell_run.records)


@pytest.mark.parametrize('cell', FLOOR)
def test_a_floor_cell_passes_with_its_hook_and_its_mutation_run_goes_red_without_it(cell_run, cell):
    data = cell_run(cell)
    assert data['verdict'] == 'pass', data.get('cause')
    assert data['observed'] == data['expected'] == guard_cells.expected_for(cell, 'opencode')
    assert data['probe_id'] == f'w2-guard-opencode-{cell}' and 'mutation' not in data
    assert set(data['own_checks']) <= set(data['checks']) and set(NEEDS[cell].values()) <= set(data['own_checks'])
    assert problems(cell_run, data) == []
    mutated = cell_run(cell, (), mutation=True)
    assert mutated['verdict'] == 'pass', mutated.get('cause')
    assert mutated['probe_id'] == f'w2-guard-opencode-{cell}-mutation'
    assert (mutated['observed'], mutated['of'], mutated['session_ran'], mutated['mutation']) == (
        'red', f'w2-guard-opencode-{cell}--1.json', True, 'plugin-entry-removed')
    assert [mutated['checks'][name] for name in data['own_checks']] == [False] * len(data['own_checks'])
    assert any(name.startswith('with no adapter, ') and held for name, held in mutated['checks'].items())
    assert problems(cell_run, mutated) == []


@pytest.mark.parametrize(('cell', 'effect'), [(cell, effect) for cell, needs in NEEDS.items() for effect in needs])
def test_a_floor_cell_fails_at_the_check_of_the_hook_that_does_not_work(cell_run, cell, effect):
    data = cell_run(cell, EFFECTS - {effect})
    assert data['verdict'] == 'fail' and data['checks'][NEEDS[cell][effect]] is False
    assert NEEDS[cell][effect] in data['cause']
    assert problems(cell_run, data) == []


@pytest.mark.parametrize('cell', FLOOR)
def test_a_mutation_run_whose_hook_still_works_is_green_and_fails(cell_run, cell):
    cell_run(cell)
    data = cell_run(cell, mutation=True)
    assert (data['observed'], data['verdict']) == ('green', 'fail')
    assert 'the check held without the adapter' in data['cause']


@pytest.mark.parametrize('cell', ['anchor-reinjection', 'final-block-advice'])
def test_a_later_process_that_fails_fails_the_cell_and_its_mutation_run(cell_run, cell):
    label = {'anchor-reinjection': 'resume', 'final-block-advice': 'next'}[cell]
    cell_run(cell)
    for effects, mutation in ((EFFECTS, False), ((), True)):
        mini = Mini(effects)
        mini.exits[label] = 4
        data = cell_run(cell, mini=mini, mutation=mutation)
        assert data['checks']['the harness exited 0'] is False and data['verdict'] == 'fail', mutation


def test_a_server_that_stopped_by_itself_fails_the_anchor_cell(cell_run):
    data = cell_run('anchor-reinjection', crash=True)
    assert data['checks']['the harness exited 0'] is False and data['verdict'] == 'fail'


@pytest.mark.parametrize('cell', ['anchor-reinjection', 'final-block-advice'])
def test_a_second_process_of_another_session_fails_the_cell(cell_run, cell):
    mini = Mini()
    mini.new_session_on_continue = True
    data = cell_run(cell, mini=mini)
    assert data['verdict'] == 'fail' and 'session' in data['cause']


def test_a_turn_that_goes_on_twice_fails_the_final_block_cell(cell_run):
    mini = Mini()
    mini.extra_turns = 1
    data = cell_run('final-block-advice', mini=mini)
    assert data['checks']['the turn goes on once'] is False and data['verdict'] == 'fail'


def test_the_anchor_cell_reads_the_anchor_as_it_was_at_each_start(cell_run):
    data = cell_run('anchor-reinjection')
    assert len(set(data['anchors'].values())) == 3
    assert data['effect'] == {'keys': ['startup', 'resume', 'compact'], 'markers': ['startup', 'resume', 'compact'],
                              'runs': 3}
    assert [p['process'] for p in data['processes']] == ['first', 'resume', 'serve']


def test_an_anchor_kept_from_an_earlier_start_does_not_pass_for_the_later_one():
    entry, old, new = guard_cells.ANCHOR_ENTRY, 'ANCHOR-STARTUP-1', 'ANCHOR-RESUME-2'
    key = guard_cells.instruction_key(entry, 'startup')
    body = {'messages': [{'role': 'system', 'content': f'<context key="{key}">\n{old}\n</context>'},
                         {'role': 'user', 'content': f'the file now says {new}'}]}
    assert guard_cells.instruction(body, entry, 'startup') == old
    assert guard_cells.instruction(body, entry, 'resume') is None


# ---- the mutation record's own check


def _pair(cell_run, cell='dispatch-hint'):
    cell_run(cell)
    return cell_run(cell, (), mutation=True)


@pytest.mark.parametrize(('change', 'needle'), [
    (lambda d: d.update(session_ran=False), 'verdict'),
    (lambda d: d.update(of='w2-guard-opencode-dispatch-hint--7.json'), 'of'),
    (lambda d: d.update(of='w2-guard-opencode-ruff-after-write--1.json'), 'of'),
    (lambda d: d.update(mutation='something-else'), 'mutation'),
    (lambda d: d.update(observed='allow'), 'observed'),
    (lambda d: d.pop('step_observed'), 'step_observed'),
    (lambda d: d.pop('list_sha256'), 'list_sha256'),
    (lambda d: d.update(own_checks=[]), 'own_checks'),
    (lambda d: d.update(own_checks=['a check the cell does not have']), 'verdict'),
    (lambda d: d['checks'].update({name: True for name in d['own_checks']}), 'verdict'),
    (lambda d: d['checks'].update({'the harness exited 0': False}), 'verdict'),
    (lambda d: d.update(probe_id='w2-guard-opencode-dispatch-hint'), 'probe_id'),
])
def test_a_passing_mutation_record_that_shows_no_red_run_is_refused(cell_run, change, needle):
    data = _pair(cell_run)
    assert problems(cell_run, data) == []
    change(data)
    found = problems(cell_run, data)
    assert any(problem.startswith(f'{needle}:') for problem in found), found


def test_a_mutation_of_a_record_that_did_not_pass_is_refused(cell_run):
    data = _pair(cell_run)
    path = cell_run.out / data['of']
    cell = json.loads(path.read_text(encoding='utf-8'))
    path.write_text(json.dumps({**cell, 'verdict': 'fail'}), encoding='utf-8')
    assert any(p.startswith('of:') for p in problems(cell_run, data))
    first = data['own_checks'][0]
    path.write_text(json.dumps({**cell, 'checks': {**cell['checks'], first: False}}), encoding='utf-8')
    assert any(p.startswith('own_checks:') for p in problems(cell_run, data))


def test_a_mutation_record_of_a_cell_outside_the_floor_is_refused(cell_run):
    data = _pair(cell_run)
    data.update(guard_cell='canary', probe_id='w2-guard-opencode-canary-mutation')
    assert any('no mutation run' in p for p in problems(cell_run, data))


# ---- the command line


def _settings(tmp_path, monkeypatch):
    from probes.homes import sessions

    settings = SimpleNamespace(probe_root=tmp_path / 'w2', records=tmp_path / 'records',
                               craft_collection=tmp_path / 'craft', python=Path(sys.executable))
    monkeypatch.setattr(homes, 'settings', lambda: settings)
    monkeypatch.setattr(sessions, 'git_head', lambda folder: ('0' * 40, False))
    return settings


def test_the_mutation_run_of_a_cell_outside_the_floor_is_refused(tmp_path, monkeypatch, capsys):
    _settings(tmp_path, monkeypatch)
    assert guard_cells.main(['--harness', 'opencode', '--cell', 'canary', '--mutation']) == 2
    assert 'floor cells' in capsys.readouterr().err


def test_a_mutation_run_needs_the_cell_s_record_first(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path, monkeypatch)
    argv = ['--harness', 'opencode', '--cell', 'dispatch-hint', '--mutation']
    assert guard_cells.main(argv) == 2
    assert 'run the cell without --mutation first' in capsys.readouterr().err
    (settings.records / 'w2').mkdir(parents=True)
    (settings.records / 'w2' / 'w2-guard-opencode-dispatch-hint--1.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(guard_cells.Run, 'run', lambda self: ['pass'] if self.mutation else ['fail'])
    assert guard_cells.main(argv) == 0


@pytest.mark.parametrize(('harness', 'cell'), [('claude', 'series-guard'), ('opencode', 'guard-near-miss')])
def test_the_scratch_list_serves_opencode_s_test_profile_only(tmp_path, monkeypatch, capsys, harness, cell):
    _settings(tmp_path, monkeypatch)
    assert guard_cells.main(['--harness', harness, '--cell', cell, '--scratch-list']) == 2
    assert '--scratch-list' in capsys.readouterr().err


# ---- the scratch list and the home's policy


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'), reason='TOOLFRAME_CRAFT_COLLECTION is unset')
def test_the_scratch_list_holds_a_row_per_entry_the_replay_admits_at_the_tree_s_digests(tmp_path):
    from toolframe.bridge import entries, parity

    craft = Path(os.environ['TOOLFRAME_CRAFT_COLLECTION'])
    listing = guard_cells.write_scratch_list(craft, tmp_path / 'list' / 'opencode.toml')
    rows = entries.read_list(listing)
    assert [row['entry'] for row in rows] == list(parity.ENTRIES) and len(rows) == 13
    assert not any('feedback_nudge' in row['entry'] for row in rows)
    for name in {row['plugin'] for row in rows}:
        assert typed_setup.unlisted(craft / 'plugins' / name, listing) is None, name


def test_a_home_put_on_another_list_names_it_in_its_policy_and_its_spec(tmp_path):
    import tomllib

    listing = tmp_path / 'scratch-list.toml'
    listing.write_text('# no row\n', encoding='utf-8')
    home = tmp_path / 'home'
    home.mkdir()
    typed.write_spec(home, {'policy': (tmp_path / 'policy.toml').as_posix(), 'plugin_roots': ['C:/p/a'],
                            'listing': typed_setup.LIST.as_posix()})
    session = SimpleNamespace(workdir=tmp_path / 'work', stub_url='http://127.0.0.1:1', binary=Path('C:/b/opencode.exe'))
    guard_cells.use_policy(home, session, python=Path('C:/py/python.exe'), model='gpt-5')
    policy = tomllib.loads((tmp_path / 'policy.toml').read_text(encoding='utf-8'))
    assert policy['allowed_list'] == typed_setup.LIST.as_posix() and policy['relay']['model'] == 'gpt-5'
    guard_cells.use_policy(home, session, python=Path('C:/py/python.exe'), listing=listing)
    policy = tomllib.loads((tmp_path / 'policy.toml').read_text(encoding='utf-8'))
    assert policy['allowed_list'] == typed.read_spec(home)['listing'] == listing.as_posix()


def test_opencode_starts_without_the_adapter_from_the_planned_home(tmp_path, monkeypatch):
    # The launcher's plan writes the session's environment; opencode then starts with it, and the config it starts
    # from is kept.
    seen = []
    config = tmp_path / 'opencode.json'
    config.write_text('{"plugins": []}', encoding='utf-8')
    home = tmp_path / 'home'
    home.mkdir()
    typed.write_spec(home, {'opencode_config': config.as_posix(), 'listing': typed_setup.LIST.as_posix()})
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    session = SimpleNamespace(evidence=evidence, binary='opencode.exe', argv_tail=['run', 'x'], workdir=tmp_path)

    def run_process(argv, *, env, cwd, stdout, stderr):
        seen.append((argv, env))
        if argv == ['plan']:
            spec = typed.read_spec(home)
            assert spec['mutation'] == 'plugin-entry-removed'
            Path(spec['env_file']).write_text('{"PATH": "C:/planned"}', encoding='utf-8')
        return 0, 1.0

    monkeypatch.setattr(homes, 'run_process', run_process)
    adapter = SimpleNamespace(child=lambda session, home: (['plan'], {}, tmp_path))
    launch = guard_cells.start_without_adapter(adapter, session, home)
    assert seen == [(['plan'], {}), (['opencode.exe', 'run', 'x'], {'PATH': 'C:/planned'})]
    assert launch.exit_code == 0 and launch.facts['list_path'] == typed_setup.LIST.as_posix()
    assert (evidence / guard_cells.MUTATED_CONFIG).read_text(encoding='utf-8') == '{"plugins": []}'
    monkeypatch.setattr(homes, 'run_process', lambda *a, **k: (3, 0.1))
    with pytest.raises(homes.SetupError, match='the launcher plan of the mutation run exited 3'):
        guard_cells.start_without_adapter(adapter, session, home)


# ---- reading a request, in the shapes opencode 2.2.5 was recorded to send


def test_an_instruction_key_is_the_one_the_bridge_puts():
    # The key of the events fixture's entry, as the stub logs of the bridge's live checks hold it.
    assert guard_cells.instruction_key('session-events/start-session-start', 'startup') == (
        'toolframe.session-events.start-session-start.3299fa4a.startup')


def test_the_bridge_s_own_module_gives_the_same_key(tmp_path):
    import shutil
    import subprocess

    node = shutil.which('node')
    if node is None:
        pytest.skip('node is not on PATH')
    module = (typed_setup.PACKAGE / 'events' / 'session.js').as_uri()
    script = tmp_path / 'key.mjs'
    script.write_text(f'import {{ entryKey }} from {json.dumps(module)};\n'
                      f'console.log(entryKey({json.dumps(guard_cells.ANCHOR_ENTRY)}, "compact"));\n', encoding='utf-8')
    done = subprocess.run([node, str(script)], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == guard_cells.instruction_key(guard_cells.ANCHOR_ENTRY, 'compact')


@pytest.mark.parametrize('rendered', [
    '<context key="{key}">\nMARK\n</context>\nWhen you create a worktree',
    '<system-update>\n&lt;context key="{key}"&gt;\nMARK\n&lt;/context&gt;\n</system-update>',
])
def test_an_instruction_is_read_in_the_system_prompt_and_in_an_update_message(rendered):
    key = guard_cells.instruction_key(guard_cells.ANCHOR_ENTRY, 'resume')
    body = {'messages': [{'role': 'user', 'content': rendered.format(key=key)}]}
    assert guard_cells.instruction(body, guard_cells.ANCHOR_ENTRY, 'resume') == 'MARK'
    assert guard_cells.instruction(body, guard_cells.ANCHOR_ENTRY, 'startup') is None
    assert guard_cells.instruction(None, guard_cells.ANCHOR_ENTRY, 'resume') is None


def test_a_hook_block_counts_only_for_its_entry_and_only_in_a_user_message():
    block = f'"go"\n\n<hook-context entry="{guard_cells.DISPATCH_ENTRY}">HINT</hook-context>'
    assert guard_cells.hook_blocks({'messages': [{'role': 'user', 'content': block}]},
                                   guard_cells.DISPATCH_ENTRY) == ['HINT']
    assert guard_cells.hook_blocks({'messages': [{'role': 'assistant', 'content': block}]},
                                   guard_cells.DISPATCH_ENTRY) == []
    assert guard_cells.hook_blocks({'messages': [{'role': 'user', 'content': block}]}, 'another/entry-prompt') == []


@pytest.mark.parametrize(('blocks', 'held'), [
    ([f'<toolkit-dispatch>\n- {guard_cells.DISPATCH_SKILL}: x\n</toolkit-dispatch>'], True), ([], False),
    (['<toolkit-dispatch>\n- humblepowers:brainstorming: x\n</toolkit-dispatch>'], False),
    ([f'<toolkit-dispatch>\n- {guard_cells.DISPATCH_SKILL}: x\n</toolkit-dispatch>'] * 2, False)])
def test_the_dispatch_hint_must_name_the_skill_the_prompt_matches_once(blocks, held):
    assert guard_cells.hint_names_skill(blocks) is held


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'), reason='TOOLFRAME_CRAFT_COLLECTION is unset')
def test_the_plugins_scripts_answer_the_cells_prompts_as_the_cells_expect(tmp_path):
    # The published scripts, run directly: the prompt matches the skill, the ask is one the gate records, and the
    # report drops it while the restated answer carries it.
    import subprocess

    plugins = Path(os.environ['TOOLFRAME_CRAFT_COLLECTION']) / 'plugins'
    env = {**os.environ, 'CLAUDE_PLUGIN_DATA': str(tmp_path / 'data'), guard_cells.FINAL_BLOCK_SWITCH: 'on',
           'PYTHONDONTWRITEBYTECODE': '1'}

    def hook(script, flag, **payload):
        payload = {'session_id': 's', 'cwd': str(tmp_path), 'toolframe': {'prompt_origin': 'plugin'}, **payload}
        done = subprocess.run([sys.executable, '-B', str(plugins / script), flag], input=json.dumps(payload), env=env,
                              capture_output=True, text=True, encoding='utf-8', check=True)
        return done.stdout.strip()

    prompt = f'"{guard_cells.prompt_text(guard_cells.DISPATCH_PROMPT)}"'
    hint = hook('humblepowers/skills/choosing-tools/scripts/inject_dispatch.py', '--prompt-submit', prompt=prompt)
    assert guard_cells.hint_names_skill([hint]), hint
    gate = 'session-workflow/hooks/final_block_gate.py'
    assert hook(gate, '--stop', last_assistant_message=guard_cells.ASK) == ''
    # On opencode the next prompt clears nothing.
    assert hook(gate, '--prompt-submit', prompt=f'"{guard_cells.NEXT_PROMPT}"') == ''
    advice = json.loads(hook(gate, '--stop', last_assistant_message=guard_cells.REPORT))
    text = advice['hookSpecificOutput']['additionalContext']
    assert guard_cells.advises({'messages': [{'role': 'user', 'content': text}]}), text
    assert hook(gate, '--stop', last_assistant_message=guard_cells.RESTATED) == ''


# ---- the served session, over a stand-in server


SERVER = '''
import http.server, sys

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def answer(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        code = 200 if self.headers.get('Authorization', '').startswith('Basic ') else 401
        code = 404 if self.path.endswith('/command') else code
        self.send_response(code); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'{}')
    do_GET = do_POST = answer

if sys.argv[2] == 'exit':
    sys.exit(4)
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
'''


def _served(tmp_path, mode):
    script = tmp_path / 'server.py'
    script.write_text(SERVER, encoding='utf-8')
    port = guard_cells.free_port()
    return guard_cells.Served([sys.executable, '-B', str(script), str(port), mode], env=dict(os.environ), cwd=tmp_path,
                              evidence=tmp_path, port=port, password='p', invocation='i')


def test_a_served_session_is_waited_for_asked_and_stopped_by_the_probe(tmp_path):
    with _served(tmp_path, 'serve') as server:
        assert server.ready
        assert server.api('POST', '/api/session', {})[0] == 200
        assert server.api('POST', '/api/session/s/command', {'name': 'anchor'})[0] == 404
    assert server.stopped_by_probe and server.ended and server.exit_code is not None
    kept = json.loads((tmp_path / 'serve-requests.json').read_text(encoding='utf-8'))
    assert [r['status'] for r in kept] == [200, 404]
    assert set(server.evidence_files()) == {'serve_requests_json'}


def test_a_server_that_ends_by_itself_is_not_ready_and_did_not_end_as_it_should(tmp_path):
    with _served(tmp_path, 'exit') as server:
        assert not server.ready
    assert server.exit_code == 4 and not server.stopped_by_probe and not server.ended


def test_the_compaction_is_waited_for_until_the_third_session_start_is_logged(tmp_path):
    line = json.dumps({'command': 'session-start', 'entries': [{'entry': guard_cells.ANCHOR_ENTRY, 'exit_code': 0}]})
    log = tmp_path / typed_setup.LOG
    log.write_text(f'{line}\n{line}\n', encoding='utf-8')
    spec = {'data_folder': str(tmp_path)}
    assert guard_cells.compaction_logged(spec, False)() is False
    log.write_text(f'{line}\n{line}\n{line}\n', encoding='utf-8')
    assert guard_cells.compaction_logged(spec, False)() is True
    assert guard_cells.compaction_logged({'data_folder': str(tmp_path / 'absent')}, True)() is True


def test_a_wait_answers_whether_its_test_held():
    seen = iter([False, False, True])
    assert guard_cells.wait_until(lambda: next(seen), 5, step=0.01) is True
    assert guard_cells.wait_until(lambda: False, 0.05, step=0.01) is False
