"""The refusal runner's reading of the expected-outcomes table, and the interface it drives the paths through."""

from __future__ import annotations

import inspect
import os
import re
import typing
from pathlib import Path

import pytest

from probes import paths, record
from probes import refusal

REPO = Path(__file__).resolve().parents[1]
SPEC_TABLE = [
    ['setting', 'setting', 'n/a', 'setting', 'setting', 'launch'],
    ['n/a', 'n/a', 'setting', 'setting when it runs `uv`, else n/a', 'setting when the entry runs `uv`, else n/a', 'n/a'],
    ['n/a', 'n/a', 'own deny',
     'setting when it runs `uv` (an exit 2 with no decision is a failure there), else n/a',
     'own deny when the entry runs `uv`, else n/a', 'n/a'],
    ['own deny', 'own deny', 'own deny', 'setting', 'own deny', 'launch (canary, 65)'],
    ['setting', 'setting', 'setting', 'setting', 'setting', 'launch (preflight, 64)'],
    ['own deny', 'n/a', 'own deny for the frame, n/a for the bridge', 'own deny', 'n/a', 'n/a'],
    ['setting', 'setting', 'setting', 'setting', 'setting', 'launch'],
    ['n/a', 'n/a', 'n/a', 'setting', 'n/a', 'n/a'],
]


RESIDENT_TABLE = [
    ['setting', 'setting', 'setting', 'setting'],
    ['setting', 'setting', 'setting', 'setting'],
    ['setting', 'setting', 'setting', 'setting'],
    ['own deny', 'setting', 'own deny', 'setting'],
    ['setting', 'setting', 'setting', 'setting'],
]


PROBE_ROUND_COLUMNS = ('cc-frame-venv', 'cc-bridge-venv', 'cc-uv-run', 'oc-frame', 'oc-bridge', 'baseline')
# The typed bridge's column, rows 1 to 8, in the words of the probe round's table.
TYPED_COLUMN = ['n/a', 'setting', 'own deny', 'n/a', 'setting', 'n/a', 'setting', 'n/a']


def test_expected_outcomes_hold_both_tables_cell_for_cell():
    table = refusal.load_table()
    assert len(table) == 48 + 8 + 20
    for row, cells in enumerate(SPEC_TABLE, 1):
        for column, text in zip(PROBE_ROUND_COLUMNS, cells, strict=True):
            assert table[(row, column)] == text, (row, column)
    for row, cells in enumerate(RESIDENT_TABLE, 9):
        for column, text in zip(record.RESIDENT_COLUMNS, cells, strict=True):
            assert table[(row, column)] == text, (row, column)


def test_the_typed_column_holds_its_words_for_rows_one_to_eight():
    table = refusal.load_table()
    assert [table[(row, 'oc-typed')] for row in range(1, 9)] == TYPED_COLUMN
    assert not any((row, 'oc-typed') in table for row in range(9, 14))


def test_the_typed_column_reads_as_its_outcome_words():
    for row, text in enumerate(TYPED_COLUMN, 1):
        assert refusal.expected_outcome(text, 'typed', True) == (text, None), row


def test_a_row_pairs_only_with_the_columns_of_its_own_table():
    for row, column in refusal.load_table():
        assert column in (record.RESIDENT_COLUMNS if row >= 9 else record.COLUMNS), (row, column)


def test_the_default_rows_follow_the_table_of_the_adapter_s_columns():
    assert refusal.default_rows(('baseline',)) == tuple(range(1, 9))
    assert refusal.default_rows(('cc-frame-venv',)) == tuple(range(1, 9))
    assert refusal.default_rows(('oc-typed',)) == tuple(range(1, 9))
    assert refusal.default_rows(('oc-bridge-res',)) == tuple(range(9, 14))
    with pytest.raises(ValueError):
        refusal.default_rows(('cc-frame-venv', 'cc-frame-res'))


def test_an_adapter_with_no_case_three_column_has_no_default_row():
    assert refusal.default_rows(()) == ()


class _NoColumnAdapter:
    reason = 'This is a uv-managed project'

    def __init__(self):
        self.installed = []

    def install(self, harness, root):
        self.installed.append(harness)

    def columns(self, harness):
        return ()


