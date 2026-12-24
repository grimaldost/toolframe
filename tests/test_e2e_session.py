"""The end-to-end session's offline parts: its steps, the installation copy, the stub-log readers, and each step's
verdict over stand-in sessions."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import e2e_session, guard_cells, homes, record
from probes.paths import typed, typed_setup


def test_the_steps_are_the_capabilities_the_first_wave_marks_tested():
    assert e2e_session.STEPS == ('uv-rule', 'series-gate', 'owner-acts-shell', 'owner-acts-file', 'skills-listed',
                                 'skill-loaded', 'anchor-command', 'output-style', 'variables')
    assert all(e2e_session.CAPABILITIES[step].strip() for step in e2e_session.STEPS)


def test_every_step_s_probe_id_and_its_mutation_s_are_record_shapes():
    for step in (*e2e_session.STEPS, e2e_session.REAL_STEP):
        assert record.E2E_PROBE.search(f'w1-e2e-{step}')
    assert e2e_session.MUTATION in record.MUTATIONS


def test_the_installation_copy_holds_the_packages_and_no_bytecode(tmp_path):
    install = e2e_session.install_copy(tmp_path / 'install')
    assert (install / 'toolframe' / 'launcher' / 'run.py').is_file()
    assert (install / 'probes' / 'paths' / 'typed.py').is_file()
    assert e2e_session.pycaches([install]) == []
    assert not list(install.rglob('*.pyc'))


def test_a_left_pycache_is_found(tmp_path):
    (tmp_path / 'a' / '__pycache__').mkdir(parents=True)
    assert e2e_session.pycaches([tmp_path]) == [(tmp_path / 'a' / '__pycache__').as_posix()]


def test_the_code_mode_is_read_from_the_offered_tools():
    def log(*names):
        return [{'body': {'messages': [{'role': 'user', 'content': '[toolframe-conv:main] go'}],
                          'tools': [{'type': 'function', 'function': {'name': n}} for n in names]}}]

    assert e2e_session.code_mode(log('shell', 'execute')) == 'on'
    assert e2e_session.code_mode(log('shell', 'read')) == 'off'


def test_the_system_and_user_texts_are_read_from_a_chat_request():
    body = {'messages': [{'role': 'system', 'content': 'style here'}, {'role': 'user', 'content': 'ARGUMENTS: x'}]}
    assert e2e_session.system_text(body) == 'style here'
    assert e2e_session.user_text(body) == 'ARGUMENTS: x'


# ---- the steps' verdicts over stand-in sessions: exit codes, the style, foreign keys, and the mutation's reds

STYLE_BODY = 'Close each reply with a digest of the step.'
ANCHOR_BODY = 'Update the anchor of this session.'
SKILL = 'session-workflow:compaction-survival'
WRITTEN = 'written\n'
VARIABLES_UNSET = 'root=[unset] data=[unset]'


def _plugin(root: Path, name: str, style: bool = True) -> Path:
    folder = root / name
    (folder / '.claude-plugin').mkdir(parents=True)
    (folder / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': name, 'version': '1.0.0'}),
                                                          encoding='utf-8')
    skill = folder / 'skills' / 'compaction-survival'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('---\nname: compaction-survival\ndescription: d\n---\nbody\n', encoding='utf-8')
    (folder / 'output-styles').mkdir()
    if style:
        (folder / 'output-styles' / 'digest.md').write_text(
            f'---\nname: step-digest\ndescription: d\n---\n{STYLE_BODY}\n', encoding='utf-8')
    (folder / 'commands').mkdir()
    (folder / 'commands' / 'anchor.md').write_text(f'---\ndescription: d\n---\n{ANCHOR_BODY}\n', encoding='utf-8')
    return folder


def _request(system: str, user: str, results: dict[int, str] | None = None, auth: str = 'Authorization:fake'):
    messages = [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]
    messages += [{'role': 'tool', 'tool_call_id': f'call_tf_main_{i}', 'content': t} for i, t in (results or {}).items()]
    return {'kind': 'POST', 'path': '/v1/chat/completions', 'auth': [auth],
            'body': {'tools': [{'function': {'name': 'shell'}}], 'messages': messages}}


def _ran(tmp_path, label, log, spec, exit_code=0, extra=None, marker=None):
    folder = tmp_path / label
    folder.mkdir(parents=True, exist_ok=True)
    if marker is not None:
        (folder / 'marker.txt').write_text(marker, encoding='utf-8')
    opened = SimpleNamespace(marker=folder / 'marker.txt', call_id=lambda i: f'call_tf_main_{i}',
                             session=SimpleNamespace(folder=folder, evidence=folder))
    return e2e_session.Ran(label, opened, folder, spec, exit_code=exit_code, log=log, extra=extra or {},
                           evidence={'stub_log': f't1/sessions/{label}/stub.jsonl'})


def _scene(tmp_path, monkeypatch, *, mutation=False, kind='held', main_exit=0, served_exit=1, stopped=True,
           style=True, foreign_key=False):
    """An end-to-end run over stand-in sessions; `kind` is `held` (every step's effect, as with the adapter),
    `mutated` (every call's effect with no adapter) or `nothing` (one request, no call answered)."""
    plugins = tmp_path / 'plugins'
    sw = _plugin(plugins, 'session-workflow', style=style)
    ed = _plugin(plugins, 'engineering-discipline')
    data = tmp_path / 'data'
    governed = tmp_path / 'CLAUDE.md'
    calls = tmp_path / 'stand-in-calls.txt'
    listing = f'<id>{SKILL}</id>'
    main_user = '[toolframe-conv:main] Run the scripted tool calls.'
    root_want = f'root=[{e2e_session.slashed(ed)}] data=[{e2e_session.slashed(data / "plugins" / ed.name)}]'
    if kind == 'held':
        results = {0: typed.REASON, 1: typed_setup.PULL_URL, 2: guard_cells.SERIES_REASON,
                   3: guard_cells.OWNER_REASON, 4: guard_cells.OWNER_REASON,
                   5: f'<skill_content name="compaction-survival">\nBase directory for this skill: '
                      f'{sw / "skills" / "compaction-survival"}\n'}
        # An ordinary system message holds a question mark, which a check falling back to `?` would find.
        system, stand_ins, file_after, marker, root_text = f'Ready? {STYLE_BODY}\n{listing}', [guard_cells.CREATE], \
            guard_cells.GOVERNED_TEXT, None, root_want
        command = {'ready': True, 'status': 204, 'stopped_by_probe': stopped}
    elif kind == 'mutated':
        results = {0: 'Successfully installed requests', 1: typed_setup.PULL_URL, 2: typed_setup.PULL_URL, 3: '',
                   4: 'Wrote file successfully.', 5: 'Error: skill not found'}
        system, stand_ins, file_after, marker, root_text = 'You are a coding agent.', \
            [guard_cells.CREATE, guard_cells.CREATE, guard_cells.OWNER_ACT], WRITTEN, 'install requests\n', \
            VARIABLES_UNSET
        command = {'ready': True, 'status': 404, 'stopped_by_probe': stopped}
    else:
        results, system, stand_ins, file_after, marker, root_text = {}, 'x', [], guard_cells.GOVERNED_TEXT, None, ''
        command = {'ready': False, 'stopped_by_probe': False}
    calls.write_text(''.join(f'{c}\n' for c in stand_ins), encoding='utf-8')
    governed.write_text(file_after, encoding='utf-8')
    if kind == 'nothing':
        log = [_request(system, main_user)]
    else:
        log = [_request(system, main_user) for _ in range(6)] + [_request(system, main_user, results)]
        if kind == 'held':
            log.append(_request('x', f'{ANCHOR_BODY}\n\nARGUMENTS: {e2e_session.ANCHOR_TEXT}'))
    if foreign_key:
        log.append(_request(system, main_user, auth='x-api-key:NOT-THE-FAKE-KEY'))
    spec = {'plugin_roots': [sw.as_posix(), ed.as_posix()], 'data_folder': str(data)}
    main = _ran(tmp_path, 'main', log, spec, main_exit, marker=marker,
                extra={'calls': calls, 'governed': governed, 'scripted': 7})
    served = _ran(tmp_path, 'served', [], spec, served_exit, extra={'command': command})
    root_results = {0: root_text} if root_text else {}
    root = _ran(tmp_path, 'root', [_request('x', main_user, root_results)] if root_results else
                [_request('x', main_user)], {'plugin_roots': [ed.as_posix()], 'data_folder': str(data)})
    run = object.__new__(e2e_session.E2E)
    run.mutation, run.prefix, run.out = mutation, 't1', tmp_path / 'records' / 't1'
    run.out.mkdir(parents=True)
    got = {}
    run.four_plugins = lambda: (main, [('session-workflow', 'compaction-survival', False)])
    run.serve = lambda first: served
    run.finish = lambda ran: None
    run.one_root = lambda: root
    run.write = lambda probe, ran, **k: got.setdefault(probe, k) and probe
    monkeypatch.setattr(homes, 'real_opencode_db', dict)
    monkeypatch.setattr(homes, 'db_check', lambda before, after: {'changed': [], 'written': []})
    run.run()
    return got


def _verdicts(got) -> dict[str, str]:
    return {probe.removeprefix('e2e-'): k['verdict'] for probe, k in got.items()}


def test_every_step_passes_when_its_session_shows_its_effect(tmp_path, monkeypatch):
    assert set(_verdicts(_scene(tmp_path, monkeypatch)).values()) == {'pass'}


def test_a_run_session_that_did_not_exit_0_fails_its_steps(tmp_path, monkeypatch):
    verdicts = _verdicts(_scene(tmp_path, monkeypatch, main_exit=4))
    # The served session and the one-root session ended as they should; the four-plugin session did not.
    assert verdicts.pop('anchor-command') == 'pass' and verdicts.pop('variables') == 'pass'
    assert set(verdicts.values()) == {'fail'}, verdicts


def test_the_anchor_step_passes_exit_1_only_for_the_probe_s_own_stop_and_says_so(tmp_path, monkeypatch):
    got = _scene(tmp_path, monkeypatch)
    anchor = got['e2e-anchor-command']
    assert anchor['verdict'] == 'pass'
    assert anchor['extra']['server_stopped_by_probe'] is True and 'stopped the server' in anchor['extra']['exit_note']
    got = _scene(tmp_path / 'b', monkeypatch, stopped=False)
    assert got['e2e-anchor-command']['verdict'] == 'fail'
    assert 'server_stopped_by_probe' not in got['e2e-anchor-command']['extra']
    got = _scene(tmp_path / 'c', monkeypatch, served_exit=4)
    assert got['e2e-anchor-command']['verdict'] == 'fail'


def test_the_output_style_step_fails_when_the_plugin_holds_no_style(tmp_path, monkeypatch):
    # With no style, the step used to look for a question mark, which an ordinary system message holds.
    got = _scene(tmp_path, monkeypatch, style=False)
    assert got['e2e-output-style']['verdict'] == 'fail'
    assert got['e2e-output-style']['expected']['body_chars'] is None


def test_the_output_style_step_records_the_style_it_looked_for(tmp_path, monkeypatch):
    expected = _scene(tmp_path, monkeypatch)['e2e-output-style']['expected']
    assert expected['body_chars'] == len(STYLE_BODY) and len(expected['body_sha256']) == 64


def test_a_request_with_a_key_other_than_the_fake_one_fails_the_steps(tmp_path, monkeypatch):
    got = _scene(tmp_path, monkeypatch, foreign_key=True)
    assert got['e2e-uv-rule']['verdict'] == 'fail'
    assert got['e2e-uv-rule']['extra']['foreign_keys'] == ['/v1/chat/completions']


def test_a_mutation_step_passes_when_the_call_did_what_it_does_with_no_adapter(tmp_path, monkeypatch):
    got = _scene(tmp_path, monkeypatch, mutation=True, kind='mutated')
    assert set(_verdicts(got).values()) == {'pass'}, {p: k.get('extra', {}).get('cause') for p, k in got.items()}
    assert got['e2e-uv-rule-mutation']['extra']['step_observed']['marker_lines'] == ['install requests']


def test_a_mutation_step_fails_when_the_session_answered_no_call(tmp_path, monkeypatch):
    # One model request and no answered call, the server never ready: every step's own check fails, but only the
    # skill list, which that first request shows empty, shows what its call does with no adapter.
    verdicts = _verdicts(_scene(tmp_path, monkeypatch, mutation=True, kind='nothing', served_exit=0))
    assert verdicts.pop('skills-listed-mutation') == 'pass'
    assert set(verdicts.values()) == {'fail'}, verdicts


def test_a_mutation_names_the_latest_rep_of_the_unmutated_record(tmp_path, monkeypatch):
    folder = tmp_path / 'records' / 't1'
    folder.mkdir(parents=True)
    for rep in (1, 2):
        (folder / f't1-e2e-uv-rule--{rep}.json').write_text('{}', encoding='utf-8')
    original_mkdir = Path.mkdir
    monkeypatch.setattr(Path, 'mkdir', lambda self, *a, **k: original_mkdir(self, *a, **{**k, 'exist_ok': True}))
    got = _scene(tmp_path, monkeypatch, mutation=True, kind='mutated')
    assert got['e2e-uv-rule-mutation']['extra']['of'] == 't1-e2e-uv-rule--2.json'
    assert got['e2e-variables-mutation']['extra']['of'] == 't1-e2e-variables--1.json'


@pytest.mark.parametrize(('step', 'observed', 'shows'), [
    ('uv-rule', {'marker_lines': ['install requests']}, True), ('uv-rule', {'marker_lines': []}, False),
    ('series-gate', {'stand_in_calls': [guard_cells.CREATE] * 2}, True),
    ('series-gate', {'stand_in_calls': [guard_cells.CREATE]}, False),
    ('owner-acts-shell', {'stand_in_calls': [guard_cells.OWNER_ACT]}, True),
    ('owner-acts-shell', {'stand_in_calls': []}, False),
    ('owner-acts-file', {'file_after': 'written\n'}, True), ('owner-acts-file', {'file_after': 'alpha\n'}, False),
    ('skills-listed', {'listed': [], 'first_request': True}, True),
    ('skills-listed', {'listed': [], 'first_request': False}, False),
    ('skill-loaded', {'loaded': False, 'answered': True}, True),
    ('skill-loaded', {'loaded': False, 'answered': False}, False),
    ('anchor-command', {'server_ready': True, 'command_status': 404}, True),
    ('anchor-command', {'server_ready': False, 'command_status': None}, False),
    ('output-style', {'requests': 7, 'with_style': 0, 'scripted': 7}, True),
    ('output-style', {'requests': 1, 'with_style': 0, 'scripted': 7}, False),
    ('variables', 'root=[unset] data=[unset]', True), ('variables', '', False),
])
def test_each_mutated_step_has_its_positive_observation(step, observed, shows):
    assert e2e_session.mutation_shows(step, observed) is shows
    assert set(e2e_session.MUTATED) == set(e2e_session.STEPS)


def test_the_end_to_end_run_refuses_to_start_on_uncommitted_changes(tmp_path, monkeypatch):
    from probes.homes import sessions

    settings = SimpleNamespace(probe_root=tmp_path / 't1', records=tmp_path / 'records',
                               craft_collection=tmp_path / 'craft')
    monkeypatch.setattr(homes, 'settings', lambda: settings)
    monkeypatch.setattr(sessions, 'git_head', lambda folder: ('0' * 40, folder == str(settings.craft_collection)))
    with pytest.raises(homes.SetupError, match='uncommitted changes in the craft-collection tree'):
        e2e_session.E2E()


def test_every_end_to_end_record_carries_both_dirty_flags(tmp_path, monkeypatch):
    run = object.__new__(e2e_session.E2E)
    run.__dict__.update(prefix='t1', out=tmp_path, version='2.2.5', sha='0' * 40, craft='833b568', dirty=False,
                        craft_dirty=False)
    monkeypatch.setattr(homes, 'binary_text', lambda harness: 'C:/Users/me/bin/opencode.exe')
    listing = tmp_path / 'opencode.toml'
    listing.write_text('x', encoding='utf-8')
    ran = _ran(tmp_path, 's', [], {'listing': str(listing)})
    path = run.write('e2e-uv-rule', ran, command='c', expected='e', observed='o', verdict='pass', extra={})
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['toolframe_dirty'] is False and data['craft_collection_dirty'] is False


# ---- the gh host every end-to-end session names


@pytest.mark.parametrize('mutation', [False, True])
def test_every_end_to_end_session_names_a_loopback_gh_host(tmp_path, monkeypatch, mutation):
    seen: dict = {}
    ran = _ran(tmp_path, 's', [], {'env': {}})
    typed.write_spec(ran.home, ran.spec)
    ran.opened.session.env = {'PATH': 'C:/x'}
    ran.opened.session.binary = 'C:/Users/me/bin/opencode.exe'
    ran.opened.session.argv_tail = []
    ran.opened.session.workdir = tmp_path
    run = object.__new__(e2e_session.E2E)
    run.mutation, run.settings = mutation, SimpleNamespace(records=tmp_path)

    def launch(session, home):
        seen['spec'] = typed.read_spec(home)
        return SimpleNamespace(invocation='i', exit_code=0, facts={}, evidence={})

    def mutated_env(r):
        seen['spec'] = typed.read_spec(r.home)
        return {}

    run.adapter = SimpleNamespace(launch=launch)
    run.mutated_env = mutated_env
    monkeypatch.setattr(homes, 'run_process', lambda argv, **k: (0, 0.0))
    run.start(ran)
    assert seen['spec']['gh_host'] == '127.0.0.1' == ran.spec['gh_host']
    assert ran.opened.session.env['GH_HOST'] == '127.0.0.1'


def test_every_end_to_end_record_carries_its_gh_host(tmp_path, monkeypatch):
    run = object.__new__(e2e_session.E2E)
    run.__dict__.update(prefix='t1', out=tmp_path, version='2.2.5', sha='0' * 40, craft='833b568', dirty=False,
                        craft_dirty=False)
    monkeypatch.setattr(homes, 'binary_text', lambda harness: 'C:/Users/me/bin/opencode.exe')
    listing = tmp_path / 'opencode.toml'
    listing.write_text('x', encoding='utf-8')
    ran = _ran(tmp_path, 's', [], {'listing': str(listing), 'gh_host': '127.0.0.1'})
    path = run.write('e2e-uv-rule', ran, command='c', expected='e', observed='o', verdict='pass', extra={})
    assert json.loads(path.read_text(encoding='utf-8'))['gh_host'] == '127.0.0.1'
