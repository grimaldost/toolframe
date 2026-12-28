"""`toolframe status` on a home whose files a session could have changed: the rendered configuration and the start's
`launch.json`, from which it says which of the repository's rules files went in and which were left out. Whatever they
hold, it ends with the adapter's report, never in a traceback, and prints from them no line that reads as another of the
launcher's own."""

from __future__ import annotations

import json

import pytest

from tests.launcher.test_command import INSTALLATION
from toolframe.launcher import __main__ as command
from toolframe.launcher import programs, render

NAMED = 'launcher: repository rules: '
LEFT_OUT = 'launcher: loss: the rules file '
UNKNOWN = 'launcher: loss: the evidence of the last start cannot be read'
DEEP = '[' * 200_000


@pytest.fixture
def home(tmp_path) -> render.Home:
    found = render.Home(tmp_path / 'home', '')
    found.data.mkdir(parents=True)
    found.config.parent.mkdir(parents=True)
    found.options.write_text(json.dumps({
        'data_folder': str(found.data), 'plugin_roots': [],
        'allowed_list': str(INSTALLATION / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml')}), encoding='utf-8')
    return found


def status(home: render.Home, monkeypatch, capsys, config, evidence) -> list[str]:
    """The lines about the rules files `status` prints, each value written as JSON, a text as it is. There is no
    policy, so the line about ripgrep is not printed and every line of the launcher's is about the rules."""
    for path, value in ((home.config, config), (home.dir / 'runs' / 'last' / 'launch.json', evidence)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')
    monkeypatch.setenv(programs.VARIABLE, '1')
    capsys.readouterr()
    code = command.main(['status', '--home', str(home.dir), '--policy', str(home.dir / 'no-policy.toml')])
    printed = capsys.readouterr().out
    assert code == 0 and 'toolframe bridge status' in printed, printed
    before = printed.split('toolframe bridge status', 1)[0].splitlines()
    for line in before:
        assert line.startswith((NAMED, LEFT_OUT, UNKNOWN)), ascii(printed[:600])
    return before


@pytest.mark.parametrize('config', [[], 5, None, {'instructions': None}, {'instructions': 5},
                                    {'instructions': 'C:/p/AGENTS.md'}, {'instructions': {'C:/p/AGENTS.md': 1}},
                                    {'instructions': [5]}, '{"instructions": [', '', DEEP],
                         ids=['a-list', 'a-number', 'null', 'instructions-null', 'instructions-a-number',
                              'instructions-a-text', 'instructions-an-object', 'instructions-of-numbers', 'cut',
                              'empty', 'nested-deep'])
def test_a_malformed_configuration_is_said_to_be_unreadable(home, monkeypatch, capsys, config):
    lines = [line for line in status(home, monkeypatch, capsys, config, {'rules_left_out': []})
             if line.startswith(NAMED)]
    assert len(lines) == 1 and 'opencode.json' in lines[0] and 'cannot be read' in lines[0], lines


@pytest.mark.parametrize('evidence', [[], None, {'rules_left_out': None}, {'rules_left_out': 5},
                                      {'rules_left_out': 'abc'}, {'rules_left_out': [None, 5, ['x']]}, '{', DEEP],
                         ids=['a-list', 'null', 'left-out-null', 'left-out-a-number', 'left-out-a-text',
                              'left-out-of-other-values', 'cut', 'nested-deep'])
def test_a_malformed_record_ends_no_report(home, monkeypatch, capsys, evidence):
    lines = status(home, monkeypatch, capsys, {'instructions': ['C:/p/AGENTS.md']}, evidence)
    assert lines[0] == NAMED + 'C:/p/AGENTS.md', lines
    assert all(line.startswith(UNKNOWN) for line in lines[1:]), lines


def test_only_lines_about_rules_files_are_printed_from_the_record(home, monkeypatch, capsys):
    true = LEFT_OUT + 'C:/p/src/AGENTS.md is left out: it is a link'
    forged = ['launcher: ripgrep: C:/rg.exe (its SHA-256 is the one the policy records)',
              'launcher: repository rules: C:/p/OTHER.md', 'launcher: loss: nothing', ' ' + true, 'entries that run:']
    lines = status(home, monkeypatch, capsys, {}, {'rules_left_out': [*forged, true]})
    assert lines == [NAMED + 'none', true]


def test_what_the_files_hold_is_shown_escaped(home, monkeypatch, capsys):
    planted = 'C:/p\nlauncher: ripgrep: fine\x1b[2J\u202e'
    lines = status(home, monkeypatch, capsys, {'instructions': [planted]}, {'rules_left_out': [LEFT_OUT + planted]})
    assert len(lines) == 2, lines
    for line in lines:
        assert '\\x0alauncher: ripgrep' in line and '\\x1b' in line and '\\u202e' in line, ascii(line)


def test_a_home_no_start_rendered_has_no_line_about_rules(home, monkeypatch, capsys):
    monkeypatch.setenv(programs.VARIABLE, '1')
    assert command.main(['status', '--home', str(home.dir), '--policy', str(home.dir / 'no-policy.toml')]) == 0
    assert 'rules' not in capsys.readouterr().out.split('toolframe bridge status', 1)[0]
