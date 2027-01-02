"""`toolframe setup`: the folders, the plugins cloned from a configurable source at the package's pinned commit,
their versions checked against the package's one table, a Python plugin's environment synced, and the policy written
with the paths setup discovers (secret files by path only, never read); an existing policy is never overwritten."""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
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


RG_BYTES = b'ripgrep stand-in, never run\n'
# The SHA-256 of the extracted rg.exe of ripgrep 15.1.0, measured on the file opencode 2.2.5 extracted.
EXTRACTED_RG_SHA256 = 'decdd4992f3f1b9a5ef9898f1b40ab16886d579d6516b4efd3d5eaa19364e408'


def real_ripgrep() -> Path:
    """A real ripgrep executable, from `TOOLFRAME_RIPGREP_BIN`; the test skips without it."""
    value = os.environ.get('TOOLFRAME_RIPGREP_BIN')
    if not value or not Path(value).is_file():
        pytest.skip('TOOLFRAME_RIPGREP_BIN names no ripgrep executable')
    return Path(value)


def on_path(owner: Owner, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    owner.environ['PATH'] = os.pathsep.join([str(folder), owner.environ['PATH']])
    return folder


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
        # The cache stand-in's hash is the pinned one, so setup takes it as opencode's copy.
        self.pins = {'source': 'https://forge.invalid/plugins.git', 'commit': commit, 'plugins': versions,
                     'ripgrep_sha256': hashlib.sha256(RG_BYTES).hexdigest(), 'ripgrep_version': '15.1.0'}
        self.base = self.profile / 'daily-use'
        self.python = tmp / 'py' / 'python.exe'
        self.opencode = tmp / 'bin' / 'opencode.exe'
        # No ripgrep on PATH unless a test puts one there, and a stand-in in a scratch copy of opencode's cache.
        self.environ['PATH'] = os.pathsep.join(p for p in self.environ.get('PATH', '').split(os.pathsep)
                                               if p and not any((Path(p) / f'rg{e}').is_file()
                                                                for e in ('.exe', '.cmd', '.bat', '.com')))
        self.environ.pop('XDG_CACHE_HOME', None)
        self.ripgrep_cache = tmp / 'opencode-cache' / 'opencode' / 'bin' / 'rg.exe'
        self.ripgrep_cache.parent.mkdir(parents=True)
        self.ripgrep_cache.write_bytes(RG_BYTES)

    def setup(self, **kwargs) -> setup.Result:
        kwargs.setdefault('source', str(self.source))
        kwargs.setdefault('ripgrep_cache', self.ripgrep_cache)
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
              out=out, source=str(owner.source), ripgrep_cache=owner.ripgrep_cache)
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
    text = text.replace('model = "FILL-IN"', 'model = "stub-model"').replace('[relay.prices."FILL-IN"]\n', '')
    text = text.replace('input_usd_per_mtok = -1\n', '').replace('output_usd_per_mtok = -1\n', '')
    text = text.replace('providers = ["FILL-IN"]\n', '')
    path.write_text(text, encoding='utf-8')
    policy_mod.record(path)
    work = repo(owner.base / 'daily' / 'r', owner.environ, remote='https://forge.invalid/r.git')
    environ = {**owner.environ, 'PROGRAMDATA': str(tmp_path / 'programdata')}
    found = run.plan(path, owner.base / 'home', work, [], environ)
    assert 'name = t' in (found.home.git / 'global').read_text(encoding='utf-8')
    # The ripgrep setup copied: checked against its hash, its folder on the session's PATH and protected.
    rg = owner.base / 'tools' / 'ripgrep' / 'rg.exe'
    assert found.policy.ripgrep == rg
    assert str(rg.parent) in found.env['PATH'].split(os.pathsep)
    assert setup.posix(rg.parent) in found.config['plugins'][0]['options']['protected_paths']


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


# ---- ripgrep for opencode's grep and glob: copied, never downloaded


