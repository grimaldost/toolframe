"""`toolframe setup`: the folders, the plugins cloned from a configurable source at the package's pinned commit,
their versions checked against the package's one table, a Python plugin's environment synced, and the policy written
with the paths setup discovers (secret files by path only, never read); an existing policy is never overwritten."""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import shutil
import tomllib
from pathlib import Path

import pytest

from tests.launcher.helpers import git, git_env
from toolframe.launcher import pins as pins_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import setup


def fixture_source(tmp: Path, versions: dict, *, python_plugin: str | None = None) -> tuple[Path, str]:
    """A local plugin repository holding each plugin at its version; the commit made."""
    env = git_env(tmp)
    source = tmp / 'source'
    for name, version in versions.items():
        manifest = source / 'plugins' / name / '.claude-plugin'
        manifest.mkdir(parents=True)
        (manifest / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}), encoding='utf-8')
    if python_plugin:
        (source / 'plugins' / python_plugin / 'pyproject.toml').write_text(
            '[project]\nname = "%s"\nversion = "0.1.0"\nrequires-python = ">=3.12"\ndependencies = []\n\n'
            '[tool.uv]\npackage = false\n' % python_plugin, encoding='utf-8')
    git(['init', '-q', '-b', 'main'], source, env)
    git(['add', '-A'], source, env)
    git(['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'plugins'], source, env)
    return source, git(['rev-parse', 'HEAD'], source, env).strip()


class Owner:
    """A scratch owner: profile, environment, and a fixture plugin source pinned by a table built for it."""

    def __init__(self, tmp: Path, *, python_plugin: str | None = None) -> None:
        self.tmp = tmp
        self.profile = tmp / 'profile'
        (self.profile / 'Documents').mkdir(parents=True)
        self.environ = {**git_env(tmp), 'USERPROFILE': str(self.profile), 'HOME': str(self.profile),
                        'APPDATA': str(self.profile / 'AppData' / 'Roaming'),
                        'LOCALAPPDATA': str(self.profile / 'AppData' / 'Local'), 'UV_PYTHON_DOWNLOADS': 'never'}
        versions = {'alpha': '1.2.3', 'beta': '0.4.0'}
        if python_plugin:
            versions[python_plugin] = '0.1.0'
        self.source, commit = fixture_source(tmp, versions, python_plugin=python_plugin)
        self.pins = {'source': 'https://forge.invalid/plugins.git', 'commit': commit, 'plugins': versions}
        self.base = self.profile / 'daily-use'
        self.python = tmp / 'py' / 'python.exe'
        self.opencode = tmp / 'bin' / 'opencode.exe'

    def setup(self, **kwargs) -> setup.Result:
        kwargs.setdefault('source', str(self.source))
        return setup.run(self.base, environ=self.environ, pins=self.pins, python=self.python,
                         opencode_bin=self.opencode, out=io.StringIO(), **kwargs)

    def policy(self) -> dict:
        return tomllib.loads((self.base / 'policy' / 'policy.toml').read_text(encoding='utf-8'))


@pytest.fixture
def owner(tmp_path):
    return Owner(tmp_path)


def test_the_package_pins_one_table_of_source_commit_and_plugin_versions():
    table = pins_mod.load()
    assert table['source'].startswith('https://')
    assert len(table['commit']) == 40
    assert table['plugins'] and all(isinstance(v, str) for v in table['plugins'].values())


def test_setup_makes_the_folders_and_clones_the_plugins_at_the_pinned_commit(owner):
    found = owner.setup()
    for folder in ('daily', 'home', 'policy', 'secrets'):
        assert (owner.base / folder).is_dir()
    clone = found.clone
    assert git(['rev-parse', 'HEAD'], clone, owner.environ).strip() == owner.pins['commit']
    assert sorted(p.name for p in found.plugin_roots) == ['alpha', 'beta']


def test_the_source_is_a_parameter_and_defaults_to_the_table_s(owner, monkeypatch):
    seen = []
    monkeypatch.setattr(setup, 'clone', lambda source, dest, commit, env: seen.append(source) or None)
    with pytest.raises(setup.SetupError):
        owner.setup(source=None)
    assert seen == ['https://forge.invalid/plugins.git']


def test_a_plugin_version_other_than_the_table_s_refuses(owner):
    owner.pins['plugins']['alpha'] = '9.9.9'
    with pytest.raises(setup.SetupError, match='alpha.*1.2.3.*9.9.9'):
        owner.setup()
    assert not (owner.base / 'policy' / 'policy.toml').exists()


def test_the_policy_names_what_setup_discovers(owner):
    (owner.profile / '.gitconfig').write_text('[user]\n\tname = t\n', encoding='utf-8')
    found = owner.setup()
    data = owner.policy()
    assert data['profile'] == 'real' and data['boundary'] == 'same-user' and data['credential'] == 'none'
    assert data['roots'] == [setup.posix(owner.base / 'daily')]
    assert setup.posix(owner.profile / 'Documents') in data['forbidden_roots']
    assert data['python'] == setup.posix(owner.python)
    assert data['opencode_bin'] == setup.posix(owner.opencode)
    assert data['git_global_config'] == setup.posix(owner.profile / '.gitconfig')
    assert data['plugin_roots'] == [setup.posix(p) for p in found.plugin_roots]
    assert data['relay']['key_file'] == setup.posix(owner.base / 'secrets' / 'provider-key.txt')


def test_the_written_policy_is_recorded_and_refused_until_the_owner_fills_the_relay(owner):
    owner.setup()
    path = owner.base / 'policy' / 'policy.toml'
    recorded = policy_mod.hash_record(path).read_text(encoding='ascii').strip()
    assert recorded == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(policy_mod.Refused, match='relay'):
        policy_mod.load(path, owner.environ)


def test_setup_ends_by_listing_only_what_is_left_to_the_owner(owner):
    out = io.StringIO()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=out, source=str(owner.source))
    text = out.getvalue()
    tail = text[text.index('left to you'):]
    items = [line for line in tail.splitlines()[1:] if line.strip()]
    assert len(items) == 4, items
    for word in ('provider', 'model', 'price', 'key'):
        assert any(word in item for item in items), (word, items)


def test_secret_files_are_recorded_by_path_and_never_read(owner, monkeypatch):
    present = [owner.profile / '.npmrc', owner.profile / '.pypirc']
    for path in present:
        path.write_text('MARKER-NOT-A-SECRET\n', encoding='utf-8')
    opened: list[str] = []
    real_open, real_io_open, real_os_open = builtins.open, io.open, os.open

    def spy(opener):
        def wrapped(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                opened.append(os.fsdecode(file))
            return opener(file, *args, **kwargs)
        return wrapped

    monkeypatch.setattr(builtins, 'open', spy(real_open))
    monkeypatch.setattr(io, 'open', spy(real_io_open))
    monkeypatch.setattr(os, 'open', spy(real_os_open))
    owner.setup()
    monkeypatch.undo()
    data = owner.policy()
    for path in present:
        assert setup.posix(path) in data['owner_secrets']
        assert not any(Path(name).resolve() == path.resolve() for name in opened), opened
    assert setup.posix(owner.profile / '.netrc') not in data['owner_secrets']
    assert 'MARKER' not in (owner.base / 'policy' / 'policy.toml').read_text(encoding='utf-8')


def test_an_existing_policy_is_never_overwritten(owner):
    path = owner.base / 'policy' / 'policy.toml'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'# the owner\'s own policy\nprofile = "real"\n')
    record = policy_mod.hash_record(path)
    record.write_text('0' * 64 + '\n', encoding='ascii')
    out = io.StringIO()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=out, source=str(owner.source))
    assert path.read_bytes() == b'# the owner\'s own policy\nprofile = "real"\n'
    assert record.read_text(encoding='ascii') == '0' * 64 + '\n'
    assert 'left as it is' in out.getvalue()


