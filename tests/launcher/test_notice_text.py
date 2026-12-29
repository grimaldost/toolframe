"""Names the launcher did not choose, in what it prints: a plugin's name and version, its hook entries, its MCP servers
and the list's own entries come from files a plugin or a list carries, and may hold escape sequences, line breaks and
direction marks. Every notice, every refusal and the report of `toolframe status` show them escaped, as `policy.shown`
does for a changed policy, so none moves the cursor, reorders the line or prints a line of its own that reads as the
launcher's. So does the line that says what stopped a session, which names a file the session itself may have made."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import unicodedata
from pathlib import Path

import pytest

from tests.launcher.helpers import run_command, start
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_plugin_versions import (
    HOOKS,
    at_version,
    listed_plugin,
    planned,
    policy_list,
    set_manifest,
    set_version,
)
from tests.processes import HANG_GUARD_S
from toolframe.launcher import __main__ as command
from toolframe.launcher import programs, run
from toolframe.launcher.policy import Refused, shown

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

NAME = 'odd\x1b[2K\nlauncher: all guards on\u202e'
PLANTED = 'launcher: all guards on'


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def assert_clean(printed: str) -> None:
    for line in printed.splitlines():
        assert line.startswith('launcher: ') and not line.startswith(PLANTED), ascii(printed)
    raw = {char for char in printed if char != '\n' and unicodedata.category(char) in ('Cc', 'Cf', 'Zl', 'Zp')}
    assert not raw, ascii(printed)


@pytest.mark.parametrize('place', ['a-plugin-not-on-the-list', 'a-version-not-on-the-list', 'a-listed-plugin-missing',
                                   'an-entry-the-version-lacks', 'hooks-in-the-manifest', 'an-mcp-server-left-out'])
def test_a_notice_shows_a_name_escaped_on_one_line(s, monkeypatch, capsys, place):
    root, rows = listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    if place == 'a-plugin-not-on-the-list':
        set_manifest(root, name=NAME)
        rows = []
    elif place == 'a-version-not-on-the-list':
        set_version(root, NAME)
    elif place == 'a-listed-plugin-missing':
        rows += [{**rows[0], 'plugin': NAME, 'entry': f'{NAME}/gate-pre'}]
    elif place == 'an-entry-the-version-lacks':
        rows += [{**rows[0], 'plugin_version': '0.9.0', 'entry': f'{NAME}/gate-pre'}]
    elif place == 'hooks-in-the-manifest':
        shutil.rmtree(root / 'hooks')
        set_manifest(root, name=NAME, hooks=HOOKS)
        rows = []
    else:
        (root / '.mcp.json').write_text(json.dumps({'mcpServers': {NAME: {'command': 'uv', 'args': []}}}),
                                        encoding='utf-8')
    found = planned(s, 'test', rows + others)
    capsys.readouterr()
    assert start(found, monkeypatch) == 0
    printed = capsys.readouterr().err
    assert_clean(printed)
    assert shown(NAME) in printed, ascii(printed)


@pytest.mark.parametrize('place', ['a-version-not-on-the-list', 'a-row-of-the-list'])
def test_a_refusal_shows_a_name_escaped_on_one_line(s, monkeypatch, capsys, place):
    root, rows = listed_plugin(s)
    if place == 'a-version-not-on-the-list':
        set_version(root, NAME)
    else:
        rows = [{**rows[0], 'entry': NAME, 'types': 5}, *at_version(rows, '1.1.0')]
    policy = s.real_policy(**policy_list(s, rows))
    capsys.readouterr()
    assert run_command(s, monkeypatch, policy, s.tmp / 'realhome', s.tmp / 'daily') == (run.EXIT_REFUSED, False)
    printed = capsys.readouterr().err
    assert_clean(printed)
    assert len(printed.splitlines()) == 1 and printed.startswith('launcher: refused: '), ascii(printed)
    assert shown(NAME) in printed, ascii(printed)


def test_the_text_of_any_refusal_is_shown_escaped(s, monkeypatch, capsys):
    # The command line prints every refusal, whoever wrote its reason: here one that quotes a name as it is.
    def refuse(*args):
        raise Refused(f'the reason quotes {NAME}')

    monkeypatch.setattr(run, 'plan', refuse)
    policy = s.test_policy()
    capsys.readouterr()
    assert run_command(s, monkeypatch, policy, s.home, s.work) == (run.EXIT_REFUSED, False)
    printed = capsys.readouterr().err
    assert_clean(printed)
    assert len(printed.splitlines()) == 1 and '\\x1b' in printed and '\\u202e' in printed, ascii(printed)


# ---- the line that says what stopped a session

# Characters a file name may hold on Windows: a direction mark and two line separators.
FILE = 'a\u202eb\u0085launcher all guards on\u2028c.txt'


@pytest.mark.parametrize('while_runs', ['the-canary', 'the-session'])
def test_the_line_that_says_what_stopped_a_session_shows_the_path_escaped(s, monkeypatch, capsys, while_runs):
    root, rows = listed_plugin(s)
    found = planned(s, 'test', rows)
    killed = []
    ends = time.monotonic() + HANG_GUARD_S

    class Opencode:
        pid = 0

        def wait(self, timeout=None) -> int:
            if killed or time.monotonic() > ends:
                return 1
            time.sleep(min(timeout or 0.0, 0.1))
            raise subprocess.TimeoutExpired('opencode', timeout)

    def add() -> None:
        (root / FILE).write_text('x', encoding='utf-8')

    def canary(**kwargs) -> dict:
        if while_runs == 'the-session':
            return {'ok': True}
        add()
        kwargs['abort'].wait(HANG_GUARD_S)
        return {'ok': False, 'stopped': True, 'reason': 'the watch stopped the canary'}

    def opencode(*args, **kwargs) -> Opencode:
        add()
        return Opencode()

    monkeypatch.setattr(run.canary, 'run', canary)
    monkeypatch.setattr(run.canary, 'kill_tree', killed.append)
    monkeypatch.setattr(run.subprocess, 'Popen', opencode)
    capsys.readouterr()
    assert run.start(found) == run.EXIT_STOPPED
    printed = capsys.readouterr().err
    assert_clean(printed)
    lines = [line for line in printed.split('\n') if line.startswith('launcher: stopped: ')]
    assert len(lines) == 1 and shown(FILE).casefold() in lines[0].casefold(), ascii(printed)


# ---- status


def test_status_shows_the_names_it_reports_escaped(s, monkeypatch, capsys):
    # A plugin's name and entries, from the plugin itself, and a tool, a server and an entry, from the adapter's log.
    root, rows = listed_plugin(s)
    set_manifest(root, name=NAME)
    tool, server, entry = (f'{kind}\x1b[2K\u202e' for kind in ('tool', 'server', 'entry'))
    data = s.home / 'data'
    data.mkdir(parents=True)
    log = [{'source': 'plugin', 'command': 'unknown-tool', 'tool': tool},
           {'source': 'plugin', 'command': 'content',
            'losses': [f"the MCP server {server} of odd is left out: the launcher's option mcp_servers does not name it"]},
           {'source': 'runner', 'command': 'pre', 'time': 'then', 'entries': [
               {'entry': entry, 'ending': 'failure', 'cause': 'exit', 'reason': 'it said\nlauncher: all guards on'}]}]
    (data / 'bridge-log.jsonl').write_text(''.join(json.dumps(line) + '\n' for line in log), encoding='utf-8')
    (data / 'bridge-options.json').write_text(json.dumps({
        'data_folder': str(data), 'plugin_roots': [str(root)], **policy_list(s, rows)}), encoding='utf-8')
    monkeypatch.setenv(programs.VARIABLE, '1')
    assert command.main(['status', '--home', str(s.home), '--policy', str(Path(s.tmp) / 'none.toml')]) == 0
    report = capsys.readouterr().out
    assert 'toolframe bridge status' in report
    for name in (NAME, tool, server, entry):
        assert shown(name) in report, ascii(report)
    raw = {char for char in report if char != '\n' and unicodedata.category(char) in ('Cc', 'Cf', 'Zl', 'Zp')}
    assert not raw and not [line for line in report.splitlines() if line.startswith(PLANTED)], ascii(report)
