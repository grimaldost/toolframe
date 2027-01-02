"""mantis-research writes its runs under `MANTIS_HOME`, and without it, outside Claude Code's plugin cache, at the root of
its own code. In a launched session that root is a plugin root, which the watch covers: the first file a search writes
there ends the session, and the search is paid by then. So a start is refused, in both profiles, when the policy allows
the `research` tool of that plugin's server and the variable will not reach the session or names a folder the watch
covers. mantis-research reads an empty value as none, and makes the folder it names when it first writes, so a folder
that does not exist yet is a right value.

The plugin here is a stand-in with the real one's plugin and server names; nothing of it ever runs.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

from tests.launcher.helpers import plugin_root, repo, run_command
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_setup import Owner
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import render, run, tree

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

PROFILES = ('test', 'real')
NAME = 'mantis-research'
VARIABLE = 'MANTIS_HOME'
SEARCH = {NAME: ['research', 'research_status']}
LISTED = {'session_env': [VARIABLE]}


def declare(root: Path, server: str) -> None:
    (root / '.mcp.json').write_text(json.dumps({'mcpServers': {server: {'command': 'uv', 'args': ['run', 'x']}}}),
                                    encoding='utf-8')


@pytest.fixture
def s(tmp_path):
    found = Scratch(tmp_path)
    root = plugin_root(found.plugins, NAME)
    declare(root, NAME)
    found.roots.append(root)
    return found


def places(s: Scratch, profile: str) -> tuple[Path, Path]:
    """The home and the working folder of a start of `profile`."""
    if profile == 'test':
        return s.home, s.work
    (s.tmp / 'daily').mkdir(exist_ok=True)
    return s.tmp / 'realhome', s.tmp / 'daily'


def policy(s: Scratch, profile: str, **fields) -> Path:
    return s.test_policy(**fields) if profile == 'test' else s.real_policy(**fields)


def refused(s: Scratch, monkeypatch, capsys, profile: str, **fields) -> str:
    """The one line `toolframe run` prints for a start refused before anything of it exists."""
    home, workdir = places(s, profile)
    file = policy(s, profile, **fields)
    capsys.readouterr()
    code, passed = run_command(s, monkeypatch, file, home, workdir)
    printed = capsys.readouterr().err
    assert (code, passed) == (run.EXIT_REFUSED, False), printed
    lines = printed.splitlines()
    assert len(lines) == 1 and lines[0].startswith('launcher: refused: '), printed
    assert not home.exists(), 'the start had made its home before it was refused'
    assert VARIABLE in lines[0] and NAME in lines[0], printed
    return lines[0]


def opened(s: Scratch, profile: str, **fields) -> dict:
    """The environment of a session whose start passes every check."""
    home, workdir = places(s, profile)
    return s.plan(policy(s, profile, **fields), home=home, workdir=workdir).env


# ---- refused


@pytest.mark.parametrize('profile', PROFILES)
def test_the_variable_not_in_the_policy_refuses_the_start_and_shows_the_line_to_add(s, monkeypatch, capsys, profile):
    # The launcher's own environment has it: without the policy's word it does not reach the session.
    s.environ[VARIABLE] = str(s.tmp / 'mantis')
    assert 'session_env = ["MANTIS_HOME"]' in refused(s, monkeypatch, capsys, profile, mcp_servers=SEARCH)


def test_the_line_to_add_keeps_the_names_the_policy_already_lists(s, monkeypatch, capsys):
    # A second `session_env` in one policy is not TOML.
    s.environ.update({VARIABLE: str(s.tmp / 'mantis'), 'ALPHA_HOME': str(s.tmp / 'alpha')})
    line = refused(s, monkeypatch, capsys, 'test', mcp_servers=SEARCH, session_env=['ALPHA_HOME'])
    assert 'session_env = ["ALPHA_HOME", "MANTIS_HOME"]' in line, line


def test_the_plugin_s_other_home_variable_does_not_do(s, monkeypatch, capsys):
    # The policy may list it, as it may any plugin's, but mantis-research reads `MANTIS_HOME` alone.
    s.environ.update({VARIABLE: str(s.tmp / 'mantis'), 'MANTIS_RESEARCH_HOME': str(s.tmp / 'mantis')})
    refused(s, monkeypatch, capsys, 'test', mcp_servers=SEARCH, session_env=['MANTIS_RESEARCH_HOME'])


@pytest.mark.parametrize('tools', [['research'], ['*']], ids=['alone', 'all'])
def test_every_way_the_policy_allows_a_search_counts(s, monkeypatch, capsys, tools):
    refused(s, monkeypatch, capsys, 'test', mcp_servers={NAME: tools})


@pytest.mark.parametrize('profile', PROFILES)
@pytest.mark.parametrize('value, cause', [(None, 'not set'), ('', 'empty')], ids=['missing', 'empty'])
def test_a_listed_variable_with_no_value_refuses_the_start(s, monkeypatch, capsys, profile, value, cause):
    s.environ.pop(VARIABLE, None)
    if value is not None:
        s.environ[VARIABLE] = value
    assert cause in refused(s, monkeypatch, capsys, profile, mcp_servers=SEARCH, **LISTED)


def watched_folder(s: Scratch, profile: str, where: str) -> Path:
    home, workdir = places(s, profile)
    root = s.plugins / NAME
    return {'the-plugin-s-root': root, 'inside-the-plugin-s-root': root / 'data', 'in-another-plugin-s-root':
            s.roots[0] / 'data', 'in-the-adapter-s-folder': render.BRIDGE / 'data',
            'in-the-home-s-opencode-configuration': render.Home(home, '').config_dir / 'mantis',
            'in-opencode-s-system-folder': s.program_data / 'opencode' / 'mantis',
            'in-the-project-s-opencode-folder': workdir / '.opencode' / 'mantis'}[where]


@pytest.mark.parametrize('profile, where', [
    ('test', 'inside-the-plugin-s-root'), ('real', 'inside-the-plugin-s-root'),
    ('test', 'in-the-home-s-opencode-configuration'), ('real', 'in-the-home-s-opencode-configuration'),
    ('test', 'the-plugin-s-root'), ('test', 'in-another-plugin-s-root'), ('test', 'in-the-adapter-s-folder'),
    ('test', 'in-opencode-s-system-folder'), ('test', 'in-the-project-s-opencode-folder')])
def test_a_value_in_a_folder_the_watch_covers_refuses_the_start(s, monkeypatch, capsys, profile, where):
    value = watched_folder(s, profile, where)
    s.environ[VARIABLE] = str(value)
    line = refused(s, monkeypatch, capsys, profile, mcp_servers=SEARCH, **LISTED)
    assert str(value).casefold() in line.casefold(), line
    assert not value.exists() or where == 'the-plugin-s-root', 'the start made the folder it refuses'


def test_a_value_that_leads_into_a_plugin_root_through_a_junction_refuses_the_start(s, monkeypatch, capsys):
    s.environ[VARIABLE] = str(junction(s.tmp / 'by-another-way', s.plugins / NAME) / 'data')
    refused(s, monkeypatch, capsys, 'test', mcp_servers=SEARCH, **LISTED)


@pytest.mark.parametrize('form', ['\\\\?\\{}', '\\\\.\\{}', '//?/{}', '\\\\localhost\\{}'],
                         ids=['extended', 'device', 'extended-with-slashes', 'the-drive-as-a-share'])
def test_a_path_that_does_not_start_with_a_drive_letter_refuses_the_start(s, monkeypatch, capsys, form):
    # A right folder, so only the form is at fault: written in one of these, a watched folder is not told from another.
    folder = str(s.tmp / 'mantis')
    s.environ[VARIABLE] = form.format(folder.replace(':', '$') if 'localhost' in form else folder)
    assert tree.ROOTED_WORDS in refused(s, monkeypatch, capsys, 'test', mcp_servers=SEARCH, **LISTED)


@pytest.mark.parametrize('value', ['mantis', '.\\mantis', 'C:mantis', '\\mantis'],
                         ids=['a-name', 'from-the-folder', 'on-a-drive', 'from-the-drive-s-top'])
def test_a_relative_value_refuses_the_start(s, monkeypatch, capsys, value):
    # mantis-research would read it from its own working folder, not from the launcher's.
    s.environ[VARIABLE] = value
    assert 'absolute path' in refused(s, monkeypatch, capsys, 'test', mcp_servers=SEARCH, **LISTED)


# ---- opened


@pytest.mark.parametrize('profile', PROFILES)
@pytest.mark.parametrize('exists', [True, False], ids=['a-folder', 'a-folder-not-made-yet'])
def test_a_right_value_opens_and_reaches_the_session(s, profile, exists):
    folder = s.tmp / 'mantis' / 'runs'
    if exists:
        folder.mkdir(parents=True)
    s.environ[VARIABLE] = str(folder)
    assert opened(s, profile, mcp_servers=SEARCH, **LISTED)[VARIABLE] == str(folder)
    # mantis-research makes it when it first writes; the launcher leaves that to it.
    assert folder.exists() is exists


def test_a_folder_beside_a_plugin_root_whose_name_begins_as_its_own_is_a_right_value(s):
    s.environ[VARIABLE] = str(s.plugins / f'{NAME}-runs')
    assert opened(s, 'test', mcp_servers=SEARCH, **LISTED)[VARIABLE] == s.environ[VARIABLE]


@pytest.mark.parametrize('profile', PROFILES)
@pytest.mark.parametrize('servers', [{NAME: ['research_status']}, None], ids=['status-alone', 'no-server'])
def test_a_start_that_allows_no_search_needs_no_variable(s, profile, servers):
    assert VARIABLE not in opened(s, profile, **({'mcp_servers': servers} if servers else {}))


def test_another_plugin_s_server_of_the_same_name_needs_no_variable(s):
    s.roots.pop()
    declare(s.roots[0], NAME)
    assert VARIABLE not in opened(s, 'test', mcp_servers=SEARCH)


# ---- the policy setup writes


def test_the_policy_setup_writes_carries_the_line_commented_out(tmp_path):
    owner = Owner(tmp_path)
    owner.setup()
    assert 'session_env' not in owner.policy()
    text = (owner.base / 'policy' / 'policy.toml').read_text(encoding='utf-8')
    lines = re.findall(r'^# (session_env = \[.*"MANTIS_HOME".*\])$', text, re.MULTILINE)
    assert len(lines) == 1, text
    # Taken out of its comment where it stands, it is a field of the policy, not of a table above it.
    assert VARIABLE in tomllib.loads(text.replace(f'# {lines[0]}', lines[0]))['session_env']


def test_the_folder_the_policy_s_comment_gives_as_an_example_is_a_right_one(tmp_path):
    # The policy setup wrote, with what its comments ask for done: the plugin added, its tools allowed, the line taken
    # out of its comment and the variable set to the example.
    owner = Owner(tmp_path)
    root = plugin_root(owner.setup().plugin_roots[0].parent, NAME)
    declare(root, NAME)
    file = owner.base / 'policy' / 'policy.toml'
    text = file.read_text(encoding='utf-8')
    (example,) = re.findall(r'^# ((?:[A-Za-z]:)?/.*mantis.*)$', text, re.MULTILINE)
    text = text[:text.index('\n[relay]\n')].replace('# session_env = ["MANTIS_HOME"]', 'session_env = ["MANTIS_HOME"]')
    text = text.replace('plugin_roots = [', f'plugin_roots = ["{root.as_posix()}", ', 1)
    file.write_text(f'{text}\n[mcp_servers]\n{NAME} = ["research"]\n\n[relay]\nupstream = "none"\n'
                    'endpoint = "http://127.0.0.1:9"\nrun_usd = 1\nday_usd = 1\nmonth_usd = 1\n', encoding='utf-8')
    policy_mod.record(file)
    clone = repo(owner.base / 'daily' / 'clone', owner.environ)
    found = run.plan(file, owner.base / 'home', clone, [], {**owner.environ, 'PROGRAMDATA': str(tmp_path / 'data'),
                                                            VARIABLE: example})
    found.release()
    assert found.policy.real and found.env[VARIABLE] == example
    brief = f'{example}/outputs/a/brief.md'
    rules = found.config['permissions']
    assert render.decide(rules, 'external_directory', brief) == 'allow'
    assert [tool for tool in render.READ_TOOLS if render.decide(rules, tool, brief) == 'deny'] == []
    watch = run.watched(found)
    Path(brief).parent.mkdir(parents=True)
    Path(brief).write_text('a brief', encoding='utf-8')
    assert watch.check() is None