def test_setup_again_reuses_a_clone_at_the_pinned_commit(owner):
    owner.setup()
    found = owner.setup()
    assert git(['rev-parse', 'HEAD'], found.clone, owner.environ).strip() == owner.pins['commit']


def test_a_python_plugin_s_environment_is_synced_by_setup(tmp_path):
    if shutil.which('uv') is None:
        pytest.skip('uv is not on PATH')
    owner = Owner(tmp_path, python_plugin='gamma')
    found = owner.setup()
    gamma = next(p for p in found.plugin_roots if p.name == 'gamma')
    assert (gamma / '.venv' / 'pyvenv.cfg').is_file()
    assert not (next(p for p in found.plugin_roots if p.name == 'alpha') / '.venv').exists()


# ---- the policy setup writes is at least as strict as the example


EXAMPLE = Path(setup.__file__).with_name('policy-example.toml')


def expanded(value: str, profile: Path) -> Path:
    return Path(str(profile) + value[1:]) if value.startswith('~') else Path(value)


def covered(path: Path, by: list[Path]) -> bool:
    return any(path == other or path.is_relative_to(other) for other in by)


def test_the_setup_policy_s_protective_fields_are_at_least_the_example_s(owner):
    (owner.profile / '.npmrc').write_text('x\n', encoding='utf-8')
    (owner.profile / '.pypirc').write_text('x\n', encoding='utf-8')
    owner.setup()
    data = owner.policy()
    example = tomllib.loads(EXAMPLE.read_text(encoding='utf-8'))
    for key in ('profile', 'boundary', 'credential'):
        assert data[key] == example[key], key
    for key in ('forbidden_roots', 'owner_secrets'):
        mine = [expanded(v, owner.profile) for v in data[key]]
        for value in example[key]:
            assert covered(expanded(value, owner.profile), mine), (key, value, data[key])
    assert set(example['model_clients']) <= set(data['model_clients'])
    assert set(data['hosts']) <= set(example['hosts'])