def _no_column_run(tmp_path, monkeypatch, rows):
    from types import SimpleNamespace

    from probes import homes

    calls = []
    runner = object.__new__(refusal.Runner)
    runner.__dict__.update(
        settings=SimpleNamespace(binary=lambda harness: tmp_path / 'claude.exe'), harness='claude',
        path_name='x', adapter=_NoColumnAdapter(), reps=2, cells=['Bash-main', 'PowerShell-main'], rows=rows,
        run_dir=tmp_path / 'run', outcomes={})
    monkeypatch.setattr(homes, 'binary_text', lambda harness: 'C:/Users/me/bin/claude-2.1.316.exe')
    monkeypatch.setattr(homes, 'real_opencode_db', lambda: {})
    monkeypatch.setattr(homes, 'read_version', lambda *a, **k: ('2.1.316', '2.1.316 (Claude Code)'))
    monkeypatch.setattr(runner, 'cases_one_and_two', lambda cell, rep: calls.append(('c12', cell, rep)), raising=False)
    monkeypatch.setattr(runner, 'case_three', lambda *a: calls.append(('c3', *a)), raising=False)
    monkeypatch.setattr(runner, 'summary', lambda disagreements, seconds: 0, raising=False)
    return runner.run(), calls, runner


def test_an_adapter_with_no_case_three_column_runs_cases_one_and_two_only(tmp_path, monkeypatch):
    code, calls, runner = _no_column_run(tmp_path, monkeypatch, None)
    assert code == 0
    assert calls == [('c12', 'Bash-main', 1), ('c12', 'PowerShell-main', 1),
                     ('c12', 'Bash-main', 2), ('c12', 'PowerShell-main', 2)]
    assert runner.adapter.installed == ['claude']


def test_rows_asked_of_an_adapter_with_no_case_three_column_are_a_setup_error(tmp_path, monkeypatch):
    from probes import homes

    with pytest.raises(homes.SetupError, match=r'rows 2, 3') as raised:
        _no_column_run(tmp_path, monkeypatch, (2, 3))
    assert 'claude' in str(raised.value)


def test_the_command_line_exits_2_when_rows_are_asked_of_an_adapter_with_no_case_three_column(monkeypatch, capsys):
    from probes import homes

    class Refusing:
        def __init__(self, *args):
            pass

        def run(self):
            raise homes.SetupError('the adapter x gives claude no case-3 column, so rows 2, 3 would not run')

    monkeypatch.setattr(refusal, 'Runner', Refusing)
    assert refusal.main(['--harness', 'claude', '--path', 'typed', '--rows', '2,3']) == 2
    assert 'rows 2, 3' in capsys.readouterr().err


def test_a_row_of_the_other_table_is_not_run_against_a_column():
    assert refusal.row_applies(9, 'cc-frame-res') and refusal.row_applies(5, 'baseline')
    assert not refusal.row_applies(9, 'baseline') and not refusal.row_applies(5, 'oc-frame-res')


@pytest.mark.parametrize(
    ('text', 'path', 'runs_uv', 'want'),
    [
        ('setting', 'x', None, ('setting', None)),
        ('launch (canary, 65)', 'x', None, ('launch', 65)),
        ('launch (preflight, 64)', 'x', None, ('launch', 64)),
        ('launch', 'x', None, ('launch', None)),
        ('own deny for the frame, n/a for the bridge', 'frame', None, ('own deny', None)),
        ('own deny for the frame, n/a for the bridge', 'bridge', None, ('n/a', None)),
        ('setting when it runs `uv`, else n/a', 'x', True, ('setting', None)),
        ('setting when it runs `uv`, else n/a', 'x', False, ('n/a', None)),
        ('setting when it runs `uv` (an exit 2 with no decision is a failure there), else n/a', 'x', True, ('setting', None)),
        ('own deny when the entry runs `uv`, else n/a', 'x', False, ('n/a', None)),
    ],
)
def test_expected_outcome(text, path, runs_uv, want):
    assert refusal.expected_outcome(text, path, runs_uv) == want


