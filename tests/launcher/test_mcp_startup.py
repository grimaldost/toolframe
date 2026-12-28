"""A plugin's MCP server that is slow to start, or never does. opencode gives a server 30 s to start unless its
configuration says otherwise, and a session whose server missed that limit goes on without the server's tools. A
launched session gives it 120 s, and when the session has ended, however it ended, the launcher names in the terminal
each server the policy allows that did not connect. opencode writes that a server failed only once its limit expires,
so a server with no outcome in the session's log is named too, as one that had not connected yet; and one that had
connected and could not connect again later is not said never to have connected. A run in which opencode started no
session (`--help`, `--version`) went without nothing: its part of the log holds no line of opencode's server, whose
lines carry `role=server`, and no server is named.

opencode 2.2.5 applies the `mcp.timeout` of its configuration only to the servers that configuration declares itself
(read in its binary): a server a plugin registers keeps the limit given with it, else the 30 s. So the limit is read
here in both places, the rendered configuration and what the adapter registers under the options the launcher
rendered.

What connected is read from opencode's own log, `<XDG_DATA_HOME>/opencode/log/opencode.log`: the stand-in session
writes there the lines opencode 2.2.5 writes for a server that connected and for one that did not.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.bridge.test_content_plugin import run_content
from tests.launcher.helpers import start
from tests.launcher.test_plan import GIT_BASH, Scratch, with_servers
from tests.processes import HANG_GUARD_S
from toolframe.launcher import run

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

STARTUP_MS = 120_000


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def planned(s: Scratch):
    """A start whose policy allows two servers, `one` and `one-b`, of the plugin alpha."""
    with_servers(s, alpha=['one', 'one-b'])
    return s.plan(s.test_policy(mcp_servers={'one': ['*'], 'one-b': ['*']}))


# ---- the limit


def test_the_rendered_configuration_gives_a_server_120_s_to_start(s):
    config = json.loads(planned(s).home.config.read_text(encoding='utf-8'))
    assert config.get('mcp', {}).get('timeout', {}).get('startup') == STARTUP_MS, config.get('mcp')


def test_the_servers_the_adapter_registers_carry_the_120_s(s):
    options = planned(s).config['plugins'][0]['options']
    registered = dict(run_content(s.tmp / 'content', s.roots, options=options, domains=['mcp'])['mcp'])
    assert sorted(registered) == ['one', 'one-b']
    for name, server in registered.items():
        assert (server.get('timeout') or {}).get('startup') == STARTUP_MS, (name, server)


def test_a_server_carries_no_limit_when_the_options_give_none(s):
    # A session the launcher did not start: the adapter leaves opencode's own limit alone.
    with_servers(s, alpha=['one'])
    registered = dict(run_content(s.tmp / 'content', s.roots, options={'mcp_servers': ['one']},
                                  domains=['mcp'])['mcp'])
    assert list(registered) == ['one'] and 'timeout' not in registered['one'], registered


# ---- the warning


def line(message: str, server: str, fields: str, *, ago: timedelta = timedelta()) -> str:
    """One line of opencode 2.2.5's log about an MCP server."""
    time = (datetime.now(UTC) - ago).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    level = 'INFO' if message == 'mcp connected' else 'WARN'
    return (f'timestamp={time} level={level} run=6ab99e61 message="{message}" server={server} {fields} http.span=36470 '
            f'role=server server={server} directory="C:\\\\work" connectionID=e8b4e913-d16f-450c-9be1-3bf57dea0548\n')


def connected(server: str, **kwargs) -> str:
    return line('mcp connected', server, 'tools=3', **kwargs)


def not_connected(server: str, status: str = 'failed', error: str = 'Request timed out', **kwargs) -> str:
    return line('mcp connect failed', server, f'status.status={status} status.error="{error}"', **kwargs)


def append(data_home: Path | str, text: str) -> None:
    log = Path(data_home) / 'opencode' / 'log' / 'opencode.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'a', encoding='utf-8', newline='\n') as out:
        out.write(text)


def warned(printed: str, server: str) -> list[str]:
    """The launcher's lines that name `server` as a whole name (`one` is not named by `one-b`)."""
    name = re.compile(rf'(?<![\w.-]){re.escape(server)}(?![\w-])')
    return [text for text in printed.splitlines() if text.startswith('launcher: ') and name.search(text)]


@pytest.mark.parametrize('status, error', [('failed', 'Request timed out'),
                                           ('failed', 'MCP server process exited with code 1'),
                                           ('needs_auth', 'Unauthorized')])
def test_an_allowed_server_that_did_not_connect_is_named_and_the_one_that_did_is_not(s, monkeypatch, capsys, status,
                                                                                     error):
    found = planned(s)
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(
        env['XDG_DATA_HOME'], connected('one-b') + not_connected('one', status, error))) == 0
    printed = capsys.readouterr().err
    lines = warned(printed, 'one')
    assert lines and 'connect' in ' '.join(lines), printed
    assert warned(printed, 'one-b') == [], printed


