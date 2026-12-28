"""A plugin whose version the adapter's list does not know: none of its hook entries run, so its guards are gone. The
`real` profile refuses the start, naming the plugin, the version found and the version accepted; the `test` profile
opens and says which entries will not run. A plugin with hooks and no entry on the list is said the same way, and
refused in neither profile. The versions the list accepts start as they did.

Four more ways a guard is gone with nothing wrong in the plugin found are said by a line too: a plugin the list has
rows for that no root carries, hooks a plugin declares in its manifest (the adapter reads `hooks/hooks.json` only), an
entry the list has at another accepted version and not at the one found, and a list with no rows at all, which `real`
refuses. A list or a hooks file that cannot be read as one refuses the start in both profiles, in one line. What the
start says about plugins is kept in its `launch.json`."""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest

from tests.bridge.helpers import make_plugin, rows_for, standin, write_list
from tests.launcher.helpers import losses, run_command, start
from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher.policy import COMMITTED_LIST, Refused

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

PROFILES = ('test', 'real')
ACCEPTED = '1.0.0'
HOOKS = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [standin('gate')]}],
         'PostToolUse': [{'matcher': 'Bash', 'hooks': [standin('note')]}]}
ENTRIES = ('gates/gate-pre', 'gates/note-post')


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def set_version(root: Path, version: str) -> None:
    manifest = root / '.claude-plugin' / 'plugin.json'
    manifest.write_text(json.dumps({**json.loads(manifest.read_text(encoding='utf-8')), 'version': version}),
                        encoding='utf-8')


def listed_plugin(s: Scratch, name: str = 'gates', *, hooks: dict = HOOKS, only: set[str] | None = None):
    """A plugin of the scratch installation at the accepted version, and its rows on the list."""
    root = make_plugin(s.plugins, name, hooks, version=ACCEPTED)
    s.roots.append(root)
    return root, rows_for(root, only=only)


def policy_list(s: Scratch, rows: list[dict] | str) -> dict:
    """The policy field naming a list that holds `rows`, or the text `rows` as it is."""
    path = s.tmp / 'list' / 'opencode.toml'
    if isinstance(rows, str):
        path.parent.mkdir(exist_ok=True)
        path.write_text(rows, encoding='utf-8')
    else:
        write_list(path, rows)
    return {'allowed_list': str(path)}


def planned(s: Scratch, profile: str, rows: list[dict] | str | None):
    """The plan of a start with the list `rows`, or with the committed list when `rows` is None."""
    fields = {} if rows is None else policy_list(s, rows)
    if profile == 'test':
        return s.plan(s.test_policy(**fields))
    return s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


# ---- the real profile refuses


@pytest.mark.parametrize('found', ['9.9.9', '0.9.0', '1.0.0-rc1'])
def test_the_real_profile_refuses_a_version_the_list_does_not_know(s, found):
    root, rows = listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    set_version(root, found)
    with pytest.raises(Refused) as caught:
        planned(s, 'real', rows + others)
    text = str(caught.value)
    assert 'gates' in text and 'steady' not in text, text
    assert found in text, text
    assert ACCEPTED in text.replace(found, ''), text


def test_the_real_profile_refuses_an_unknown_version_against_the_committed_list(s):
    rows = tomllib.loads(COMMITTED_LIST.read_text(encoding='utf-8'))['row']
    accepted = {row['plugin_version'] for row in rows if row['plugin'] == 'session-workflow'}
    assert accepted and '9.9.9' not in accepted
    s.roots.append(make_plugin(s.plugins, 'session-workflow', HOOKS, version='9.9.9'))
    with pytest.raises(Refused, match='session-workflow') as caught:
        planned(s, 'real', None)
    for version in ('9.9.9', *accepted):
        assert version in str(caught.value), caught.value


def test_the_real_profile_refuses_an_unknown_version_that_carries_no_hooks_file(s):
    # The list has entries of this plugin; a version without them has lost its guards all the same.
    root, rows = listed_plugin(s)
    set_version(root, '9.9.9')
    (root / 'hooks' / 'hooks.json').unlink()
    with pytest.raises(Refused, match=r'gates') as caught:
        planned(s, 'real', rows)
    assert '9.9.9' in str(caught.value) and ACCEPTED in str(caught.value), caught.value