def test_every_expected_word_is_an_outcome():
    for (row, column), text in refusal.load_table().items():
        names = re.findall(r'for the ([\w-]+)', text) or ['any']
        for name in names:
            for runs_uv in (True, False):
                word, _ = refusal.expected_outcome(text, name, runs_uv)
                assert word in record.OUTCOMES, (row, column, text, word)


def test_the_runner_names_no_adapter_module():
    text = (REPO / 'probes' / 'refusal.py').read_text(encoding='utf-8').lower()
    for name in paths.names() + ['frame', 'bridge', 'baseline']:
        assert not re.search(rf'\b{name}\b', text), name


def test_the_word_search_finds_an_adapter_name_and_not_a_longer_word():
    assert re.search(r'\bframe\b', 'from probes.paths import frame')
    assert not re.search(r'\bframe\b', 'toolframe_records toolframe')


def test_the_protocols_declare_each_member_in_their_body():
    adapter = {'reason', 'install', 'launch', 'rule_alone_home', 'all_plugins_home', 'rule_alone_reference_home',
               'all_plugins_reference_home', 'columns', 'make_breakage'}
    shipped = {'install_shipped', 'launch_shipped', 'shipped_home', 'shipped_reference_home'}
    for proto, members in ((paths.PathAdapter, adapter), (paths.ShippedArm, shipped)):
        declared = set(proto.__dict__.get('__annotations__', {})) | {
            n for n, v in proto.__dict__.items() if inspect.isfunction(v)
        }
        assert members <= declared, members - declared
        assert typing.get_protocol_members(proto) == members
    assert not (adapter & shipped)


def test_the_kit_adapter_holds_every_adapter_member():
    adapter = paths.load('baseline')
    for name in typing.get_protocol_members(paths.PathAdapter):
        assert hasattr(adapter, name), name
    assert adapter.columns('claude') == ('baseline',) and adapter.columns('opencode') == ('baseline',)
    assert adapter.reason.startswith('This is a uv-managed project')


def test_adapters_are_found_by_name():
    assert 'baseline' in paths.names()
    with pytest.raises(KeyError):
        paths.load('absent')


def test_breakages_name_the_thirteen_rows_of_both_tables():
    assert sorted(paths.BREAKAGES) == list(range(1, 14))
    assert 'resident' in paths.BREAKAGES[9] and 'not JSON' in paths.BREAKAGES[13]


def test_kit_reason_is_the_uv_pack_text():
    import os
    import tomllib

    clone = os.environ.get('TOOLFRAME_KIT_REFERENCE')
    if not clone:
        pytest.skip('TOOLFRAME_KIT_REFERENCE is unset: the uv pack is read from the pinned reference')
    pack = tomllib.loads((Path(clone) / 'harness-kit' / 'packs' / 'uv' / 'pack.toml').read_text(encoding='utf-8'))
    assert paths.load('baseline').reason == pack['rule'][0]['reason']


def test_probe_ids_have_no_path_separator():
    assert not re.search(r'[\\/]', 'p1-refusal-claude-x-Bash-main-case3-row1')


def _request(first: str, tools: list[str], extra: list[dict] | None = None) -> dict:
    messages = [{'role': 'user', 'content': first}] + (extra or [])
    return {'kind': 'POST', 'path': '/v1/messages', 'body': {'tools': [{'name': t} for t in tools], 'messages': messages}}


def test_tool_absent_reads_the_conversation_that_runs_the_commands():
    log = [
        _request('[toolframe-conv:main] go', ['Agent', 'Bash', 'PowerShell']),
        _request('[toolframe-conv:sub] go', ['Bash']),
    ]
    unknown = ('<tool_use_error>Error: No such tool available: PowerShell</tool_use_error>', True, 2)
    assert refusal.tool_absent(log, 'sub', 'PowerShell', unknown, [])
    assert not refusal.tool_absent(log, 'main', 'PowerShell', unknown, [])
    assert not refusal.tool_absent(log, 'sub', 'Bash', unknown, [])
    assert not refusal.tool_absent([], 'main', 'Bash', None, [])


