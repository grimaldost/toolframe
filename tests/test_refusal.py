"""The refusal runner's reading of §3's table, and the interface it drives the paths through."""

from __future__ import annotations

import inspect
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


def test_expected_outcomes_hold_the_table_cell_for_cell():
    table = refusal.load_table()
    assert len(table) == 48
    for row, cells in enumerate(SPEC_TABLE, 1):
        for column, text in zip(record.COLUMNS, cells, strict=True):
            assert table[(row, column)] == text, (row, column)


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
        assert not re.search(rf'{name}', text), name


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


def test_breakages_name_the_eight_rows():
    assert sorted(paths.BREAKAGES) == list(range(1, 9))


def test_kit_reason_is_the_uv_pack_text():
    import os
    import tomllib

    clone = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not clone:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset')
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
        ([], 0, [_request('x', ['Bash'])], _deny('No such tool available: PowerShell'), True, 'n/a'),
        ([], 0, [_request('x', ['Bash'])], _deny('something else entirely'), False, 'setting'),
    ],
)
def test_classify_breakage(lines, exit_code, log, deny, absent, want):
    outcome, _, _ = refusal.classify_breakage(
        lines, exit_code, log, deny, {'own deny': 'OWN-TEXT'}, 'RULE-REASON', absent
    )
    assert outcome == want