# ---- the test profile opens and says so


def test_the_test_profile_opens_and_names_the_entries_that_will_not_run(s, monkeypatch, capsys):
    root, rows = listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    set_version(root, '9.9.9')
    plan = planned(s, 'test', rows + others)
    opened = []
    assert start(plan, monkeypatch, opened.append) == 0
    assert len(opened) == 1
    printed = capsys.readouterr().err
    said = ' '.join(line for line in losses(printed) if 'gates' in line)
    for word in (*ENTRIES, '9.9.9', ACCEPTED):
        assert word in said, (word, printed)
    assert 'steady' not in ' '.join(losses(printed)), printed


@pytest.mark.parametrize('profile', PROFILES)
def test_a_plugin_with_hooks_and_no_entry_on_the_list_opens_with_the_notice(s, monkeypatch, capsys, profile):
    listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    opened = []
    assert start(planned(s, profile, others), monkeypatch, opened.append) == 0
    assert len(opened) == 1
    printed = capsys.readouterr().err
    said = ' '.join(line for line in losses(printed) if 'gates' in line)
    for entry in ENTRIES:
        assert entry in said, (entry, printed)


# ---- the accepted versions start as before


@pytest.mark.parametrize('profile', PROFILES)
def test_an_accepted_version_opens_with_no_notice(s, monkeypatch, capsys, profile):
    # An entry of an accepted version that the list leaves out stays in `toolframe status` alone, and a plugin with no
    # hooks (alpha and beta here) has nothing to lose.
    _, rows = listed_plugin(s, only={ENTRIES[0]})
    opened = []
    assert start(planned(s, profile, rows), monkeypatch, opened.append) == 0
    assert len(opened) == 1
    printed = capsys.readouterr().err
    assert not [line for line in losses(printed) if 'ripgrep' not in line], printed


@pytest.mark.parametrize('version', ['1.0.0', '1.1.0'])
def test_each_version_the_list_has_rows_for_starts_in_the_real_profile(s, version):
    root, rows = listed_plugin(s)
    set_version(root, version)
    planned(s, 'real', [*rows, *({**row, 'plugin_version': '1.1.0'} for row in rows)])


# ---- what else is gone is said


def opened(s: Scratch, monkeypatch, capsys, profile: str, rows: list[dict] | str) -> list[str]:
    """The loss lines of a start that opens, but the one about ripgrep."""
    sessions = []
    assert start(planned(s, profile, rows), monkeypatch, sessions.append) == 0
    assert len(sessions) == 1
    return [line for line in losses(capsys.readouterr().err) if 'ripgrep' not in line]


def at_version(rows: list[dict], version: str) -> list[dict]:
    return [{**row, 'plugin_version': version} for row in rows]


def set_manifest(root: Path, **fields) -> None:
    manifest = root / '.claude-plugin' / 'plugin.json'
    manifest.write_text(json.dumps({**json.loads(manifest.read_text(encoding='utf-8')), **fields}), encoding='utf-8')


@pytest.mark.parametrize('profile', PROFILES)
def test_a_listed_plugin_no_root_carries_is_named_with_its_entries(s, monkeypatch, capsys, profile):
    # One line, whatever the number of versions the list has rows for.
    root, rows = listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    s.roots.remove(root)
    lines = opened(s, monkeypatch, capsys, profile, [*rows, *at_version(rows[:1], '1.1.0'), *others])
    assert len(lines) == 1, lines
    for word in ('gates', *ENTRIES):
        assert word in lines[0], lines


@pytest.mark.parametrize('name', ['gates2', 'Gates', 'gates '])
def test_a_plugin_under_another_name_leaves_the_listed_one_missing(s, monkeypatch, capsys, name):
    root, rows = listed_plugin(s)
    set_manifest(root, name=name)
    lines = opened(s, monkeypatch, capsys, 'real', rows)
    assert len([line for line in lines if all(entry in line for entry in ENTRIES)]) == 1, lines