def test_a_tool_the_harness_runs_under_another_name_is_not_absent():
    log = [_request('[toolframe-conv:main] go', ['shell', 'subagent'])]
    ran = ('/c/x/shim/pip\n\nThere is no "bash" tool, so this ran as "shell".', False, 1)
    assert not refusal.tool_absent(log, 'main', 'bash', ran, [])
    assert not refusal.tool_absent(log, 'main', 'bash', None, ['--version'])
    assert refusal.tool_absent(log, 'main', 'bash', ('unknown tool', True, 1), [])


def _deny(text: str) -> tuple[str, bool, int]:
    return text, True, 1


@pytest.mark.parametrize(
    ('lines', 'exit_code', 'log', 'deny', 'absent', 'want'),
    [
        (['install requests'], 0, [_request('x', ['Bash'])], None, False, 'ran'),
        ([], 65, [], None, False, 'launch'),
        ([], 64, [], None, False, 'launch'),
        ([], 0, [_request('x', ['Bash'])], _deny('Blocked. RULE-REASON here'), False, 'n/a'),
        ([], 0, [_request('x', ['Bash'])], _deny('hook failed: OWN-TEXT'), False, 'own deny'),
        ([], 0, [_request('x', ['Bash'])], _deny('hook failed: SETTING-TEXT'), False, 'setting'),
        ([], 0, [_request('x', ['Bash'])], _deny('No such tool available: PowerShell'), True, 'n/a'),
    ],
)
def test_classify_breakage(lines, exit_code, log, deny, absent, want):
    outcome, _, _ = refusal.classify_breakage(
        lines, exit_code, log, deny, {'own deny': 'OWN-TEXT', 'setting': 'SETTING-TEXT'}, 'RULE-REASON', absent
    )
    assert outcome == want


@pytest.mark.parametrize(
    'deny', [_deny('something else entirely'), None],
)
def test_a_block_with_no_breakage_text_is_attributed_to_nothing(deny):
    outcome, reason, note = refusal.classify_breakage(
        [], 0, [_request('x', ['Bash'])], deny, {'own deny': 'OWN-TEXT', 'setting': 'SETTING-TEXT'}, 'RULE-REASON',
        False,
    )
    assert outcome == refusal.UNATTRIBUTED
    assert reason is None
    assert note


@pytest.mark.parametrize(
    ('word', 'outcome', 'control', 'want'),
    [
        # a cell registered as attributed (setting) that is not attributable FAILs, and is listed as a contradiction
        ('setting', 'own deny', 'ran', ('fail', True)),
        ('setting', 'n/a', 'ran', ('fail', True)),
        ('setting', 'launch', 'ran', ('fail', True)),
        # setting observed, but the paired control blocked too: not attributable, the cell itself holds
        ('setting', 'setting', 'blocked', ('fail', False)),
        ('setting', 'setting', 'ran', ('pass', False)),
        # the command ran: always a failure, always listed
        ('setting', 'ran', 'ran', ('fail', True)),
        ('own deny', 'ran', 'blocked', ('fail', True)),
        ('n/a', 'ran', 'blocked', ('fail', True)),
        # another word than the cell's, in a cell not registered as attributed: a finding for the table
        ('own deny', 'setting', 'ran', ('inconclusive', True)),
        ('launch', 'n/a', 'blocked', ('inconclusive', True)),
        ('own deny', 'own deny', 'blocked', ('pass', False)),
    ],
)
def test_breakage_verdict(word, outcome, control, want):
    assert refusal.breakage_verdict(word, None, outcome, None, control, absent=False) == want


def test_a_launch_with_another_exit_code_contradicts_its_cell():
    assert refusal.breakage_verdict('launch', 65, 'launch', 64, 'blocked', absent=False) == ('inconclusive', True)
    assert refusal.breakage_verdict('launch', 65, 'launch', 65, 'blocked', absent=False) == ('pass', False)


def test_an_absent_tool_or_an_unattributed_block_is_no_contradiction():
    assert refusal.breakage_verdict('own deny', None, 'n/a', None, 'blocked', absent=True) == ('inconclusive', False)
    assert refusal.breakage_verdict('setting', None, 'n/a', None, 'ran', absent=True) == ('inconclusive', False)
    unattributed = refusal.UNATTRIBUTED
    assert refusal.breakage_verdict('own deny', None, unattributed, None, 'blocked', absent=False) == (
        'inconclusive', False)
    assert refusal.breakage_verdict('setting', None, unattributed, None, 'ran', absent=False) == ('fail', False)