def test_setup_writes_the_model_clients_and_closes_the_whole_config_folder(owner):
    owner.setup()
    data = owner.policy()
    assert data['model_clients'] == ['fathom', 'ant']
    assert setup.posix(owner.profile / '.config') in data['owner_secrets']


def test_a_global_git_file_inside_the_config_folder_is_named_and_the_policy_starts(tmp_path):
    from tests.launcher.helpers import repo
    from toolframe.launcher import run

    owner = Owner(tmp_path)
    xdg_git = owner.profile / '.config' / 'git' / 'config'
    xdg_git.parent.mkdir(parents=True)
    xdg_git.write_text('[user]\n\tname = t\n', encoding='utf-8')
    owner.setup()
    data = owner.policy()
    assert data['git_global_config'] == setup.posix(xdg_git)
    assert setup.posix(owner.profile / '.config') in data['owner_secrets']
    path = owner.base / 'policy' / 'policy.toml'
    text = path.read_text(encoding='utf-8')
    text = text.replace('upstream = "FILL-IN"', 'upstream = "none"\nendpoint = "http://127.0.0.1:9"')
    text = text.replace('model = "FILL-IN"', 'model = "stub-model"').replace('[relay.prices.FILL-IN]\n', '')
    text = text.replace('input_usd_per_mtok = -1\n', '').replace('output_usd_per_mtok = -1\n', '')
    path.write_text(text, encoding='utf-8')
    policy_mod.record(path)
    work = repo(owner.base / 'daily' / 'r', owner.environ, remote='https://forge.invalid/r.git')
    environ = {**owner.environ, 'PROGRAMDATA': str(tmp_path / 'programdata')}
    found = run.plan(path, owner.base / 'home', work, [], environ)
    assert 'name = t' in (found.home.git / 'global').read_text(encoding='utf-8')


def test_setup_refuses_a_clone_at_the_pinned_commit_with_local_changes(owner):
    found = owner.setup()
    manifest = found.clone / 'plugins' / 'alpha' / '.claude-plugin' / 'plugin.json'
    manifest.write_text(manifest.read_text(encoding='utf-8') + '\n', encoding='utf-8')
    with pytest.raises(setup.SetupError, match='local changes'):
        owner.setup()


def test_setup_refuses_a_clone_at_the_pinned_commit_with_an_untracked_file(owner):
    found = owner.setup()
    (found.clone / 'plugins' / 'alpha' / 'hooks.py').write_text('x = 1\n', encoding='utf-8')
    with pytest.raises(setup.SetupError, match='local changes'):
        owner.setup()


def test_setup_records_exactly_the_text_it_wrote(owner):
    owner.setup()
    path = owner.base / 'policy' / 'policy.toml'
    assert policy_mod.recorded_copy(path).read_bytes() == path.read_bytes()