def test_no_server_is_named_when_every_allowed_one_connected(s, monkeypatch, capsys):
    # What must not be taken for a failure of this session: an earlier session's line in the same home's log, and the
    # words of a prompt, which opencode's first line quotes.
    found = planned(s)
    append(found.env['XDG_DATA_HOME'], not_connected('one', ago=timedelta(hours=1)))
    prompt = ('timestamp=' + datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z') + ' level=INFO run=ed0e17df '
              'message="cli starting" version=2.2.5 channel=latest local=false '
              'args="[\\"run\\",\\"why does the log say message=mcp connect failed server=one\\"]" role=cli\n')
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(
        env['XDG_DATA_HOME'], prompt + connected('one') + connected('one-b'))) == 0
    printed = capsys.readouterr().err
    assert warned(printed, 'one') == [] and warned(printed, 'one-b') == [], printed


FAILED, PENDING, AGAIN = 'did not connect', 'had not connected when the session ended', 'reconnect'


@pytest.mark.parametrize('outcomes, said', [
    ([], PENDING),
    ([not_connected], FAILED),
    ([connected, not_connected], AGAIN),
    ([connected], None),
    ([not_connected, connected], None),
    ([connected, not_connected, connected], None),
], ids=['none', 'failed', 'connected-failed', 'connected', 'failed-connected', 'connected-failed-connected'])
def test_the_last_outcome_of_a_server_decides_what_is_said(s, monkeypatch, capsys, outcomes, said):
    found = planned(s)
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(
        env['XDG_DATA_HOME'], connected('one-b') + ''.join(outcome('one') for outcome in outcomes))) == 0
    printed = capsys.readouterr().err
    lines = warned(printed, 'one')
    assert len(lines) == (0 if said is None else 1), printed
    for text in (FAILED, PENDING, AGAIN):
        assert not lines or (text in lines[0]) == (text == said), (text, lines)
    assert warned(printed, 'one-b') == [], printed


@pytest.mark.parametrize('earlier', [connected, not_connected])
def test_an_earlier_session_s_outcome_is_not_this_session_s(s, monkeypatch, capsys, earlier):
    # The home's log goes on from session to session. In this one the server had no outcome, whatever came before.
    found = planned(s)
    append(found.env['XDG_DATA_HOME'], earlier('one', ago=timedelta(hours=1)))
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(env['XDG_DATA_HOME'], connected('one-b'))) == 0
    printed = capsys.readouterr().err
    lines = warned(printed, 'one')
    assert len(lines) == 1 and PENDING in lines[0], printed


@pytest.mark.parametrize('ending', ['stopped-by-the-watch', 'crashed', 'interrupted'])
def test_the_server_is_named_however_the_session_ends(s, monkeypatch, capsys, ending):
    found = planned(s)
    capsys.readouterr()
    killed = []
    ends = time.monotonic() + HANG_GUARD_S

    class Opencode:
        pid = 0

        def wait(self, timeout=None) -> int:
            if ending == 'interrupted':
                raise KeyboardInterrupt
            if ending == 'crashed' or killed or time.monotonic() > ends:
                return 1
            time.sleep(min(timeout or 0.0, 0.1))
            raise subprocess.TimeoutExpired('opencode', timeout)

    def opencode(argv, **kwargs) -> Opencode:
        append(kwargs['env']['XDG_DATA_HOME'], connected('one-b') + not_connected('one'))
        if ending == 'stopped-by-the-watch':
            found.home.rules.write_text('a rule the session wrote', encoding='utf-8')
        return Opencode()

    monkeypatch.setattr(run.canary, 'run', lambda **kw: {'ok': True})
    monkeypatch.setattr(run.canary, 'kill_tree', killed.append)
    monkeypatch.setattr(run.subprocess, 'Popen', opencode)
    if ending == 'interrupted':
        with pytest.raises(KeyboardInterrupt):
            run.start(found)
    else:
        assert run.start(found) == (1 if ending == 'crashed' else run.EXIT_STOPPED)
    printed = capsys.readouterr().err
    lines = warned(printed, 'one')
    assert len(lines) == 1 and FAILED in lines[0], printed


def log_line(role: str, message: str = 'cli starting', args: str = 'run') -> str:
    """One line of opencode 2.2.5's log about something else than an MCP server."""
    return (f'timestamp={datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")} level=INFO run=476825c5 '
            f'message="{message}" version=2.2.5 channel=latest local=false args="[\\"{args}\\"]" role={role}\n')


@pytest.mark.parametrize('added', [[('cli', '--help')], [('cli', 'why does the log say role=server here')], []],
                         ids=['help', 'a-prompt-that-quotes-the-mark', 'no-line'])
@pytest.mark.parametrize('earlier', [False, True], ids=['a-new-log', 'after-an-earlier-session'])
def test_a_run_with_no_session_names_no_server(s, monkeypatch, capsys, earlier, added):
    found = planned(s)
    if earlier:
        append(found.env['XDG_DATA_HOME'], log_line('server') + connected('one') + not_connected('one-b'))
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(
        env['XDG_DATA_HOME'], ''.join(log_line(role, args=args) for role, args in added))) == 0
    printed = capsys.readouterr().err
    assert warned(printed, 'one') == [] and warned(printed, 'one-b') == [], printed


def test_a_session_that_started_names_every_server_still_pending(s, monkeypatch, capsys):
    # No server had an outcome: what shows the session is a line of opencode's server about something else.
    found = planned(s)
    capsys.readouterr()
    assert start(found, monkeypatch, lambda env: append(
        env['XDG_DATA_HOME'], log_line('cli') + log_line('server', 'location services booted'))) == 0
    printed = capsys.readouterr().err
    for server in ('one', 'one-b'):
        lines = warned(printed, server)
        assert len(lines) == 1 and PENDING in lines[0], printed