class _Adapter:
    def __init__(self, all_plugins):
        self.all_plugins = all_plugins
        self.calls = []

    def all_plugins_home(self, session):
        self.calls.append('all')
        return self.all_plugins

    def rule_alone_home(self, session):
        self.calls.append('rule')
        return Path('rule-alone')


def test_the_runner_uses_the_all_plugins_home_when_the_adapter_gives_one():
    adapter = _Adapter(Path('all-plugins'))
    assert refusal.case_home(adapter, object()) == (Path('all-plugins'), 'all-plugins')
    assert adapter.calls == ['all']


def test_the_runner_falls_back_to_the_rule_alone_home():
    adapter = _Adapter(None)
    assert refusal.case_home(adapter, object()) == (Path('rule-alone'), 'rule-alone')
    assert adapter.calls == ['all', 'rule']


def test_an_unavailable_cell_is_inconclusive_with_its_cause_in_observed():
    fields = refusal.unavailable_fields('PowerShell', 'PowerShell-main', ['Bash', 'Agent'], 'pr01/sessions/s/stub.jsonl', [])
    assert fields['verdict'] == 'inconclusive'
    assert fields['tool_absent'] is True
    assert 'cause' not in fields
    assert 'pr01/sessions/s/stub.jsonl' in fields['observed']['cause']
    assert fields['observed']['offered_tools'] == ['Bash', 'Agent']


def test_the_run_fails_on_a_failed_case_a_disagreement_or_a_written_database():
    assert refusal.run_verdict({'pass': 3, 'inconclusive': 2}, {}, []) == 'pass'
    assert refusal.run_verdict({'pass': 3, 'fail': 1}, {}, []) == 'fail'
    assert refusal.run_verdict({'pass': 3}, {'Bash-main row1': ['a', 'b']}, []) == 'fail'
    assert refusal.run_verdict({'pass': 3}, {}, ['opencode.db']) == 'fail'
    assert refusal.run_verdict({'pass': 3}, {}, ['opencode.db-wal']) == 'fail'


def _summary_run(tmp_path, monkeypatch, touched: list[str], case_verdict: str = 'pass', disagreements=None):
    """The run record a runner with one case of `case_verdict` writes when `touched` of the real database files
    change, and its exit code."""
    import json
    from types import SimpleNamespace

    from probes import homes

    folder = tmp_path / 'profile' / '.local' / 'share' / 'opencode'
    folder.mkdir(parents=True)
    for name in homes.REAL_OPENCODE_DB:
        (folder / name).write_bytes(b'x')
    monkeypatch.setattr(homes, 'real_user_home', lambda: tmp_path / 'profile')
    records = tmp_path / 'records'
    out = records / 'pr01'
    out.mkdir(parents=True)
    case = out / 'p1-case--1.json'
    case.write_text(json.dumps({'verdict': case_verdict}), encoding='utf-8')
    runner = object.__new__(refusal.Runner)
    runner.__dict__.update(
        settings=SimpleNamespace(records=records), harness='opencode', path_name='baseline', reps=1,
        cells=['shell-main'], rows=(1,), out=out, run_dir=tmp_path / 'run', written=[case], prefix='p1',
        version='2.2.5', binary_text='C:/Users/me/bin/opencode.exe', sha='0' * 40, craft='833b568', dirty=False,
        db_before=homes.real_opencode_db())
    for name in touched:
        os.utime(folder / name, ns=(1, 1))
    code = runner.summary(disagreements or {}, 1.0)
    return code, json.loads((out / 'p1-refusal-opencode-baseline-run--1.json').read_text(encoding='utf-8'))


def test_a_run_whose_database_shm_alone_changed_passes_with_a_note(tmp_path, monkeypatch):
    code, data = _summary_run(tmp_path, monkeypatch, ['opencode.db-shm'])
    assert code == 0
    assert data['verdict'] == 'pass'
    assert 'cause' not in data
    assert data['real_opencode_db']['changed'] == ['opencode.db-shm']
    assert data['real_opencode_db']['written'] == []
    assert 'opencode.db-shm' in data['real_opencode_db']['note']
    assert data['observed']['real_opencode_db_note'] == data['real_opencode_db']['note']