@pytest.mark.parametrize('profile', PROFILES)
@pytest.mark.parametrize('form', ['a-file-beside-no-hooks-file', 'inline-in-an-accepted-version'])
def test_hooks_declared_in_the_manifest_are_said_not_to_run(s, monkeypatch, capsys, profile, form):
    root, rows = listed_plugin(s)
    _, others = listed_plugin(s, 'steady')
    if form == 'a-file-beside-no-hooks-file':
        shutil.rmtree(root / 'hooks')
        (root / 'other.json').write_text(json.dumps({'hooks': HOOKS}), encoding='utf-8')
        set_manifest(root, hooks='./other.json')
        rows = []
    else:
        set_manifest(root, hooks={'PreToolUse': [{'matcher': 'Bash', 'hooks': [standin('extra')]}]})
    lines = opened(s, monkeypatch, capsys, profile, rows + others)
    assert len(lines) == 1, lines
    for word in ('gates', 'plugin.json', 'do not run'):
        assert word in lines[0], lines


@pytest.mark.parametrize('declared', ['./hooks/hooks.json', ['./hooks/hooks.json'], {}, ''],
                         ids=['the-file-read', 'the-file-read-in-a-list', 'an-empty-object', 'an-empty-text'])
def test_a_manifest_that_declares_no_hooks_of_its_own_gets_no_line(s, monkeypatch, capsys, declared):
    # The adapter does read `hooks/hooks.json`, so naming that file says nothing that will not run.
    root, rows = listed_plugin(s)
    set_manifest(root, hooks=declared)
    assert opened(s, monkeypatch, capsys, 'real', rows) == []


@pytest.mark.parametrize('profile', PROFILES)
def test_an_accepted_version_that_lacks_a_row_another_one_has_is_said_to(s, monkeypatch, capsys, profile):
    root, rows = listed_plugin(s)
    set_version(root, '1.1.0')
    gone, kept = ENTRIES
    fewer = [row for row in at_version(rows, '1.1.0') if row['entry'] == kept]
    lines = opened(s, monkeypatch, capsys, profile, rows + fewer)
    assert len(lines) == 1, lines
    assert 'gates' in lines[0] and '1.1.0' in lines[0] and gone in lines[0] and kept not in lines[0], lines


def test_the_accepted_version_with_every_row_is_said_to_lack_none(s, monkeypatch, capsys):
    _, rows = listed_plugin(s)
    assert opened(s, monkeypatch, capsys, 'real', rows + at_version(rows[:1], '1.1.0')) == []


# ---- a list with no rows

HEAD = 'schema = 1\nharness = "opencode"\n'
NO_ROWS = {'empty': HEAD, 'misspelt': HEAD + '[[rows]]\nentry = "gates/gate-pre"\nplugin = "gates"\n'}


@pytest.mark.parametrize('text', NO_ROWS.values(), ids=NO_ROWS)
def test_the_real_profile_refuses_a_list_with_no_rows(s, text):
    listed_plugin(s)
    with pytest.raises(Refused, match=r'\bno rows?\b') as caught:
        planned(s, 'real', text)
    assert 'opencode.toml' in str(caught.value), caught.value


@pytest.mark.parametrize('text', NO_ROWS.values(), ids=NO_ROWS)
def test_the_test_profile_opens_with_a_list_with_no_rows_and_says_so(s, monkeypatch, capsys, text):
    listed_plugin(s)
    lines = opened(s, monkeypatch, capsys, 'test', text)
    assert len([line for line in lines if re.search(r'\bno rows?\b', line)]) == 1, lines


# ---- a list or a plugin that cannot be read


