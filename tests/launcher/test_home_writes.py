"""The launcher's writes and removals inside the rendered home, which a session can change: each goes through one
check of every part of the path from the home to the file, and a junction, a symbolic link or any other reparse point
on the way refuses the start, so nothing is written or removed in the folder a link names. A file is written new, so
a hard link left at its name is replaced, never written through.

Points `Home.create` already covered are proven in `test_plan.py`: the home and the folders it renders into
(`test_a_link_at_a_rendered_folder_of_the_home_refuses_the_start`), `registries/`
(`test_a_link_at_the_registries_folder_refuses_the_start`) and the three opencode files
(`test_a_hard_link_at_a_rendered_file_is_replaced_and_its_target_kept`). Scratch folders only."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.launcher.test_plan import Scratch
from toolframe.launcher import token
from toolframe.launcher.policy import Refused

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='junctions are a Windows form')

REFUSAL = r'a link or a junction \(a reparse point\)'


def junction(link: Path, target: Path) -> Path:
    import _winapi

    link.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))
    return link


def owner_folder(tmp: Path, name: str, files: dict[str, bytes]) -> Path:
    """A folder standing for one of the owner's, holding files that must stay as they are."""
    folder = tmp / name
    for rel, data in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(data)
    return folder


def contents(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob('*')) if p.is_file()}


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


# ---- the ripgrep cleanup of the session's own cache


@pytest.mark.parametrize('rel, inner', [('xdg/cache/opencode/bin', 'rg.exe'), ('xdg/cache/opencode', 'bin/rg.exe')])
def test_a_junction_on_the_way_to_the_session_s_ripgrep_cache_refuses_and_deletes_nothing(s, rel, inner):
    target = owner_folder(s.tmp, 'owner-cache', {inner: b'the owner file', 'other.txt': b'kept'})
    before = contents(target)
    junction(s.home / rel, target)
    with pytest.raises(Refused, match=REFUSAL):
        s.plan(s.test_policy())
    assert contents(target) == before


# ---- writes


@pytest.mark.parametrize('rel', ['uv-bin', 'test-home'])
def test_a_junction_at_a_folder_the_test_profile_writes_refuses_and_writes_nothing(s, rel):
    target = owner_folder(s.tmp, 'owner-folder', {'sentinel.txt': b'kept'})
    junction(s.home / rel, target)
    with pytest.raises(Refused, match=REFUSAL):
        s.plan(s.test_policy())
    assert contents(target) == {'sentinel.txt': b'kept'}


def test_a_junction_at_the_rendered_rules_file_refuses(s):
    s.plan(s.test_policy())
    target = owner_folder(s.tmp, 'owner-folder', {'sentinel.txt': b'kept'})
    rules = s.home / 'xdg' / 'config' / 'opencode' / 'AGENTS.md'
    rules.unlink()
    junction(rules, target)
    with pytest.raises(Refused, match=REFUSAL):
        s.plan(s.test_policy())
    assert contents(target) == {'sentinel.txt': b'kept'}


def test_a_junction_at_the_adapter_s_options_file_refuses(s):
    # The adapter writes `data/bridge-options.json` at its setup; the launcher removes the earlier one at the start,
    # so the adapter's write never goes through a link or a hard link left at that name.
    target = owner_folder(s.tmp, 'owner-folder', {'sentinel.txt': b'kept'})
    junction(s.home / 'data' / 'bridge-options.json', target)
    with pytest.raises(Refused, match=REFUSAL):
        s.plan(s.test_policy())
    assert contents(target) == {'sentinel.txt': b'kept'}


def test_an_earlier_options_file_is_removed_at_the_start(s):
    s.plan(s.test_policy())
    options = s.home / 'data' / 'bridge-options.json'
    owner = s.tmp / 'owner-options.json'
    owner.write_text('owner content', encoding='utf-8')
    os.link(owner, options)
    s.plan(s.test_policy())
    assert not options.exists()
    assert owner.read_text(encoding='utf-8') == 'owner content'


@pytest.mark.parametrize('which', ['git-config', 'launch-token'])
def test_a_hard_link_at_a_file_the_launcher_writes_is_replaced_and_its_target_kept(s, which):
    s.plan(s.test_policy())
    path = {'git-config': s.home / 'git' / 'config', 'launch-token': s.home / 'data' / token.FILE}[which]
    owner = s.tmp / f'owner-{which}.txt'
    owner.write_text('owner content', encoding='utf-8')
    path.unlink()
    os.link(owner, path)
    s.plan(s.test_policy())
    assert owner.read_text(encoding='utf-8') == 'owner content'


def test_a_hard_link_at_the_rendered_global_git_file_is_replaced_and_its_target_kept(s):
    global_file = s.tmp / 'owner-gitconfig'
    global_file.write_text('[user]\n\tname = t\n', encoding='utf-8')
    home = s.tmp / 'realhome'

    def plan():
        return s.plan(s.real_policy(git_global_config=str(global_file)), home=home, workdir=s.tmp / 'daily')

    plan()
    owner = s.tmp / 'owner-file.txt'
    owner.write_text('owner content', encoding='utf-8')
    (home / 'git' / 'global').unlink()
    os.link(owner, home / 'git' / 'global')
    plan()
    assert owner.read_text(encoding='utf-8') == 'owner content'


def test_a_junction_inside_the_registries_folder_refuses_and_its_target_is_kept(s):
    claude = s.profile / '.claude'
    claude.mkdir()
    (claude / 'feedback-targets.toml').write_text('# targets\n', encoding='utf-8')
    home = s.tmp / 'realhome'
    s.plan(s.real_policy(), home=home, workdir=s.tmp / 'daily')
    target = owner_folder(s.tmp, 'owner-folder', {'sentinel.txt': b'kept'})
    junction(home / 'registries' / 'linked', target)
    with pytest.raises(Refused, match=REFUSAL):
        s.plan(s.real_policy(), home=home, workdir=s.tmp / 'daily')
    assert contents(target) == {'sentinel.txt': b'kept'}