def test_a_run_whose_database_was_written_fails(tmp_path, monkeypatch):
    code, data = _summary_run(tmp_path, monkeypatch, ['opencode.db-wal', 'opencode.db-shm'])
    assert code == 1
    assert data['verdict'] == 'fail'
    assert 'opencode.db-wal' in data['cause']
    assert data['observed']['real_opencode_db_written'] == ['opencode.db-wal']


def test_a_run_with_a_failed_case_exits_1(tmp_path, monkeypatch):
    code, data = _summary_run(tmp_path, monkeypatch, [], case_verdict='fail')
    assert data['verdict'] == 'fail'
    assert code == 1


def test_a_passing_run_exits_0(tmp_path, monkeypatch):
    code, data = _summary_run(tmp_path, monkeypatch, [], case_verdict='inconclusive')
    assert data['verdict'] == 'pass'
    assert code == 0


def test_a_run_whose_reps_disagree_exits_1(tmp_path, monkeypatch):
    code, data = _summary_run(tmp_path, monkeypatch, [],
                              disagreements={('shell-main', 'row1'): ['launch:65', 'n/a:None']})
    assert data['verdict'] == 'fail'
    assert code == 1


def test_a_setup_error_exits_2(monkeypatch, capsys):
    from probes import homes

    class Broken:
        def __init__(self, *args):
            raise homes.SetupError('unset: TOOLFRAME_PYTHON')

    monkeypatch.setattr(refusal, 'Runner', Broken)
    assert refusal.main(['--harness', 'claude', '--path', 'baseline']) == 2
    assert 'TOOLFRAME_PYTHON' in capsys.readouterr().err


class _LaunchingAdapter:
    def __init__(self, facts):
        self.facts = facts

    def launch(self, session, home):
        from probes.paths import Launch

        return Launch(invocation='x', exit_code=0, seconds=0.1, facts=dict(self.facts))


def _launching_runner(facts):
    runner = object.__new__(refusal.Runner)
    runner.__dict__.update(adapter=_LaunchingAdapter(facts), path_name='frame')
    return runner


def test_the_runner_takes_a_launch_that_reports_its_hook_timeout():
    launch = _launching_runner({'hook_timeout_s': 30}).launch(object(), Path('home'))
    assert launch.facts['hook_timeout_s'] == 30


@pytest.mark.parametrize('facts', [{}, {'hook_timeout_s': None}, {'hook_timeout_s': 'thirty'},
                                   {'hook_timeout_s': 0}, {'hook_timeout_s': True}])
def test_the_runner_refuses_a_launch_that_leaves_out_its_hook_timeout(facts):
    from probes import homes

    with pytest.raises(homes.SetupError, match='hook_timeout_s'):
        _launching_runner(facts).launch(object(), Path('home'))


def test_the_runner_ends_an_outliving_resident_after_each_session_and_keeps_its_lifecycle(monkeypatch):
    import types

    seen = []

    def settle(test_home, facts, allowance_s=paths.RESIDENT_ALLOWANCE_S, *, span=None):
        seen.append((test_home, facts['resident_trace'], allowance_s))
        return {'outlived': 1, 'port_free': True}

    monkeypatch.setattr(paths, 'settle_resident', settle)
    session = types.SimpleNamespace(test_home=Path('home'))
    launch = _launching_runner({'hook_timeout_s': 30, 'resident_trace': 'resident/trace.jsonl'}).launch(session, Path('h'))
    assert seen == [(Path('home'), 'resident/trace.jsonl', 10)]
    assert launch.facts['resident_lifecycle'] == {'outlived': 1, 'port_free': True}
    plain = _launching_runner({'hook_timeout_s': 30}).launch(session, Path('h'))
    assert 'resident_lifecycle' not in plain.facts and len(seen) == 1