def test_setup_copies_ripgrep_from_opencode_s_cache_into_its_tools_folder(owner):
    before = owner.ripgrep_cache.stat().st_mtime_ns
    owner.setup()
    copy = owner.base / 'tools' / 'ripgrep' / 'rg.exe'
    assert copy.read_bytes() == RG_BYTES
    data = owner.policy()
    assert data['ripgrep'] == setup.posix(copy)
    assert data['ripgrep_sha256'] == hashlib.sha256(RG_BYTES).hexdigest()
    # The owner's cache is only read.
    assert owner.ripgrep_cache.read_bytes() == RG_BYTES and owner.ripgrep_cache.stat().st_mtime_ns == before


def test_the_default_cache_is_opencode_s_under_the_owner_s_profile(owner):
    cached = owner.profile / '.cache' / 'opencode' / 'bin' / 'rg.exe'
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b'from the profile cache\n')
    owner.pins['ripgrep_sha256'] = hashlib.sha256(b'from the profile cache\n').hexdigest()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=io.StringIO(), source=str(owner.source))
    assert (owner.base / 'tools' / 'ripgrep' / 'rg.exe').read_bytes() == b'from the profile cache\n'


def test_without_the_cache_ripgrep_is_taken_from_path_by_absolute_entries_only(owner, tmp_path, monkeypatch):
    real = real_ripgrep()
    current = tmp_path / 'current'
    current.mkdir()
    (current / 'rg.exe').write_bytes(b'planted in the current folder\n')
    found = tmp_path / 'ripgrep-on-path'
    found.mkdir()
    shutil.copyfile(real, found / 'rg.exe')
    monkeypatch.chdir(current)
    owner.environ['PATH'] = os.pathsep.join(['.', str(found), owner.environ['PATH']])
    owner.environ.pop('NoDefaultCurrentDirectoryInExePath', None)
    owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert (owner.base / 'tools' / 'ripgrep' / 'rg.exe').read_bytes() == real.read_bytes()
    assert owner.policy()['ripgrep_sha256'] == hashlib.sha256(real.read_bytes()).hexdigest()


def test_with_no_ripgrep_found_setup_lists_it_as_left_and_names_none(owner, tmp_path):
    out = io.StringIO()
    found = setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python,
                      opencode_bin=owner.opencode, out=out, source=str(owner.source),
                      ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert not (owner.base / 'tools' / 'ripgrep' / 'rg.exe').exists()
    data = owner.policy()
    assert 'ripgrep' not in data and 'ripgrep_sha256' not in data
    (item,) = [line for line in found.left if line.startswith('ripgrep:')]
    assert 'grep and glob' in item and 'toolframe setup' in item
    assert 'ripgrep: opencode' in out.getvalue()[out.getvalue().index('left to you'):]


def test_a_ripgrep_on_path_inside_the_daily_roots_is_not_taken(owner, tmp_path):
    planted = owner.base / 'daily' / 'bin'
    planted.mkdir(parents=True)
    (planted / 'rg.exe').write_bytes(b'planted in a root\n')
    owner.environ['PATH'] = os.pathsep.join([str(planted), owner.environ['PATH']])
    found = owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert not (owner.base / 'tools' / 'ripgrep' / 'rg.exe').exists()
    assert any(line.startswith('ripgrep:') for line in found.left)


def test_setup_with_an_existing_policy_prints_the_ripgrep_lines_to_add(owner):
    path = owner.base / 'policy' / 'policy.toml'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'profile = "real"\n')
    out = io.StringIO()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=out, source=str(owner.source), ripgrep_cache=owner.ripgrep_cache)
    copy = owner.base / 'tools' / 'ripgrep' / 'rg.exe'
    text = out.getvalue()
    assert f'ripgrep = "{setup.posix(copy)}"' in text
    assert f'ripgrep_sha256 = "{hashlib.sha256(RG_BYTES).hexdigest()}"' in text
    assert path.read_bytes() == b'profile = "real"\n'


def test_setup_again_after_ripgrep_is_installed_prints_the_lines_to_add(owner, tmp_path):
    # The first setup found no ripgrep and wrote its policy without the field (the policy still names ripgrep in a
    # comment); once ripgrep is there, setup run again prints the lines to add.
    owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert 'ripgrep' not in owner.policy()
    before = (owner.base / 'policy' / 'policy.toml').read_bytes()
    out = io.StringIO()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=out, source=str(owner.source), ripgrep_cache=owner.ripgrep_cache)
    copy = owner.base / 'tools' / 'ripgrep' / 'rg.exe'
    text = out.getvalue()
    assert f'ripgrep = "{setup.posix(copy)}"' in text, text
    assert f'ripgrep_sha256 = "{hashlib.sha256(RG_BYTES).hexdigest()}"' in text, text
    assert (owner.base / 'policy' / 'policy.toml').read_bytes() == before