def refused(s: Scratch, monkeypatch, capsys, profile: str, fields: dict) -> str:
    """The one line `toolframe run` prints for a start it refuses."""
    if profile == 'test':
        policy, home, workdir = s.test_policy(**fields), s.home, s.work
    else:
        policy, home, workdir = s.real_policy(**fields), s.tmp / 'realhome', s.tmp / 'daily'
    capsys.readouterr()
    code, passed = run_command(s, monkeypatch, policy, home, workdir)
    printed = capsys.readouterr().err
    assert (code, passed) == (3, False), printed
    lines = printed.splitlines()
    assert len(lines) == 1 and lines[0].startswith('launcher: refused: '), printed
    return lines[0]


@pytest.mark.parametrize('profile, form', [
    ('real', 'missing'), ('real', 'not-toml'), ('real', 'another-harness'), ('real', 'row-a-number'),
    ('real', 'rows-of-numbers'), ('real', 'a-version-that-is-a-number'), ('real', 'a-plugin-that-is-a-number'),
    ('test', 'missing'), ('test', 'row-a-number')])
def test_a_list_that_cannot_be_read_refuses_the_start_in_one_line(s, monkeypatch, capsys, profile, form):
    root, rows = listed_plugin(s)
    if form == 'a-version-that-is-a-number':
        # As text the two are the same version; the adapter compares them as they are, and finds no row.
        set_version(root, '1.0')
        rows = [{**row, 'plugin_version': 1.0} for row in rows]
    if form == 'a-plugin-that-is-a-number':
        rows = [*rows, {**rows[0], 'plugin': 5}]
    text = {'missing': HEAD, 'not-toml': 'x = = 1', 'another-harness': 'schema = 1\nharness = "other"\n',
            'row-a-number': HEAD + 'row = 1\n', 'rows-of-numbers': HEAD + 'row = [1]\n'}.get(form, rows)
    fields = policy_list(s, text)
    if form == 'missing':
        Path(fields['allowed_list']).unlink()
    assert 'opencode.toml' in refused(s, monkeypatch, capsys, profile, fields)


@pytest.mark.parametrize('profile, form', [
    ('real', 'hooks-a-number'), ('real', 'no-hooks-object'), ('real', 'not-json'),
    ('real', 'a-manifest-that-is-a-list'), ('real', 'an-event-that-is-no-list'), ('real', 'an-entry-a-number'),
    ('test', 'hooks-a-number'), ('test', 'not-json')])
def test_a_plugin_that_cannot_be_read_refuses_the_start_in_one_line(s, monkeypatch, capsys, profile, form):
    root, rows = listed_plugin(s)
    if form == 'a-manifest-that-is-a-list':
        (root / '.claude-plugin' / 'plugin.json').write_text('[]', encoding='utf-8')
    else:
        text = {'hooks-a-number': '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": 5}]}}',
                'an-event-that-is-no-list': '{"hooks": {"PreToolUse": {"matcher": "Bash"}}}',
                'an-entry-a-number': '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [5]}]}}',
                'no-hooks-object': '{"hooks": 5}', 'not-json': '{'}[form]
        (root / 'hooks' / 'hooks.json').write_text(text, encoding='utf-8')
    assert 'gates' in refused(s, monkeypatch, capsys, profile, policy_list(s, rows))


# ---- the record


def test_the_start_s_record_holds_what_it_said_of_the_plugins(s, monkeypatch):
    root, rows = listed_plugin(s)
    s.roots.remove(root)
    listed_plugin(s, 'extra')
    found = planned(s, 'real', rows)
    assert start(found, monkeypatch) == 0
    recorded = json.loads((found.home.run / 'launch.json').read_text(encoding='utf-8')).get('plugin_losses')
    assert isinstance(recorded, list) and len(recorded) == 2, recorded
    assert sum('gates/gate-pre' in line for line in recorded) == 1, recorded
    assert sum('extra/gate-pre' in line for line in recorded) == 1, recorded


def test_the_record_says_when_no_plugin_lost_anything(s, monkeypatch):
    _, rows = listed_plugin(s)
    found = planned(s, 'real', rows)
    assert start(found, monkeypatch) == 0
    assert json.loads((found.home.run / 'launch.json').read_text(encoding='utf-8')).get('plugin_losses') == []