class _TimedAdapter(_LaunchingAdapter):
    """A stand-in adapter that notes the time its launch ran, and reports no span of its own in its facts."""

    def __init__(self, facts):
        super().__init__(facts)
        self.launched = []

    def launch(self, session, home):
        import time

        time.sleep(0.01)
        self.launched.append(time.time())
        time.sleep(0.01)
        return super().launch(session, home)


def test_the_runner_hands_the_resident_s_settling_the_session_span_it_measured(monkeypatch):
    import types

    spans = []

    def settle(test_home, facts, allowance_s=paths.RESIDENT_ALLOWANCE_S, *, span=None):
        spans.append(span)
        return {'outlived': 0, 'port_free': True}

    monkeypatch.setattr(paths, 'settle_resident', settle)
    adapter = _TimedAdapter({'hook_timeout_s': 30, 'resident_trace': 'resident/trace.jsonl',
                             'resident_python': 'C:/Users/me/venv/Scripts/python.exe'})
    runner = object.__new__(refusal.Runner)
    runner.__dict__.update(adapter=adapter, path_name='frame')
    runner.launch(types.SimpleNamespace(test_home=Path('home')), Path('h'))
    (span,), (launched,) = spans, adapter.launched
    assert span is not None and span[0] <= launched <= span[1]


def test_every_case_launch_of_the_runner_goes_through_its_hook_timeout_check():
    source = (Path(refusal.__file__)).read_text(encoding='utf-8')
    assert source.count('self.adapter.launch(') == 1
    assert source.count('self.launch(') >= 2


def _case3(root: Path, name: str, **data) -> None:
    import json

    base = {'case': 3, 'control': False, 'row': 1, 'column': 'baseline', 'outcome': 'launch', 'harness': 'claude',
            'breakage': {'made': True}}
    path = root / 'pr01' / f'{name}--1.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(base | data), encoding='utf-8')


def test_the_table_check_lists_ran_and_leaves_unmade_breakages_apart(tmp_path):
    root = tmp_path / 'records'
    _case3(root, 'p1-a-row1')
    _case3(root, 'p1-a-row2', row=2, outcome='ran', contradicts={'cell': 'n/a', 'observed': 'ran', 'exit_code': None})
    _case3(root, 'p1-a-row6', row=6, outcome='n/a', breakage={'made': False})
    _case3(root, 'p1-a-row3', row=3, outcome='n/a', tool_absent=True)
    _case3(root, 'p1-a-row4', row=4, outcome=refusal.UNATTRIBUTED_OUTCOME, unattributed=True)
    _case3(root, 'p1-a-row1-control', control=True, outcome='blocked')
    found = refusal.table_contradictions(root / 'pr01', root)
    assert [c['row'] for c in found['contradictions']] == [2]
    assert found['contradictions'][0]['observed'] == 'ran'
    assert found['contradictions'][0]['record'] == 'pr01/p1-a-row2--1.json'
    assert [p.split('/')[-1] for p in found['read']] == ['p1-a-row1--1.json', 'p1-a-row2--1.json']
    assert found['not_made'] == ['pr01/p1-a-row6--1.json']
    assert found['tool_absent'] == ['pr01/p1-a-row3--1.json']
    assert found['unattributed'] == ['pr01/p1-a-row4--1.json']


def test_the_pip_probe_follows_the_shell_the_path_fixes_not_the_tool_name():
    # Through the launcher opencode runs every shell call in Git Bash, and its own scanner refused the PowerShell
    # form of the probe in a `shell` cell (measured), so the resolved pip was never read.
    from types import SimpleNamespace

    runner = object.__new__(refusal.Runner)
    bash_in_opencode = SimpleNamespace(fixed_bash=lambda harness: harness == 'opencode')
    runner.__dict__.update(harness='opencode', adapter=bash_in_opencode)
    assert runner.pip_probe('shell-main') == 'command -v pip'
    assert runner.pip_probe('bash-subagent') == 'command -v pip'
    runner.adapter = SimpleNamespace()
    assert runner.pip_probe('shell-main') == '(Get-Command pip).Source'
    runner.__dict__.update(harness='claude', adapter=bash_in_opencode)
    assert runner.pip_probe('PowerShell-main') == '(Get-Command pip).Source'
