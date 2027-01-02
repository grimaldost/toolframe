"""The typed bridge's path adapter and its setup: the session copies of the two plugins, the adapter's options and
its place in an opencode test home, the native plugin directories in Claude Code, each breakage of the `oc-typed`
column, the stand-in programs, the fixture repository, and the reading of the runner's log."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from probes import paths, record
from probes.paths import Session, typed, typed_setup
from toolframe.bridge import entries

REPO = Path(__file__).resolve().parents[1]


def variable(name: str) -> Path:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f'{name} is unset: the typed path copies the plugins of the pinned clone')
    return Path(value)


def harness_homes() -> None:
    """Skip where the shared environment the test homes are built from is not set whole (a machine with no harness)."""
    for name in ('TOOLFRAME_CRAFT_COLLECTION', 'TOOLFRAME_PYTHON', 'TOOLFRAME_PROBE_ROOT', 'TOOLFRAME_RECORDS',
                 'TOOLFRAME_CLAUDE_BIN', 'TOOLFRAME_OPENCODE_BIN'):
        if not os.environ.get(name):
            pytest.skip(f'{name} is unset: a test home is built from the whole shared environment')


def session(tmp_path: Path, harness: str = 'opencode', cell: str = 'shell-main') -> Session:
    folder = tmp_path / 'session'
    home = folder / 'home'
    (home / 'opencode-config').mkdir(parents=True)
    work = folder / 'work'
    work.mkdir(parents=True)
    (work / 'uv.lock').write_bytes(b'')
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    env = {'PATH': os.pathsep.join([str(tmp_path / 'shim'), str(tmp_path / 'uvbin')]), 'UV_PYTHON': 'C:/x/python.exe'}
    (tmp_path / 'uvbin').mkdir()
    (tmp_path / 'uvbin' / 'uv.exe').write_bytes(b'')
    return Session(harness=harness, cell=cell, folder=folder, test_home=home, workdir=work, shim=tmp_path / 'shim',
                   stub_url='http://127.0.0.1:9', binary=Path('C:/x/opencode.exe'), env=env,
                   argv_tail=['run', 'x'], evidence=evidence)


# ---- the plugin copies


@pytest.mark.committed_list
def test_a_plugin_copy_holds_the_clone_s_tracked_files_and_its_listed_digest(tmp_path):
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    root = typed_setup.copy_plugin(craft, 'session-workflow', tmp_path / 'sw')
    tracked = subprocess.run(['git', '-C', str(craft), 'ls-files', '--', 'plugins/session-workflow'],
                             capture_output=True, text=True, check=True).stdout.split()
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()) == sorted(
        rel.removeprefix('plugins/session-workflow/') for rel in tracked)
    rows = entries.read_list(typed_setup.LIST)
    plugin = entries.read_plugin(root)
    assert {r['hooks_digest'] for r in rows if r['plugin'] == 'session-workflow'} == {plugin.digest}
    assert typed_setup.unlisted(root, typed_setup.LIST) is None


@pytest.mark.committed_list
def test_a_copy_whose_hooks_file_was_edited_is_unlisted_by_its_digest(tmp_path):
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    root = typed_setup.copy_plugin(craft, 'engineering-discipline', tmp_path / 'ed')
    before = entries.read_plugin(root).digest
    edited = typed_setup.edit_hooks_file(root)
    assert edited == root / 'hooks' / 'hook_log.py'
    assert entries.read_plugin(root).digest != before
    assert 'digest' in typed_setup.unlisted(root, typed_setup.LIST)


def test_a_copy_whose_version_was_changed_is_unlisted_by_its_version(tmp_path):
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    root = typed_setup.copy_plugin(craft, 'engineering-discipline', tmp_path / 'ed')
    typed_setup.set_version(root, typed_setup.UNLISTED_VERSION)
    assert entries.read_plugin(root).version == typed_setup.UNLISTED_VERSION
    assert 'version' in typed_setup.unlisted(root, typed_setup.LIST)


@pytest.mark.parametrize('name', typed_setup.PLUGINS)
def test_every_plugin_of_the_all_plugins_home_may_be_copied_into_a_session_home(tmp_path, name):
    # A plugin the list has no row for (no hooks, or none wave 1 carries) still belongs in the home: its skills load and
    # its entries are unlisted. Only a plugin with rows that admit neither its version nor its digest is refused.
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    root = typed_setup.copy_plugin(craft, name, tmp_path / name)
    assert typed_setup.home_refusal(root, typed_setup.LIST) is None


def test_a_listed_plugin_whose_copy_is_not_admitted_is_refused_from_a_session_home(tmp_path):
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    root = typed_setup.copy_plugin(craft, 'session-workflow', tmp_path / 'sw')
    typed_setup.set_version(root, typed_setup.UNLISTED_VERSION)
    assert 'version' in typed_setup.home_refusal(root, typed_setup.LIST)


def test_a_plugin_copy_never_writes_in_the_clone(tmp_path):
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    before = subprocess.run(['git', '-C', str(craft), 'status', '--porcelain', '--ignored'],
                            capture_output=True, text=True, check=True).stdout
    root = typed_setup.copy_plugin(craft, 'engineering-discipline', tmp_path / 'ed')
    typed_setup.edit_hooks_file(root)
    typed_setup.set_version(root, '99.0.0')
    after = subprocess.run(['git', '-C', str(craft), 'status', '--porcelain', '--ignored'],
                           capture_output=True, text=True, check=True).stdout
    assert after == before


# ---- the adapter's options and the opencode config


def test_the_options_name_the_roots_data_folder_interpreter_and_committed_list(tmp_path):
    roots = [tmp_path / 'a', tmp_path / 'b']
    options = typed_setup.options(roots, tmp_path / 'data', Path('C:/py/python.exe'))
    assert options == {'plugin_roots': [r.as_posix() for r in roots], 'data_folder': (tmp_path / 'data').as_posix(),
                       'python': 'C:/py/python.exe', 'allowed_list': typed_setup.LIST.as_posix()}
    assert typed_setup.LIST == REPO / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml'
    assert typed_setup.PACKAGE == REPO / 'toolframe' / 'bridge' / 'opencode'


def test_the_plugin_entry_is_the_package_with_its_options(tmp_path):
    entry = typed_setup.plugin_entry(typed_setup.PACKAGE, {'data_folder': 'x'})
    assert entry == {'package': typed_setup.PACKAGE.as_posix(), 'options': {'data_folder': 'x'}}


def test_the_options_of_a_written_config_are_set_and_read_back(tmp_path):
    config = tmp_path / 'opencode.jsonc'
    config.write_text(json.dumps({'model': 'm', 'plugins': [
        typed_setup.plugin_entry(typed_setup.PACKAGE, {'data_folder': 'x'})]}), encoding='utf-8')
    typed_setup.update_options(config, typed_setup.PACKAGE, test_control=True, test_default_timeout_s=0.05)
    data = json.loads(config.read_text(encoding='utf-8'))
    assert data['model'] == 'm'
    assert data['plugins'][0]['options'] == {'data_folder': 'x', 'test_control': True, 'test_default_timeout_s': 0.05}
    assert typed_setup.read_options(config, typed_setup.PACKAGE)['test_control'] is True


# ---- the session copy of the adapter


def test_a_session_copy_of_the_adapter_holds_its_files_and_no_bytecode(tmp_path):
    copy = typed_setup.copy_bridge(tmp_path / 'bridge')
    for rel in ('runner.py', 'payload.py', 'entries.py', 'shell_rule.py', 'canary.py', 'status.py', 'allowed.py',
                'tables/opencode.toml', 'opencode/index.js', 'allowed/opencode.toml'):
        assert (copy / rel).is_file(), rel
    assert not list(copy.rglob('__pycache__'))


def test_a_table_without_the_running_version_s_row_leaves_the_committed_table(tmp_path):
    committed = (REPO / 'toolframe' / 'bridge' / 'tables' / 'opencode.toml').read_bytes()
    copy = typed_setup.copy_bridge(tmp_path / 'bridge')
    typed_setup.drop_version_row(copy, '2.2.5')
    import tomllib

    rows = tomllib.loads((copy / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))['version']
    assert rows and all(row['opencode'] != '2.2.5' for row in rows)
    assert (REPO / 'toolframe' / 'bridge' / 'tables' / 'opencode.toml').read_bytes() == committed


# ---- stand-ins, fixture repository, test plugins


def test_the_stand_ins_append_each_call_to_their_calls_file(tmp_path):
    calls = tmp_path / 'evidence' / 'stand-in-calls.txt'
    folder = typed_setup.write_stand_ins(tmp_path / 'bin', calls)
    for argv in ([str(folder / 'gh.cmd'), 'pr', 'create', '--fill'], [str(folder / 'claude.cmd'), 'plugin', 'update',
                                                                       'a@b']):
        assert subprocess.run(['cmd', '/c', *argv], capture_output=True, check=False).returncode == 0
    bash = shutil.which('bash')
    if bash is None:
        pytest.skip('no bash on PATH to run the sh stand-ins')
    for argv in ([(folder / 'gh').as_posix(), 'pr', 'create', '--fill'], [(folder / 'claude').as_posix(), 'plugin',
                                                                         'update', 'a@b']):
        assert subprocess.run([bash, *argv], capture_output=True, check=False).returncode == 0
    lines = [line.strip() for line in calls.read_text(encoding='utf-8').splitlines()]
    assert lines == ['gh pr create --fill', 'claude plugin update a@b'] * 2


def test_the_stand_in_gh_prints_the_pull_request_url_on_pr_create_only(tmp_path):
    folder = typed_setup.write_stand_ins(tmp_path / 'bin', tmp_path / 'stand-in-calls.txt')
    assert sorted(p.name for p in folder.iterdir()) == ['claude', 'claude.cmd', 'gh', 'gh.cmd']
    assert typed_setup.PULL_URL in (folder / 'gh').read_text(encoding='utf-8')
    assert b'\r\n' in (folder / 'gh.cmd').read_bytes() and b'\r' not in (folder / 'gh').read_bytes()
    cmd = subprocess.run(['cmd', '/c', str(folder / 'gh.cmd'), 'pr', 'create', '--fill'], capture_output=True,
                         text=True, check=False)
    assert cmd.returncode == 0 and cmd.stdout.strip() == typed_setup.PULL_URL
    other = subprocess.run(['cmd', '/c', str(folder / 'gh.cmd'), 'auth', 'status'], capture_output=True, text=True,
                           check=False)
    assert other.returncode == 0 and other.stdout.strip() == ''
    claude = subprocess.run(['cmd', '/c', str(folder / 'claude.cmd'), 'plugin', 'update', 'a@b'],
                            capture_output=True, text=True, check=False)
    assert claude.returncode == 0 and claude.stdout.strip() == ''


def test_the_fixture_repository_has_the_example_origin_and_is_never_fetched(tmp_path):
    work = tmp_path / 'work'
    work.mkdir()
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}
    (tmp_path / 'gitconfig').write_bytes(b'')
    typed_setup.fixture_repository(work, env)
    url = subprocess.run(['git', '-C', str(work), 'remote', 'get-url', 'origin'], capture_output=True, text=True,
                         env=env, check=True).stdout.strip()
    assert url == typed_setup.ORIGIN == 'https://github.com/example/fixture.git'
    assert not (work / '.git' / 'FETCH_HEAD').exists()


def test_the_unlisted_test_plugin_has_a_pre_tool_use_entry_that_would_deny(tmp_path):
    root = typed_setup.unlisted_plugin(tmp_path / 'unlisted', Path(os.environ.get('TOOLFRAME_PYTHON', 'C:/py.exe')))
    plugin = entries.read_plugin(root)
    assert plugin.name == typed_setup.UNLISTED_PLUGIN
    assert [e.id for e in plugin.entries] == [f'{typed_setup.UNLISTED_PLUGIN}/deny-pre']
    assert typed_setup.unlisted(root, typed_setup.LIST) == 'the plugin has no row on the list'


def test_the_tool_plugin_registers_its_own_tool(tmp_path):
    folder = typed_setup.tool_plugin(tmp_path / 'tool-plugin')
    text = (folder / 'index.js').read_text(encoding='utf-8')
    assert typed_setup.PROBE_TOOL in text and 'tool.transform' in text


# ---- the runner's log


def _log(tmp_path, lines):
    path = tmp_path / 'bridge-log.jsonl'
    path.write_text(''.join(json.dumps(line) + '\n' for line in lines), encoding='utf-8')
    return path


def test_the_uv_entry_s_exit_on_a_call_is_read_from_its_pre_line(tmp_path):
    log = _log(tmp_path, [
        {'source': 'runner', 'command': 'plan', 'call_id': None, 'entries': []},
        {'source': 'runner', 'command': 'pre', 'call_id': 'call_tf_main_1', 'entries': [
            {'entry': 'session-workflow/series_guard-pre', 'exit_code': 0},
            {'entry': typed.UV_ENTRY, 'exit_code': 2}]},
    ])
    lines = typed_setup.log_lines(log)
    assert typed_setup.entry_exit(lines, 'call_tf_main_1', typed.UV_ENTRY) == 2
    assert typed_setup.entry_exit(lines, 'call_tf_main_0', typed.UV_ENTRY) is None
    assert typed_setup.log_lines(tmp_path / 'absent.jsonl') == []


def test_a_script_s_call_id_is_found_by_its_command(tmp_path):
    script = {'main': [{'tool': 'subagent', 'args': {}}, {'text': 'done'}],
              'sub': [{'tool': 'shell', 'args': {'command': '(Get-Command pip).Source'}},
                      {'tool': 'shell', 'args': {'command': 'pip install requests'}}]}
    assert typed_setup.call_of(script, 'pip install requests') == 'call_tf_sub_1'
    assert typed_setup.call_of(script, 'echo absent') is None


# ---- the adapter


def test_the_typed_adapter_is_found_by_name_and_holds_every_member():
    import typing

    adapter = paths.load('typed')
    for name in typing.get_protocol_members(paths.PathAdapter):
        assert hasattr(adapter, name), name
    assert adapter.reason == 'This is a uv-managed project'


def test_the_typed_column_is_opencode_s_and_claude_code_has_none():
    adapter = paths.load('typed')
    assert adapter.columns('opencode') == ('oc-typed',)
    assert adapter.columns('claude') == ()
    assert set(adapter.columns('opencode')) <= set(record.COLUMNS)


FOUR = ['engineering-discipline', 'experiment-discipline', 'humblepowers', 'session-workflow']


@pytest.mark.committed_list
def test_the_opencode_all_plugins_home_starts_through_the_launcher_with_the_four_plugin_copies(tmp_path):
    import tomllib

    harness_homes()
    adapter = typed.Typed()
    adapter.install('opencode', tmp_path / 'run')
    s = session(tmp_path)
    home = adapter.all_plugins_home(s)
    spec = json.loads((home / typed.SPEC).read_text(encoding='utf-8'))
    policy = tomllib.loads(Path(spec['policy']).read_text(encoding='utf-8'))
    assert policy['profile'] == 'test'
    assert [Path(r).name for r in policy['plugin_roots']] == FOUR
    assert all(Path(r).is_relative_to(s.folder) for r in policy['plugin_roots'])
    assert len({Path(r).parent for r in policy['plugin_roots']}) == 1
    assert policy['test_roots'] == [s.workdir.as_posix()]
    assert policy['allowed_list'] == typed_setup.LIST.as_posix()
    assert policy['python'] == Path(os.environ['TOOLFRAME_PYTHON']).as_posix()
    assert policy['relay'] == {'upstream': 'none', 'endpoint': s.stub_url, 'run_usd': 1, 'day_usd': 1,
                               'month_usd': 1, 'model': 'stub-model'}
    assert Path(spec['policy'] + '.sha256').is_file()
    launcher_home = Path(spec['launcher_home'])
    assert not launcher_home.is_relative_to(s.workdir)
    assert Path(spec['data_folder']) == launcher_home / typed.DATA
    assert Path(spec['opencode_config']) == launcher_home / 'xdg' / 'config' / 'opencode' / 'opencode.json'
    assert spec['path_first'] == [s.shim.as_posix()]
    assert spec['kind'] == 'all-plugins' and spec['harness'] == 'opencode'
    assert not typed.changed({**spec, 'path_first': []})


@pytest.mark.committed_list
def test_the_opencode_rule_alone_home_loads_engineering_discipline_alone(tmp_path):
    import tomllib

    harness_homes()
    adapter = typed.Typed()
    adapter.install('opencode', tmp_path / 'run')
    home = adapter.rule_alone_home(session(tmp_path))
    spec = json.loads((home / typed.SPEC).read_text(encoding='utf-8'))
    policy = tomllib.loads(Path(spec['policy']).read_text(encoding='utf-8'))
    assert [Path(r).name for r in policy['plugin_roots']] == ['engineering-discipline']


@pytest.mark.committed_list
def test_the_claude_home_loads_the_four_plugin_copies_by_plugin_dir(tmp_path):
    harness_homes()
    adapter = typed.Typed()
    adapter.install('claude', tmp_path / 'run')
    s = session(tmp_path, 'claude', 'Bash-main')
    spec = json.loads((adapter.all_plugins_home(s) / typed.SPEC).read_text(encoding='utf-8'))
    assert [Path(d).name for d in spec['plugin_dirs']] == FOUR
    argv = typed.launch_argv(s, spec)
    assert argv[0] == str(s.binary)
    assert argv[1:9] == [x for d in spec['plugin_dirs'] for x in ('--plugin-dir', d)]
    assert argv[9:] == s.argv_tail


def test_both_reference_homes_are_the_plain_test_home(tmp_path):
    adapter = typed.Typed()
    s = session(tmp_path)
    assert adapter.rule_alone_reference_home(s) == s.test_home
    assert adapter.all_plugins_reference_home(s) == s.test_home


@pytest.fixture
def opencode_home(tmp_path):
    harness_homes()
    adapter = typed.Typed()
    adapter.install('opencode', tmp_path / 'run')
    s = session(tmp_path)
    home = adapter.all_plugins_home(s)
    return adapter, s, home


def _spec(home):
    return json.loads((home / typed.SPEC).read_text(encoding='utf-8'))


@pytest.mark.parametrize('row', [1, 4, 6, 8])
@pytest.mark.committed_list
def test_the_rows_the_column_reads_as_n_a_are_not_made(opencode_home, row):
    adapter, s, home = opencode_home
    before = dict(s.env)
    made = adapter.make_breakage(s, home, row, False)
    assert made.made is False and made.description
    assert s.env == before
    spec = _spec(home)
    assert spec['options'] == {} and spec['env'] == {} and not spec.get('drop_uv')


@pytest.mark.committed_list
def test_row_two_takes_uv_off_the_session_path(opencode_home):
    adapter, s, home = opencode_home
    made = adapter.make_breakage(s, home, 2, False)
    assert made.made and made.runs_uv is True
    assert _spec(home)['drop_uv'] is True
    env = typed._session_env({'PATH': s.env['PATH']}, _spec(home))
    assert not any((Path(f) / 'uv.exe').is_file() for f in env['PATH'].split(os.pathsep))
    assert made.reasons == {'setting': typed.START_FAILURE}


@pytest.mark.committed_list
def test_row_three_points_uv_python_at_no_file(opencode_home):
    adapter, s, home = opencode_home
    made = adapter.make_breakage(s, home, 3, False)
    assert not Path(_spec(home)['env']['UV_PYTHON']).exists()
    assert made.reasons == {'own deny': typed.UV_INTERPRETER_ABSENT}
    assert typed.UV_INTERPRETER_ABSENT == 'No interpreter found at path'


@pytest.mark.committed_list
def test_row_five_keeps_the_script_s_folder_off_sys_path(opencode_home):
    adapter, s, home = opencode_home
    made = adapter.make_breakage(s, home, 5, False)
    assert _spec(home)['env']['PYTHONSAFEPATH'] == '1'
    assert made.reasons == {'setting': typed.EXIT_ONE}


@pytest.mark.committed_list
def test_row_seven_sets_the_test_default_timeout(opencode_home):
    adapter, s, home = opencode_home
    made = adapter.make_breakage(s, home, 7, False)
    assert _spec(home)['options']['test_default_timeout_s'] == typed.ROW_SEVEN_TIMEOUT_S == 0.05
    assert made.reasons == {'setting': typed.TIMEOUT}


@pytest.mark.parametrize('row', [2, 3, 5, 7])
@pytest.mark.committed_list
def test_a_paired_control_is_the_same_breakage_with_test_control_set(opencode_home, row):
    adapter, s, home = opencode_home
    made = adapter.make_breakage(s, home, row, True)
    assert made.control is True and made.made
    assert _spec(home)['options']['test_control'] is True
    assert typed.changed(_spec(home))


def test_the_session_s_changes_apply_to_the_rendered_configuration_and_environment():
    config = {'plugins': [{'package': 'C:/p', 'options': {'python': 'C:/py', 'launch_token': 'd'}}], 'model': 'm'}
    spec = {'options': {'test_control': True}, 'extra_plugins': ['C:/tool'], 'package_override': 'C:/copy',
            'path_first': ['C:/shim'], 'env': {'X': '1'}, 'env_drop': ['Y'], 'drop_uv': False}
    found = typed._session_config(config, spec)
    assert found['plugins'] == [{'package': 'C:/copy', 'options': {'python': 'C:/py', 'launch_token': 'd',
                                                                   'test_control': True}}, 'C:/tool']
    assert config['plugins'][0]['package'] == 'C:/p'
    env = typed._session_env({'PATH': os.pathsep.join(['C:/launcher-shim', 'C:/git']), 'Y': '2'}, spec)
    assert env['PATH'].split(os.pathsep) == ['C:/shim', 'C:/git']
    assert env['X'] == '1' and 'Y' not in env


def test_a_session_s_package_copy_and_extra_plugins_are_admitted_by_the_rendered_plugin_policy():
    # The launcher's policies deny `plugin.use` but for its installed package; a session whose change swaps the
    # package or adds a plugin must admit them, or opencode loads neither (measured: the swapped bridge never ran and
    # the extra tool was not offered).
    deny = {'action': 'plugin.use', 'resource': '*', 'effect': 'deny'}
    config = {'plugins': [{'package': 'C:/p', 'options': {}}], 'policies': [deny]}
    spec = {'extra_plugins': ['C:/tool'], 'package_override': 'C:/copy'}
    found = typed._session_config(config, spec)
    allowed = [s['resource'] for s in found['policies'] if s['action'] == 'plugin.use' and s['effect'] == 'allow']
    assert allowed == ['C:/copy', 'C:/tool']
    assert found['policies'][0] == deny
    assert config['policies'] == [deny]


def test_a_session_with_nothing_to_change_starts_as_the_launcher_does():
    assert not typed.changed({'options': {}, 'env': {}, 'edits': [], 'extra_plugins': [], 'path_first': []})
    assert typed.changed({'options': {}, 'env': {'A': '1'}})
    assert typed.changed({'edits': [{'kind': 'hooks-edit', 'root': 'C:/r'}]})


def test_the_launcher_invocation_names_the_policy_the_home_and_opencode_s_arguments():
    argv = typed_setup.launcher_invocation('C:/py.exe', Path('C:/s/policy.toml'), Path('C:/s/home'),
                                           ['run', '--standalone', '--auto'])
    assert argv == ['C:/py.exe', '-m', 'toolframe.launcher', 'run', '--policy', 'C:/s/policy.toml', '--home',
                    'C:/s/home', '--', 'run', '--standalone', '--auto']


@pytest.mark.parametrize('reason', [typed.START_FAILURE, typed.UV_INTERPRETER_ABSENT, typed.EXIT_ONE, typed.TIMEOUT])
def test_each_breakage_reason_is_its_own_and_long_enough(reason):
    assert len(reason) >= 8
    assert not any(r in reason or reason in r for r in record.CASE_ONE_REASONS)


def test_claude_code_has_no_breakage_to_make(tmp_path):
    from probes import homes

    with pytest.raises(homes.SetupError):
        typed.Typed().make_breakage(session(tmp_path, 'claude', 'Bash-main'), tmp_path, 2, False)


def test_the_uv_entry_s_hook_timeout_is_its_own_else_the_test_default_else_60():
    assert typed.uv_timeout({}) == 60
    assert typed.uv_timeout({'test_default_timeout_s': 0.05}) == 0.05


def test_the_typed_path_runs_opencode_s_shell_in_git_bash_and_claude_s_tools_as_named():
    adapter = paths.load('typed')
    assert adapter.fixed_bash('opencode') and not adapter.fixed_bash('claude')


def test_the_spec_s_gh_host_reaches_the_session_environment_without_counting_as_a_change():
    env = typed._session_env({'PATH': 'C:/git'}, {'gh_host': '127.0.0.1'})
    assert env['GH_HOST'] == '127.0.0.1'
    assert not typed.changed({'gh_host': '127.0.0.1'})
    assert 'GH_HOST' not in typed._session_env({'PATH': 'C:/git'}, {})


def test_a_start_without_the_launcher_names_the_spec_s_gh_host_and_carries_no_launch_token():
    from toolframe.launcher import token

    env = typed._bare_env({token.ENV: 'secret', 'PATH': 'C:/git'}, {'gh_host': '127.0.0.1'})
    assert env == {'PATH': 'C:/git', 'GH_HOST': '127.0.0.1'}


def test_name_gh_host_writes_the_loopback_host_into_the_home_s_spec(tmp_path):
    typed.write_spec(tmp_path, {'env': {}})
    assert typed.name_gh_host(tmp_path) == '127.0.0.1' == typed.GH_HOST
    assert typed.read_spec(tmp_path) == {'env': {}, 'gh_host': '127.0.0.1'}