def test_setup_again_with_the_ripgrep_field_set_prints_no_lines(owner):
    owner.setup()
    assert 'ripgrep' in owner.policy()
    out = io.StringIO()
    setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=owner.opencode,
              out=out, source=str(owner.source), ripgrep_cache=owner.ripgrep_cache)
    assert 'add these lines' not in out.getvalue()


# ---- only a pinned cache copy, or a real ripgrep executable from PATH


def test_the_package_pins_the_extracted_ripgrep_hash_beside_opencode_s_version():
    table = pins_mod.load()
    assert table['ripgrep_sha256'] == EXTRACTED_RG_SHA256
    assert table['opencode'] == '2.2.5' and table['ripgrep_version'] == '15.1.0'
    text = ' '.join(pins_mod.TABLE.read_text(encoding='utf-8').split())
    assert 'measured on the file opencode extracted, not published by ripgrep' in text


def test_a_cache_copy_with_another_hash_is_not_pinned_and_is_left_with_the_reason(owner):
    owner.pins['ripgrep_sha256'] = EXTRACTED_RG_SHA256
    found = owner.setup()
    assert not (owner.base / 'tools' / 'ripgrep' / 'rg.exe').exists()
    assert 'ripgrep' not in owner.policy()
    (item,) = [line for line in found.left if line.startswith('ripgrep:')]
    assert setup.posix(owner.ripgrep_cache) in item and 'not the pinned SHA-256' in item


@pytest.mark.skipif(os.name != 'nt', reason='only Windows starts a .cmd by its bare name')
def test_an_rg_cmd_on_path_is_refused_and_left_with_the_reason(owner, tmp_path):
    folder = on_path(owner, tmp_path / 'ripgrep-on-path')
    (folder / 'rg.cmd').write_text('@echo ripgrep 99.0.0\r\n', encoding='ascii')
    found = owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert not (owner.base / 'tools' / 'ripgrep' / 'rg.exe').exists()
    assert 'ripgrep' not in owner.policy()
    (item,) = [line for line in found.left if line.startswith('ripgrep:')]
    assert 'rg.cmd' in item and 'not a real executable' in item


@pytest.mark.skipif(os.name != 'nt', reason='it copies a program of Windows')
def test_a_path_executable_that_is_not_ripgrep_is_refused_and_left_with_the_reason(owner, tmp_path):
    folder = on_path(owner, tmp_path / 'ripgrep-on-path')
    system = Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32' / 'whoami.exe'
    shutil.copyfile(system, folder / 'rg.exe')
    found = owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    assert not (owner.base / 'tools' / 'ripgrep' / 'rg.exe').exists()
    (item,) = [line for line in found.left if line.startswith('ripgrep:')]
    assert '--version' in item and 'ripgrep ' in item


def test_a_real_ripgrep_on_path_is_accepted_and_its_version_written_in_the_policy(owner, tmp_path):
    real = real_ripgrep()
    folder = on_path(owner, tmp_path / 'ripgrep-on-path')
    shutil.copyfile(real, folder / 'rg.exe')
    first = subprocess.run([str(real), '--version'], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL, check=True).stdout.splitlines()[0].strip()
    assert re.match(r'ripgrep \d', first)
    found = owner.setup(ripgrep_cache=tmp_path / 'no-cache' / 'rg.exe')
    copy = owner.base / 'tools' / 'ripgrep' / 'rg.exe'
    assert copy.read_bytes() == real.read_bytes()
    assert not any(line.startswith('ripgrep:') for line in found.left)
    text = (owner.base / 'policy' / 'policy.toml').read_text(encoding='utf-8')
    assert f'# {first}, ' in text
    assert owner.policy()['ripgrep'] == setup.posix(copy)
