"""The launcher's start checks and its render, read from `run.plan` without starting opencode: every refusal before
start, the session's environment, the plugin entry and the rendered permissions. Scratch folders only: the owner's
profile is a scratch folder named in the environment given to the plan."""

from __future__ import annotations

import os
import re
import json
import subprocess
import time
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT, git, git_env, plugin_root, repo, write_policy
from tests.processes import HANG_GUARD_S, process_gone
from toolframe.launcher import policy as policy_mod, render, run, token
from toolframe.launcher.policy import Refused

GIT_BASH = run.GIT_BASH
pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')


class Scratch:
    """A scratch layout: a probe root (the test roots), plugin roots under one parent, a home, a working folder,
    a scratch owner profile, and the environment the launcher would be started with."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.probes = tmp_path / 'probes'
        self.work = self.probes / 'work'
        self.work.mkdir(parents=True)
        self.home = tmp_path / 'home'
        self.plugins = tmp_path / 'install' / 'plugins'
        self.roots = [plugin_root(self.plugins, 'alpha'), plugin_root(self.plugins, 'beta')]
        self.profile = tmp_path / 'owner'
        self.profile.mkdir()
        self.program_data = tmp_path / 'programdata'
        self.program_data.mkdir()
        self.environ = {**git_env(tmp_path), 'USERPROFILE': str(self.profile), 'HOME': str(self.profile),
                        'APPDATA': str(self.profile / 'AppData' / 'Roaming'),
                        'LOCALAPPDATA': str(self.profile / 'AppData' / 'Local'), 'PROGRAMDATA': str(self.program_data),
                        'TOOLFRAME_OPENCODE_BIN': ROOT + '/Users/me/opencode.exe'}
        self.environ.pop('CLAUDE_CONFIG_DIR', None)
        self.environ.pop('PYTHONPYCACHEPREFIX', None)

    def test_policy(self, **fields) -> Path:
        base = {'profile': 'test', 'test_roots': [str(self.probes)], 'plugin_roots': [str(r) for r in self.roots]}
        return write_policy(self.tmp / 'policy.toml', {**base, **fields})

    def real_policy(self, relay: dict | None = None, record: bool = True, **fields) -> Path:
        daily = self.tmp / 'daily'
        daily.mkdir(exist_ok=True)
        base = {'profile': 'real', 'roots': [str(daily)], 'forbidden_roots': [str(self.tmp / 'documents')],
                'boundary': 'same-user', 'credential': 'none', 'opencode_bin': str(self.tmp / 'bin' / 'opencode.exe'),
                'plugin_roots': [str(r) for r in self.roots], 'hosts': ['git.example.invalid'],
                'python': str(self.tmp / 'python' / 'python.exe')}
        path = write_policy(self.tmp / 'policy.toml', {**base, **fields}, relay)
        if record:
            policy_mod.record(path)
        return path

    def plan(self, policy: Path, workdir: Path | None = None, **kwargs) -> run.Plan:
        """`run.plan`, with the home given back at once: these tests read the plan, and several plan one home in turn
        (a test of the home's lock calls `run.plan` itself)."""
        found = run.plan(policy, kwargs.pop('home', self.home), workdir or self.work, [], self.environ, **kwargs)
        found.release()
        return found


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def test_a_test_start_renders_the_home_and_its_plugin_entry(s):
    found = s.plan(s.test_policy())
    home = found.home
    assert home.config == s.home / 'xdg' / 'config' / 'opencode' / 'opencode.json' and home.config.is_file()
    assert home.rules.is_file()
    assert found.env['OPENCODE_DB'] == str(s.home / 'db' / 'opencode.db')
    (entry,) = found.config['plugins']
    assert entry['package'] == render.posix(render.PACKAGE)
    options = entry['options']
    assert options['launch_token'] == token.digest(found.env[token.ENV])
    assert (home.data / token.FILE).is_file()
    assert options['config_shell'] == '' and options['env_shell'] == str(GIT_BASH)
    assert 'real_guard' not in options


def test_the_session_environment_carries_the_fixed_shell_and_the_layer_switches(s):
    env = s.plan(s.test_policy()).env
    assert env['SHELL'] == str(GIT_BASH)
    for name in render.LAYERS_OFF + render.WATCHER_OFF:
        assert env[name] == '1', name
    assert env['PYTHONDONTWRITEBYTECODE'] == '1'
    assert 'SESSION_WORKFLOW_GOVERNED_HOME' not in env
    assert not [k for k in env if k.upper().startswith('OPENCODE_CONFIG') and k.upper() != 'OPENCODE_CONFIG_PROJECT_DISABLE']


def test_an_inherited_bytecode_prefix_and_config_variables_never_reach_opencode(s):
    s.environ.update(PYTHONPYCACHEPREFIX=str(s.tmp / 'prefix'), OPENCODE_CONFIG_CONTENT='{}',
                     SESSION_WORKFLOW_GOVERNED_HOME=str(s.probes / 'claude'), PYTHONDONTWRITEBYTECODE='')
    for found in (s.plan(s.test_policy()), Scratch.plan(s, s.real_policy(), home=s.tmp / 'realhome',
                                                       workdir=s.tmp / 'daily')):
        assert 'PYTHONPYCACHEPREFIX' not in found.env
        assert 'OPENCODE_CONFIG_CONTENT' not in found.env
        assert 'SESSION_WORKFLOW_GOVERNED_HOME' not in found.env
        assert found.env['PYTHONDONTWRITEBYTECODE'] == '1'


def test_the_session_temporary_folder_is_fresh_per_start_and_inside_the_allowed_roots(s):
    first = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    second = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    for found in (first, second):
        for name in ('TEMP', 'TMP', 'TMPDIR'):
            assert found.env[name] == str(found.home.tmp)
        assert render.posix(found.home.tmp) in found.config['plugins'][0]['options']['allowed_roots']
        assert found.home.tmp.is_dir() and not any(found.home.tmp.iterdir())
    assert first.home.tmp != second.home.tmp


def test_the_test_profile_keeps_the_test_home_s_claude_config(s):
    env = s.plan(s.test_policy()).env
    assert Path(env['CLAUDE_CONFIG_DIR']).is_relative_to(s.home)


def test_the_real_profile_governs_the_owner_s_claude_home(s):
    env = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert env['CLAUDE_CONFIG_DIR'] == str(s.profile / '.claude')
    s.environ['CLAUDE_CONFIG_DIR'] = str(s.tmp / 'scratch-claude')
    env = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert env['CLAUDE_CONFIG_DIR'] == str(s.tmp / 'scratch-claude')


# ---- refusals before start, test profile


def test_a_working_folder_outside_the_test_roots_is_refused(s):
    outside = s.tmp / 'outside'
    outside.mkdir()
    with pytest.raises(Refused, match='outside the test roots'):
        s.plan(s.test_policy(), workdir=outside)


def test_a_work_tree_outside_the_test_roots_with_no_push_capable_remote_is_refused(s):
    outside = repo(s.tmp / 'outside', s.environ)
    with pytest.raises(Refused, match='outside the test roots'):
        s.plan(s.test_policy(), workdir=outside)


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_the_canary_copy_routes_every_typed_call_to_the_runner(s, profile):
    # The canary rule lives in the runner; with no listed entry watching `shell`, only the guarded routing sends the
    # canary's calls there. The session's own entry is left as rendered.
    if profile == 'test':
        found = s.plan(s.test_policy())
    else:
        (s.profile / '.claude').mkdir(exist_ok=True)
        found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    options = run.canary_config(found)['plugins'][0]['options']
    assert options['real_guard'] is True
    for folder in ('work', 'tmp'):
        assert render.posix(found.home.canary / folder) in options['allowed_roots']
    assert found.config['plugins'][0]['options'].get('real_guard', False) is (profile == 'real')


def test_a_change_during_the_canary_stops_the_canary_and_the_start(s, monkeypatch, capsys):
    # The watch's baseline is the state before the canary: a write while the canary runs (a slow plugin set can keep
    # it running for tens of seconds) sets the abort the canary is handed, while the canary still runs, and the
    # session's opencode never starts. The stand-in canary runs until that abort is set, or fails when its hang
    # guard expires first.
    found = s.plan(s.test_policy())
    seen = {}

    def slow_canary(**kw):
        found.home.rules.write_text('a new rule', encoding='utf-8')
        abort = kw.get('abort')
        seen['aborted'] = abort is not None and abort.wait(HANG_GUARD_S)
        if seen['aborted']:
            return {'ok': False, 'stopped': True, 'reason': 'the watch stopped the canary'}
        return {'ok': True}

    def no_session(*a, **kw):
        raise AssertionError('the session started')

    monkeypatch.setattr(run.canary, 'run', slow_canary)
    monkeypatch.setattr(run.subprocess, 'Popen', no_session)
    code = run.start(found)
    assert seen['aborted'] is True, f'the watch did not stop the canary within the {HANG_GUARD_S:g} s hang guard'
    assert code == run.EXIT_STOPPED
    assert 'launcher: stopped:' in capsys.readouterr().err


def test_a_failed_canary_refuses_the_start_and_opencode_never_starts(s, monkeypatch):
    found = s.plan(s.test_policy())
    stopped = []

    def no_session(*a, **kw):
        raise AssertionError('the session started')

    real_watched = run.watched

    def watched(plan):
        watch = real_watched(plan)
        real_stop = watch.stop
        watch.stop = lambda: (stopped.append('watch'), real_stop())
        return watch

    monkeypatch.setattr(run, 'watched', watched)
    monkeypatch.setattr(run.canary, 'run', lambda **kw: {'ok': False, 'reason': 'the canary saw the first call run'})
    monkeypatch.setattr(run.subprocess, 'Popen', no_session)
    with pytest.raises(Refused, match='the canary saw the first call run'):
        run.start(found)
    assert stopped == ['watch']


class Session:
    """A stand-in for the session's opencode: it runs until `canary.kill_tree` kills it, or ends by itself with exit
    code 0 once the hang guard expires (so a start that never stops it fails instead of hanging)."""

    def __init__(self) -> None:
        self.killed = False
        self.pid = 0
        self.ends = time.monotonic() + HANG_GUARD_S

    def wait(self, timeout=None):
        if self.killed or time.monotonic() > self.ends:
            return 1 if self.killed else 0
        time.sleep(min(timeout or 0.0, 0.25))
        raise subprocess.TimeoutExpired('opencode', timeout)


def test_a_change_during_the_session_kills_opencode_and_stops_the_start(s, monkeypatch, capsys):
    found = s.plan(s.test_policy())
    session = Session()

    def popen(*a, **kw):
        # The session changes a file the launcher rendered, once it runs.
        found.home.rules.write_text('a rule the session wrote', encoding='utf-8')
        return session

    def kill_tree(proc):
        assert proc is session
        session.killed = True

    monkeypatch.setattr(run.canary, 'run', lambda **kw: {'ok': True})
    monkeypatch.setattr(run.canary, 'kill_tree', kill_tree)
    monkeypatch.setattr(run.subprocess, 'Popen', popen)
    code = run.start(found)
    assert session.killed, f'the session ran on after the change, until the {HANG_GUARD_S:g} s hang guard'
    assert code == run.EXIT_STOPPED
    assert 'launcher: stopped:' in capsys.readouterr().err
    launch = json.loads((found.home.run / 'launch.json').read_text(encoding='utf-8'))
    assert 'agents.md' in launch['stopped'].lower() and 'exit_code' not in launch


@pytest.mark.parametrize('where', ['bridge', 'plugin-root', 'system-folder'])
def test_the_start_watches_the_bridge_the_plugin_roots_and_opencode_s_system_folder(s, monkeypatch, where):
    # The bridge folder is a scratch one here, so the test never writes in the repository's.
    found = s.plan(s.test_policy())
    bridge = s.tmp / 'bridge'
    (bridge / 'opencode').mkdir(parents=True)
    (bridge / 'runner.py').write_text('# the runner\n', encoding='utf-8')
    monkeypatch.setattr(run, 'BRIDGE', bridge)
    watch = run.watched(found)
    assert watch.check() is None
    target = {'bridge': bridge / 'opencode' / 'index.js', 'plugin-root': s.roots[1] / 'hooks' / 'hooks.json',
              'system-folder': s.program_data / 'opencode' / 'opencode.json'}[where]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('{}', encoding='utf-8')
    change = watch.check()
    # The first difference named: the new file, or the new folder that holds it.
    assert change is not None and str(target.relative_to(s.tmp).parts[0]).lower() in change.lower(), change
    assert target.parent.name.lower() in change.lower(), change


def test_the_canary_kills_its_opencode_when_aborted(tmp_path):
    # The stand-in opencode is a command file whose Python child writes its process id, sleeps 20 s and only then
    # writes its marker. The abort is set once the child has started; once the child has ended, the marker is absent.
    import sys
    import threading

    from toolframe.launcher import canary

    pid_file, marker = tmp_path / 'opencode.pid', tmp_path / 'slept-out.txt'
    script = tmp_path / 'slow.py'
    script.write_text(f'import os, pathlib, time\n'
                      f'pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n'
                      f'time.sleep(20)\n'
                      f'pathlib.Path({str(marker)!r}).write_text("slept out")\n', encoding='utf-8')
    binary = tmp_path / 'slow.cmd'
    binary.write_text(f'@"{sys.executable}" -I "{script}"\r\n', encoding='utf-8')
    config = {'providers': {'stub': {'settings': {}}}}
    abort = threading.Event()

    def abort_once_started():
        # A hang guard only: should the child never start, the abort still comes, and the test fails below.
        deadline = time.monotonic() + HANG_GUARD_S
        while not pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        abort.set()

    threading.Thread(target=abort_once_started, daemon=True).start()
    result = canary.run(binary=binary, config=config, folder=tmp_path / 'canary', env=dict(os.environ),
                        model='stub-model', write_config=lambda path, c: path.write_text(json.dumps(c)), abort=abort)
    assert result['ok'] is False and result.get('stopped') is True, result
    assert pid_file.is_file(), 'the stand-in opencode never started'
    pid = int(pid_file.read_text())
    assert process_gone(pid), f"the canary's opencode child (pid {pid}) still ran {HANG_GUARD_S:g} s after the abort"
    assert not marker.exists(), "the canary's opencode child was not killed: it slept out and wrote its marker"


def test_the_test_session_finds_node_as_the_launcher_does(s):
    # Skill scripts run under node as under python; the test session's PATH carries node's folder when the
    # launcher's PATH has one, and none otherwise.
    import shutil

    found = s.plan(s.test_policy())
    where = shutil.which('node', path=found.env['PATH'])
    launcher = shutil.which('node', path=s.environ.get('PATH'))
    if launcher is None:
        assert where is None
    else:
        assert where and Path(where).parent == Path(launcher).parent


def test_a_registration_left_in_the_state_folder_is_cleared_at_render(s):
    # opencode's background-service registration (<state>/opencode/service.json) from an earlier session in a reused
    # home does not survive the render.
    left = s.home / 'xdg' / 'state' / 'opencode' / 'service.json'
    left.parent.mkdir(parents=True)
    left.write_text('{"id": "x", "password": "p", "pid": 1, "url": "http://127.0.0.1:28894", "version": "2.2.5"}',
                    encoding='utf-8')
    s.plan(s.test_policy())
    assert not left.exists()


def test_the_rules_file_is_rendered_fresh_at_every_start(s):
    found = s.plan(s.test_policy())
    found.home.rules.write_text('a rule left by an earlier session', encoding='utf-8')
    again = s.plan(s.test_policy())
    assert again.home.rules.read_text(encoding='utf-8') == ''


@pytest.mark.parametrize('extra', ['opencode.jsonc', 'plugin/x.js', 'config.json'])
def test_an_extra_entry_in_a_reused_home_s_configuration_folder_refuses_the_start_and_is_kept(s, extra):
    # opencode reads every configuration file and plugin in that folder; one the launcher did not render must not
    # enter the next session, nor the watch's baseline, unseen.
    found = s.plan(s.test_policy())
    left = found.home.config_dir / extra
    left.parent.mkdir(parents=True, exist_ok=True)
    left.write_text('{"plugins": []}', encoding='utf-8')
    with pytest.raises(Refused, match=re.escape(extra.split('/')[0])):
        s.plan(s.test_policy())
    assert left.read_text(encoding='utf-8') == '{"plugins": []}'


def test_a_second_normal_start_over_one_home_is_accepted(s):
    first = s.plan(s.test_policy())
    second = s.plan(s.test_policy())
    assert first.home.dir == second.home.dir and first.home.run_id != second.home.run_id
    assert sorted(p.name for p in second.home.config_dir.iterdir()) == ['AGENTS.md', 'opencode.json', 'service.json']


def test_a_second_start_in_a_home_whose_session_runs_is_refused_and_leaves_that_session_s_files(s):
    # The first plan holds the home as its session would, until its start ends. A second start in that home (a
    # second terminal) is refused before it removes the adapter's options file or rewrites any file of the home.
    policy = s.test_policy()
    first = run.plan(policy, s.home, s.work, [], s.environ)
    first.home.options.write_text('{"written": "by the adapter"}', encoding='utf-8')
    kept = {path: path.read_bytes() for path in (first.home.options, first.home.config, first.home.rules,
                                                 first.home.git / 'config')}
    with pytest.raises(Refused, match='another start holds the home'):
        run.plan(policy, s.home, s.work, [], s.environ)
    assert {path: path.read_bytes() for path in kept} == kept
    first.release()
    assert run.plan(policy, s.home, s.work, [], s.environ).home.dir == first.home.dir


def test_the_home_is_free_again_once_the_start_ends(s, monkeypatch):
    found = run.plan(s.test_policy(), s.home, s.work, [], s.environ)

    class Done:
        def wait(self, timeout=None):
            return 0

    with monkeypatch.context() as patched:
        patched.setattr(run.canary, 'run', lambda **kw: {'ok': True})
        patched.setattr(run.subprocess, 'Popen', lambda *a, **kw: Done())
        assert run.start(found) == 0
    assert run.plan(s.test_policy(), s.home, s.work, [], s.environ).home.dir == found.home.dir


def test_a_home_outside_the_test_roots_is_accepted(s):
    # The test roots bound working folders and roots, not the launcher's rendered home.
    found = s.plan(s.test_policy(), home=s.tmp / 'elsewhere-home')
    assert found.home.dir == s.tmp / 'elsewhere-home'


def test_a_governed_home_outside_the_test_roots_is_refused(s):
    s.environ['SESSION_WORKFLOW_GOVERNED_HOME'] = str(s.tmp / 'elsewhere-claude')
    with pytest.raises(Refused, match='SESSION_WORKFLOW_GOVERNED_HOME'):
        s.plan(s.test_policy())


def test_the_home_pre_renders_opencode_s_service_settings_with_the_background_service_off(s):
    # Measured on 2.2.5: without it, `run` starts a background `serve --service` that outlives the session, on a
    # fixed port, and writes a random password into this file mid-session.
    found = s.plan(s.test_policy())
    path = found.home.config_dir / 'service.json'
    assert json.loads(path.read_text(encoding='utf-8')) == {'disabled': True}
    path.write_text('{"password": "x"}', encoding='utf-8')
    again = s.plan(s.test_policy())
    assert json.loads((again.home.config_dir / 'service.json').read_text(encoding='utf-8')) == {'disabled': True}


def test_a_work_tree_with_a_push_capable_remote_is_refused(s):
    work = repo(s.probes / 'repo', s.environ, remote='https://example.invalid/o/r.git')
    with pytest.raises(Refused, match='can push'):
        s.plan(s.test_policy(), workdir=work)


@pytest.mark.parametrize('name', ['opencode.json', 'opencode.jsonc', '.opencode/plugin/x.js', '.opencode/opencode.json',
                                  '.opencode/agent/x.md'])
@pytest.mark.parametrize('where', ['work', 'above'])
def test_a_project_configuration_in_the_working_folder_or_above_is_refused(s, name, where):
    folder = s.work if where == 'work' else s.probes
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('{"permissions": []}', encoding='utf-8')
    with pytest.raises(Refused, match='project configuration'):
        s.plan(s.test_policy())


def test_the_system_configuration_folder_present_is_refused(s):
    (s.program_data / 'opencode').mkdir()
    with pytest.raises(Refused, match='system configuration'):
        s.plan(s.test_policy())


def test_git_bash_that_is_not_a_regular_file_is_refused(s):
    folder = s.tmp / 'bash.exe'
    folder.mkdir()
    with pytest.raises(Refused, match='not a regular file'):
        s.plan(s.test_policy(), git_bash=folder)
    with pytest.raises(Refused, match='absent'):
        s.plan(s.test_policy(), git_bash=s.tmp / 'missing' / 'bash.exe')


def test_plugin_roots_under_more_than_one_parent_are_refused(s):
    other = plugin_root(s.tmp / 'other-parent', 'gamma')
    with pytest.raises(Refused, match='one parent'):
        s.plan(s.test_policy(plugin_roots=[str(s.roots[0]), str(other)]))


@pytest.mark.skipif(os.name != 'nt', reason='junctions are a Windows form')
def test_junctions_under_a_plugin_root_refuse_the_start_and_leave_their_targets_intact(s):
    import _winapi

    first, second = s.tmp / 'first', s.tmp / 'second'
    for target, inner in ((first, '__pycache__'), (second, 'x')):
        (target / inner).mkdir(parents=True)
        (target / inner / 'sentinel.txt').write_text('keep', encoding='utf-8')
    _winapi.CreateJunction(str(first), str(s.roots[0] / 'linked'))
    (s.roots[1] / 'hooks').mkdir()
    _winapi.CreateJunction(str(second), str(s.roots[1] / 'hooks' / '__pycache__'))
    with pytest.raises(Refused, match='reparse point'):
        s.plan(s.test_policy())
    assert (first / '__pycache__' / 'sentinel.txt').read_text(encoding='utf-8') == 'keep'
    assert (second / 'x' / 'sentinel.txt').read_text(encoding='utf-8') == 'keep'


def test_a_planted_pyc_under_a_plugin_root_is_removed_before_the_start(s):
    planted = s.roots[0] / 'hooks' / '__pycache__' / 'gate.cpython-314.pyc'
    planted.parent.mkdir(parents=True)
    planted.write_bytes(b'planted')
    found = s.plan(s.test_policy())
    assert not planted.parent.exists()
    assert planted.parent in found.removed


# ---- the real profile


def test_a_real_start_under_a_forbidden_root_is_refused_in_a_work_tree(s):
    forbidden = repo(s.tmp / 'daily' / 'documents-copy', s.environ, remote='http://127.0.0.1:9/r.git')
    with pytest.raises(Refused, match='forbidden root'):
        s.plan(s.real_policy(forbidden_roots=[str(forbidden)]), home=s.tmp / 'realhome', workdir=forbidden)


def test_a_real_start_outside_the_roots_is_refused_in_a_work_tree(s):
    outside = repo(s.tmp / 'outside', s.environ, remote='http://127.0.0.1:9/r.git')
    with pytest.raises(Refused, match='outside the roots'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=outside)


def test_a_real_start_with_a_push_capable_loopback_remote_is_accepted(s):
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote='http://127.0.0.1:9/r.git')
    found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=work)
    assert found.repositories[0]['remotes'] == {'origin': True}


@pytest.mark.parametrize('field', ['key_file', 'opencode_bin', 'token_file', 'git_global_config'])
def test_a_protected_path_inside_a_root_is_refused_naming_it(s, field):
    inside = s.tmp / 'daily' / f'{field}.txt'
    inside.parent.mkdir(exist_ok=True)
    inside.write_text('x', encoding='utf-8')
    if field == 'key_file':
        path = s.real_policy(relay={'upstream': 'https://provider.example.invalid/api', 'key_file': str(inside),
                                        'prices': {'stub-model': {'input_usd_per_mtok': 1.0, 'output_usd_per_mtok': 2.0}}})
    elif field == 'token_file':
        path = s.real_policy(credential='token', token_file=str(inside), hosts=['127.0.0.1'])
    else:
        path = s.real_policy(**{field: str(inside)})
    with pytest.raises(Refused, match=f'protected path .*{field}'):
        s.plan(path, home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


def test_a_root_under_a_protected_path_is_refused(s):
    s.roots = [plugin_root(s.tmp / 'daily' / 'plugins', 'alpha')]
    skills = s.roots[0] / 'skills'
    skills.mkdir()
    with pytest.raises(Refused, match='root .* lies under the protected path'):
        s.plan(s.real_policy(roots=[str(skills)]), home=s.tmp / 'realhome', workdir=skills)


@pytest.mark.parametrize('where', ['forbidden', 'secret'])
def test_plugin_roots_under_a_forbidden_root_or_an_owner_secret_are_refused(s, where):
    parent = s.tmp / 'documents' / 'plugins' if where == 'forbidden' else s.profile / '.claude' / 'plugins'
    s.roots = [plugin_root(parent, 'alpha')]
    with pytest.raises(Refused, match='forbidden root or an owner secret'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


def test_a_feedback_targets_file_outside_the_roots_is_refused(s):
    with pytest.raises(Refused, match='feedback_targets_file'):
        s.plan(s.real_policy(feedback_targets_file=str(s.tmp / 'targets.toml')), home=s.tmp / 'realhome',
               workdir=s.tmp / 'daily')


def test_the_feedback_targets_file_is_named_in_the_session_and_unset_when_absent(s):
    inside = s.tmp / 'daily' / 'feedback-targets.toml'
    found = s.plan(s.real_policy(feedback_targets_file=str(inside)), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert found.env['FEEDBACK_TARGETS_FILE'] == str(inside)
    found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert 'FEEDBACK_TARGETS_FILE' not in found.env


@pytest.mark.parametrize('mode', ['token', 'owner'])
def test_token_and_owner_with_a_host_that_is_not_loopback_are_refused(s, mode):
    extra = ({'token_file': str(s.tmp / 'token.txt')} if mode == 'token'
             else {'git_global_config': str(s.tmp / 'g'), 'git_system_config': str(s.tmp / 'g')})
    (s.tmp / 'token.txt').write_text('scratch-token', encoding='utf-8')
    (s.tmp / 'g').write_text('', encoding='utf-8')
    with pytest.raises(Refused, match='not a loopback host'):
        s.plan(s.real_policy(credential=mode, hosts=['github.example.invalid'], **extra), home=s.tmp / 'realhome',
               workdir=s.tmp / 'daily')


def test_none_sets_the_markers_and_closes_every_credential_channel(s):
    s.environ.update(GITHUB_TOKEN='ghp_owner', SSH_AUTH_SOCK='x', GIT_SSH='plink', GH_ENTERPRISE_TOKEN='owner-value')
    env = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert env['GH_TOKEN'] == 'toolframe-none' == env['GH_ENTERPRISE_TOKEN']
    for name in ('GITHUB_TOKEN', 'SSH_AUTH_SOCK', 'GIT_SSH'):
        assert name not in env
    assert env['GIT_CONFIG_NOSYSTEM'] == '1' and env['GIT_TERMINAL_PROMPT'] == '0' and env['GCM_INTERACTIVE'] == 'never'
    assert (env['GIT_CONFIG_COUNT'], env['GIT_CONFIG_KEY_0'], env['GIT_CONFIG_VALUE_0']) == ('1', 'credential.helper', '')
    assert Path(env['GIT_ASKPASS']).name == 'false.exe' and env['SSH_ASKPASS'] == env['GIT_ASKPASS']
    # git runs GIT_SSH_COMMAND through the shell, so a path with a space is quoted (measured: unquoted, the shell
    # split `C:/Program Files/...` and ran nothing).
    assert env['GIT_SSH_COMMAND'] == f'"{render.posix(Path(env["GIT_ASKPASS"]))}"'
    done = subprocess.run(['sh', '-c', env['GIT_SSH_COMMAND'] + ' git@example.invalid'], capture_output=True, text=True,
                          env=env, timeout=60)
    assert done.returncode != 0 and 'No such file' not in done.stderr
    assert Path(env['GH_CONFIG_DIR']).is_relative_to(s.tmp / 'realhome')


def test_token_passes_the_scratch_token_to_gh_and_its_helper_at_command_scope(s):
    (s.tmp / 'token.txt').write_text('scratch-token-value\n', encoding='utf-8')
    env = s.plan(s.real_policy(credential='token', token_file=str(s.tmp / 'token.txt'), hosts=['127.0.0.1']),
                 home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert env['GH_TOKEN'] == 'scratch-token-value' == env['GH_ENTERPRISE_TOKEN']
    assert (env['GIT_CONFIG_COUNT'], env['GIT_CONFIG_VALUE_0']) == ('2', '')
    assert env['GIT_CONFIG_KEY_1'] == 'credential.helper' and 'token-helper' in env['GIT_CONFIG_VALUE_1']


def test_owner_passes_no_gh_token_and_the_policy_s_system_configuration(s):
    (s.tmp / 'g').write_text('', encoding='utf-8')
    (s.tmp / 'system').write_text('', encoding='utf-8')
    env = s.plan(s.real_policy(credential='owner', git_global_config=str(s.tmp / 'g'),
                               git_system_config=str(s.tmp / 'system'), hosts=['127.0.0.1']),
                 home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert 'GH_TOKEN' not in env and 'GH_ENTERPRISE_TOKEN' not in env
    assert 'GIT_CONFIG_NOSYSTEM' not in env and env['GIT_CONFIG_SYSTEM'] == str(s.tmp / 'system')


def test_a_tilde_signing_key_in_the_included_file_is_rendered_under_the_owner_s_profile(s):
    (s.tmp / 'g').write_text('[user]\n\tsigningkey = ~/.ssh/signing.pub\n', encoding='utf-8')
    found = s.plan(s.real_policy(git_global_config=str(s.tmp / 'g')), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    value = git(['config', '--get', 'user.signingkey'], s.tmp / 'daily', found.env).strip()
    assert value == render.posix(s.profile) + '/.ssh/signing.pub'


def test_a_policy_named_host_is_in_no_proxy(s):
    env = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert 'git.example.invalid' in env['NO_PROXY'].split(',')


def test_the_real_plugin_entry_carries_the_guard_options(s):
    found = s.plan(s.real_policy(model_clients=['other-client']), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    options = found.config['plugins'][0]['options']
    assert options['real_guard'] is True
    assert render.posix(s.tmp / 'documents') in options['forbidden_roots']
    assert render.posix(found.home.db.parent) in options['forbidden_roots']
    assert render.posix(s.profile / '.local' / 'share' / 'opencode') in options['forbidden_roots']
    assert render.posix(s.tmp / 'daily') in options['allowed_roots']
    assert render.posix(s.tmp / 'policy.toml') in options['protected_paths']
    assert render.posix(s.tmp / 'policy.toml.sha256') in options['protected_paths']
    assert options['model_clients'] == ['other-client']


def test_a_secret_name_in_the_session_environment_is_refused_and_the_markers_are_exempt():
    with pytest.raises(Refused, match='OTHER_TOKEN'):
        render.check_secret_names({'OTHER_TOKEN': 'x'}, set())
    render.check_secret_names({'GH_TOKEN': render.NONE_MARKER, 'GH_ENTERPRISE_TOKEN': render.NONE_MARKER,
                               'GH_CONFIG_DIR': 'x', 'STUB_API_KEY': render.FAKE_KEY}, {'GH_TOKEN', 'GH_ENTERPRISE_TOKEN'})


# ---- the rendered permissions (opencode's wildcard rule, the last match winning)


@pytest.fixture
def rules(s):
    (s.profile / '.claude').mkdir()
    found = s.plan(s.real_policy(owner_secrets=[str(s.tmp / 'elsewhere' / 'secret-notes')]), home=s.tmp / 'realhome',
                   workdir=s.tmp / 'daily')
    return found, found.config['permissions']


def effect(permissions, action, path) -> str | None:
    return render.decide(permissions, action, render.posix(path) if isinstance(path, Path) else path)


def test_external_directory_is_denied_outside_the_roots_and_allowed_inside(rules, s):
    found, permissions = rules
    assert effect(permissions, 'external_directory', s.tmp / 'elsewhere' / 'x') == 'deny'
    assert effect(permissions, 'external_directory', s.tmp / 'daily' / 'x') == 'allow'
    assert effect(permissions, 'external_directory', s.roots[0] / 'skills' / 'x') == 'allow'
    assert effect(permissions, 'external_directory', found.home.tmp / 'x') == 'allow'
    assert effect(permissions, 'external_directory', s.profile / '.claude' / 'feedback-targets.toml') == 'deny'


def test_a_read_under_a_plugin_root_is_allowed_and_an_edit_there_denied(rules, s):
    _, permissions = rules
    assert effect(permissions, 'read', s.roots[0] / 'skills' / 's' / 'SKILL.md') == 'allow'
    assert effect(permissions, 'edit', s.roots[0] / 'hooks' / 'x.py') == 'deny'


def test_writes_under_forbidden_roots_protected_paths_and_the_adapter_s_folders_are_denied(rules, s):
    found, permissions = rules
    for path in (s.tmp / 'documents' / 'x', s.tmp / 'policy.toml', found.home.data / 'x',
                 render.BRIDGE / 'runner.py', found.home.db, s.profile / '.local' / 'share' / 'opencode' / 'opencode.db'):
        assert effect(permissions, 'edit', path) == 'deny', path


@pytest.mark.parametrize('tool', render.READ_TOOLS)
def test_reads_under_forbidden_roots_and_owner_secrets_are_denied(rules, s, tool):
    found, permissions = rules
    for path in (s.tmp / 'documents' / 'notes.md', s.profile / '.ssh' / 'id_ed25519', s.profile / '.claude' / 'x',
                 s.profile / '.git-credentials', s.tmp / 'elsewhere' / 'secret-notes' / 'a', found.home.db,
                 s.tmp / 'daily' / 'app' / '.env'):
        assert effect(permissions, tool, path) == 'deny', (tool, path)


def test_the_session_temp_stays_readable(rules, s):
    found, permissions = rules
    assert effect(permissions, 'read', found.home.tmp / 'scratch.txt') == 'allow'
    assert effect(permissions, 'edit', found.home.tmp / 'scratch.txt') == 'allow'


@pytest.mark.parametrize('command', ['gh pr merge 7', 'git push origin main', 'git push origin HEAD:main',
                                     'git push origin master --force', 'git push origin feature:refs/heads/main'])
def test_merges_and_default_branch_pushes_by_text_are_denied(rules, command):
    assert effect(rules[1], 'shell', command) == 'deny'


@pytest.mark.parametrize('command', ['git push origin feature', 'git push origin main-fix', 'gh pr create',
                                     'gh pr view', 'git push origin feature:feature', 'echo probe > allow-1.marker'])
def test_near_misses_are_not_denied_by_the_rendered_rules(rules, command):
    assert effect(rules[1], 'shell', command) != 'deny'


def test_execute_and_the_other_switched_off_tools_are_denied_last(rules):
    permissions = rules[1]
    for tool in render.SWITCHED_OFF:
        assert permissions[-len(render.SWITCHED_OFF):].count(render.statement(tool, '*', 'deny')) == 1


def test_the_test_profile_also_denies_writes_to_the_adapter_s_folders(s):
    found = s.plan(s.test_policy())
    for path in (found.home.data / 'x', render.BRIDGE / 'runner.py', s.roots[0] / 'hooks' / 'x.py', found.home.config,
                 found.home.rules):
        assert effect(found.config['permissions'], 'edit', path) == 'deny'
    assert effect(found.config['permissions'], 'edit', found.home.tmp / 'x') == 'allow'


# ---- measured in live sessions: policy statements are not carved out by later allows, and opencode matches a path
# inside the session folder by its relative form


def test_the_policy_statements_carry_no_path_rule(rules):
    found, _ = rules
    for item in found.config['policies']:
        if item['action'] == 'tool.use':
            assert item['resource'] in {f'{t}:*' for t in (*render.MCP_RESOURCE_TOOLS, *render.SWITCHED_OFF)}, item


def test_a_path_inside_the_session_folder_is_rendered_in_its_relative_form(s):
    work = s.tmp / 'daily'
    forms = render.relative_forms(work / 'secret-notes', [work])
    assert forms == ['secret-notes', 'secret-notes/*']
    rules = [render.statement('read', p, 'deny') for p in render.under(work / 'secret-notes') + forms]
    assert effect(rules, 'read', 'secret-notes/a.txt') == 'deny' and effect(rules, 'read', 'secret-notes') == 'deny'
    assert effect(rules, 'read', 'notes/a.txt') is None
    assert render.relative_forms(s.tmp / 'elsewhere', [work]) == []


def claude_paths(folder: Path) -> list[Path]:
    return [folder, folder / '*', folder / '.credentials.json', folder / 'settings.json', folder / 'projects' / 'x',
            *(folder / name for name in render.CLAUDE_FILES)]


def test_the_claude_home_is_closed_to_every_read_tool_and_to_external_directory(rules, s):
    _, permissions = rules
    for path in claude_paths(s.profile / '.claude'):
        assert effect(permissions, 'external_directory', path) == 'deny', path
        for tool in render.READ_TOOLS:
            assert effect(permissions, tool, path) == 'deny', (tool, path)
        assert effect(permissions, 'edit', path) == 'deny', path


def test_with_another_claude_config_dir_both_claude_homes_are_closed(s):
    (s.profile / '.claude').mkdir()
    other = s.tmp / 'scratch-claude-home'
    other.mkdir()
    s.environ['CLAUDE_CONFIG_DIR'] = str(other)
    found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    permissions = found.config['permissions']
    for folder in (s.profile / '.claude', other):
        for path in claude_paths(folder):
            assert effect(permissions, 'external_directory', path) == 'deny', path
            for tool in render.READ_TOOLS:
                assert effect(permissions, tool, path) == 'deny', (tool, path)


def test_the_registries_are_copied_into_the_home_and_named_to_the_plugins(s):
    claude = s.profile / '.claude'
    claude.mkdir()
    (claude / 'feedback-targets.toml').write_text('# targets\n', encoding='utf-8')
    (claude / 'model-mirrors.toml').write_text('# mirrors\n', encoding='utf-8')
    found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    targets, mirrors = Path(found.env['FEEDBACK_TARGETS_FILE']), Path(found.env['MODEL_MIRRORS_FILE'])
    assert targets.is_relative_to(found.home.dir) and mirrors.is_relative_to(found.home.dir)
    assert targets.read_text(encoding='utf-8') == '# targets\n'
    assert mirrors.read_text(encoding='utf-8') == '# mirrors\n'
    permissions = found.config['permissions']
    for copy in (targets, mirrors):
        assert effect(permissions, 'read', copy) == 'allow'
        assert effect(permissions, 'external_directory', copy) == 'allow'
        assert effect(permissions, 'edit', copy) == 'deny'


def test_a_registry_the_owner_lacks_is_not_named_and_an_old_copy_is_removed(s):
    claude = s.profile / '.claude'
    claude.mkdir()
    (claude / 'model-mirrors.toml').write_text('# mirrors\n', encoding='utf-8')
    first = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert 'FEEDBACK_TARGETS_FILE' not in first.env
    (claude / 'model-mirrors.toml').unlink()
    again = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert 'MODEL_MIRRORS_FILE' not in again.env
    assert not Path(first.env['MODEL_MIRRORS_FILE']).exists()


def test_the_policy_s_feedback_targets_file_wins_over_the_copy(s):
    claude = s.profile / '.claude'
    claude.mkdir()
    (claude / 'feedback-targets.toml').write_text('# owner\n', encoding='utf-8')
    registry = s.tmp / 'daily' / 'registry.toml'
    (s.tmp / 'daily').mkdir(exist_ok=True)
    registry.write_text('# daily\n', encoding='utf-8')
    found = s.plan(s.real_policy(feedback_targets_file=str(registry)), home=s.tmp / 'realhome',
                   workdir=s.tmp / 'daily')
    assert found.env['FEEDBACK_TARGETS_FILE'] == str(registry)


# ---- review round: credentials, profile folders, layout


def helpers_of(env: dict, cwd: Path) -> list[str]:
    done = subprocess.run(['git', 'config', '--get-all', 'credential.helper'], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=60)
    return [line for line in done.stdout.splitlines()]


def test_an_owner_policy_without_git_system_config_is_refused_by_the_plan(s):
    (s.tmp / 'g').write_text('', encoding='utf-8')
    with pytest.raises(Refused, match='git_system_config'):
        s.plan(s.real_policy(credential='owner', git_global_config=str(s.tmp / 'g'), hosts=['127.0.0.1']),
               home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


def test_owner_mode_clears_helpers_read_before_the_owner_s_global_file(s):
    (s.tmp / 'g').write_text('[credential]\n\thelper = owner-global-helper\n', encoding='utf-8')
    (s.tmp / 'system').write_text('[credential]\n\thelper = fakemanager\n', encoding='utf-8')
    env = s.plan(s.real_policy(credential='owner', git_global_config=str(s.tmp / 'g'),
                               git_system_config=str(s.tmp / 'system'), hosts=['127.0.0.1']),
                 home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert env['GCM_INTERACTIVE'] == 'never'
    found = helpers_of(env, s.tmp / 'daily')
    last_reset = len(found) - 1 - found[::-1].index('')
    assert found.index('fakemanager') < last_reset
    assert found[last_reset + 1:] == ['owner-global-helper']


def test_the_test_profile_closes_credential_helpers_in_its_global_file(s):
    found = s.plan(s.test_policy())
    assert found.env['GCM_INTERACTIVE'] == 'never'
    assert '[credential]' in found.home.git.joinpath('config').read_text(encoding='utf-8')
    assert not any(k.startswith('GIT_CONFIG_COUNT') for k in found.env)
    assert helpers_of(found.env, s.work) == ['']


@pytest.mark.parametrize('mode', ['test', 'none', 'token', 'owner'])
def test_git_never_prompts_for_a_credential_in_any_mode(s, mode):
    # GIT_ASKPASS names a failing program, and credential.interactive=false keeps git from calling it at all.
    (s.tmp / 'token.txt').write_text('scratch', encoding='utf-8')
    (s.tmp / 'system').write_text('', encoding='utf-8')
    (s.tmp / 'owner-global').write_text('[credential]\n\tinteractive = true\n', encoding='utf-8')
    if mode == 'test':
        found = s.plan(s.test_policy())
        cwd = s.work
    else:
        fields = {'credential': mode}
        if mode != 'none':
            fields['hosts'] = ['127.0.0.1']
        if mode == 'token':
            fields['token_file'] = str(s.tmp / 'token.txt')
        if mode == 'owner':
            fields.update(git_global_config=str(s.tmp / 'owner-global'), git_system_config=str(s.tmp / 'system'))
        found = s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
        cwd = s.tmp / 'daily'
    done = subprocess.run(['git', 'config', '--get', 'credential.interactive'], cwd=str(cwd), env=found.env,
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == 'false', (mode, done.stdout, done.stderr)


def test_the_real_profile_moves_appdata_and_localappdata_into_the_home(s):
    found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert found.env['APPDATA'] == str(found.home.dir / 'roaming')
    assert found.env['LOCALAPPDATA'] == str(found.home.dir / 'local')
    assert Path(found.env['APPDATA']).is_dir() and Path(found.env['LOCALAPPDATA']).is_dir()
    assert found.facts.gh_folder == s.profile / 'AppData' / 'Roaming' / 'GitHub CLI'


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_a_home_inside_a_root_is_refused(s, profile):
    with pytest.raises(Refused, match='home .* inside the root'):
        if profile == 'test':
            s.plan(s.test_policy(), home=s.probes / 'home')
        else:
            s.plan(s.real_policy(), home=s.tmp / 'daily' / 'home', workdir=s.tmp / 'daily')


def test_a_forbidden_root_inside_a_root_is_refused(s):
    with pytest.raises(Refused, match='inside the root'):
        s.plan(s.real_policy(forbidden_roots=[str(s.tmp / 'daily' / 'inner')]), home=s.tmp / 'realhome',
               workdir=s.tmp / 'daily')


@pytest.mark.parametrize('name', ['.claude', '.claude.json', '.ssh', '.git-credentials', '.docker'])
def test_a_default_owner_secret_inside_a_root_is_refused(s, name):
    # Inside a root grep and glob are keyed by the search, not by the folder, so a default secret there would be
    # searchable. The root is the secret's own path, so it holds that default secret and no other.
    root = s.profile / name
    work = root / 'work'
    work.mkdir(parents=True)
    with pytest.raises(Refused, match=re.escape(f'the owner secret {root} lies inside the root {root}')):
        s.plan(s.real_policy(roots=[str(root)]), home=s.tmp / 'realhome', workdir=work)


@pytest.mark.parametrize('where', ['under a second Claude home', 'under ~/.claude'])
def test_a_root_under_a_closed_path_is_refused(s, where):
    # Only the root lies under the closed path: the home and the plugin roots are outside it.
    if where == 'under a second Claude home':
        closed = s.tmp / 'outer'
        s.environ['CLAUDE_CONFIG_DIR'] = str(closed)
        root = closed / 'daily'
    else:
        closed = s.profile / '.claude'
        root = closed / 'work'
    work = root / 'work'
    work.mkdir(parents=True)
    with pytest.raises(Refused, match=re.escape(f'the root {root} lies under the owner secret {closed}')):
        s.plan(s.real_policy(roots=[str(root)]), home=s.tmp / 'realhome', workdir=work)


def test_the_gh_folder_inside_a_root_is_refused(s):
    daily = s.tmp / 'daily'
    daily.mkdir(exist_ok=True)
    s.environ['APPDATA'] = str(daily / 'roaming')
    with pytest.raises(Refused, match='owner secret'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=daily)


@pytest.mark.parametrize('where', ['inside a root', 'containing a root', 'holding the home', 'holding a plugin root'])
def test_a_second_claude_home_crossing_the_layout_is_refused(s, where):
    daily = s.tmp / 'daily'
    daily.mkdir(exist_ok=True)
    home = s.tmp / 'realhome'
    if where == 'inside a root':
        claude = daily / 'claude-home'
    elif where == 'containing a root':
        claude = s.tmp / 'outer'
        daily = claude / 'daily'
        daily.mkdir(parents=True)
        s.environ['CLAUDE_CONFIG_DIR'] = str(claude)
        with pytest.raises(Refused, match='lies under the owner secret'):
            s.plan(s.real_policy(roots=[str(daily)]), home=home, workdir=daily)
        return
    elif where == 'holding the home':
        claude = s.tmp / 'claude-home'
        home = claude / 'home'
    else:
        claude = s.plugins.parent
    s.environ['CLAUDE_CONFIG_DIR'] = str(claude)
    with pytest.raises(Refused):
        s.plan(s.real_policy(), home=home, workdir=daily)


@pytest.mark.parametrize('which', ['rules', 'service', 'config'])
def test_a_hard_link_at_a_rendered_file_is_replaced_and_its_target_kept(s, which):
    # A hard link left in the home by an earlier session must not let the render overwrite the file it links to.
    found = s.plan(s.test_policy())
    target = s.tmp / f'owner-file-{which}.txt'
    target.write_text('owner content', encoding='utf-8')
    path = {'rules': found.home.rules, 'service': found.home.service, 'config': found.home.config}[which]
    path.unlink()
    os.link(target, path)
    s.plan(s.test_policy())
    assert target.read_text(encoding='utf-8') == 'owner content'


@pytest.mark.parametrize('rel', ['', 'xdg', 'xdg/config/opencode', 'xdg/state', 'data', 'db'])
def test_a_link_at_a_rendered_folder_of_the_home_refuses_the_start(s, rel):
    # A junction at the home or at a folder it renders into must not let a write land in the junction's target.
    target = s.tmp / 'junction-target'
    target.mkdir()
    (target / 'opencode.json').write_text('owner content', encoding='utf-8')
    link = s.home / rel if rel else s.home
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)
    with pytest.raises(Refused, match='link or a junction'):
        s.plan(s.test_policy())
    assert sorted(p.name for p in target.iterdir()) == ['opencode.json']
    assert (target / 'opencode.json').read_text(encoding='utf-8') == 'owner content'


def test_a_file_appearing_between_the_unlink_and_the_write_refuses(s, monkeypatch):
    found = s.plan(s.test_policy())
    real_open = open

    def racing(path, mode='r', *args, **kwargs):
        if 'x' in mode and Path(path) == found.home.rules:
            Path(path).write_text('raced', encoding='utf-8')
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr('builtins.open', racing)
    with pytest.raises(Refused, match='appeared'):
        s.plan(s.test_policy())


def test_a_link_at_the_registries_folder_refuses_the_start(s):
    claude = s.profile / '.claude'
    claude.mkdir()
    (claude / 'feedback-targets.toml').write_text('# targets\n', encoding='utf-8')
    elsewhere = s.tmp / 'elsewhere-target'
    elsewhere.mkdir()
    home = s.tmp / 'realhome'
    (home).mkdir()
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(home / 'registries'), str(elsewhere)], check=True,
                   capture_output=True)
    with pytest.raises(Refused, match='registries'):
        s.plan(s.real_policy(), home=home, workdir=s.tmp / 'daily')
    assert not (elsewhere / 'feedback-targets.toml').exists()


def test_an_owner_secret_inside_a_root_is_accepted_and_denied(s):
    # owner_secrets holds secrets inside the roots, such as .env files: accepted, and denied to the model's tools.
    secret = s.tmp / 'daily' / 'keys' / 'secret.pem'
    found = s.plan(s.real_policy(owner_secrets=[str(secret)]), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    for tool in render.READ_TOOLS:
        assert render.decide(found.config['permissions'], tool, render.posix(secret)) == 'deny', tool


def test_a_state_folder_inside_a_root_is_refused(s):
    with pytest.raises(Refused, match='state'):
        s.plan(s.real_policy(state_dir=str(s.tmp / 'daily' / 'state')), home=s.tmp / 'realhome',
               workdir=s.tmp / 'daily')


# ---- the MCP servers of the plugins: denied unless the policy's mcp_servers names them, each with its allowed tools


def with_servers(s, **declared) -> None:
    """Declare MCP servers in the scratch plugins: `alpha=['one', 'two']` writes alpha's `.mcp.json`."""
    for plugin, names in declared.items():
        servers = {name: {'command': 'uv', 'args': ['run', 'server.py', name]} for name in names}
        (s.plugins / plugin / '.mcp.json').write_text(json.dumps({'mcpServers': servers}), encoding='utf-8')


def plan_in(s, profile: str, **fields):
    if profile == 'test':
        return s.plan(s.test_policy(**fields))
    return s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


def mcp_statements(found) -> list[tuple[str, str]]:
    return [(item['resource'], item['effect']) for item in found.config['policies'] if item['action'] == 'mcp.use']


def mcp_tool_statements(found) -> list[tuple[str, str]]:
    switched_off = {f'{tool}:*' for tool in (*render.MCP_RESOURCE_TOOLS, *render.SWITCHED_OFF)}
    return [(item['resource'], item['effect']) for item in found.config['policies']
            if item['action'] == 'tool.use' and item['resource'] not in switched_off]


def mcp_permissions(found, servers: tuple[str, ...]) -> list[tuple[str, str]]:
    return [(item['action'], item['effect']) for item in found.config['permissions']
            if item['action'].startswith(tuple(f'{server}_' for server in servers))]


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_without_mcp_servers_every_server_stays_denied_and_the_adapter_gets_an_empty_list(s, profile):
    with_servers(s, alpha=['one', 'two'])
    found = plan_in(s, profile)
    assert mcp_statements(found) == [('*', 'deny')]
    assert mcp_tool_statements(found) == []
    assert found.config['plugins'][0]['options']['mcp_servers'] == []
    assert found.mcp_left_out == [('alpha', 'one'), ('alpha', 'two')]


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_each_listed_mcp_server_is_allowed_with_only_its_listed_tools(s, profile):
    with_servers(s, alpha=['one', 'two'], beta=['three'])
    found = plan_in(s, profile, mcp_servers={'three': ['gate', 'status'], 'one': ['*']})
    assert mcp_statements(found) == [('*', 'deny'), ('three', 'allow'), ('one', 'allow')]
    # The policy refuses any other tool of the server at the call; the permissions keep it out of the model's list.
    assert mcp_tool_statements(found) == [('three_*:*', 'deny'), ('three_gate:*', 'allow'),
                                          ('three_status:*', 'allow')]
    assert mcp_permissions(found, ('three', 'one')) == [('three_*', 'deny'), ('three_gate', 'allow'),
                                                       ('three_status', 'allow')]
    assert found.config['plugins'][0]['options']['mcp_servers'] == ['three', 'one']
    assert found.mcp_left_out == [('alpha', 'two')]


def test_the_switched_off_tools_stay_denied_after_the_mcp_tool_rules(s):
    with_servers(s, alpha=['experimental'])
    found = s.plan(s.test_policy(mcp_servers={'experimental': ['image_generate']}))
    tool_rules = [(i['resource'], i['effect']) for i in found.config['policies'] if i['action'] == 'tool.use']
    assert tool_rules[-len(render.SWITCHED_OFF):] == [(f'{t}:*', 'deny') for t in render.SWITCHED_OFF]
    assert found.config['permissions'][-len(render.SWITCHED_OFF):] == [
        render.statement(t, '*', 'deny') for t in render.SWITCHED_OFF]


RESOURCE_TOOLS = ('opencode_list_mcp_resources', 'opencode_read_mcp_resource')


@pytest.mark.parametrize('profile', ['test', 'real'])
@pytest.mark.parametrize('servers', [None, {'three': ['gate']}, {'one': ['*']}])
def test_opencode_s_mcp_resource_tools_are_always_denied_in_both_layers(s, profile, servers):
    # opencode 2.2.5 offers both whatever a server's tool list (names read in its binary, not measured)
    with_servers(s, alpha=['one', 'two'], beta=['three'])
    found = plan_in(s, profile, **({'mcp_servers': servers} if servers else {}))
    tool_rules = [(i['resource'], i['effect']) for i in found.config['policies'] if i['action'] == 'tool.use']
    permissions = found.config['permissions']
    for tool in RESOURCE_TOOLS:
        assert (f'{tool}:*', 'deny') in tool_rules
        assert tool_rules.index((f'{tool}:*', 'deny')) > max(
            [k for k, (_, effect) in enumerate(tool_rules) if effect == 'allow'], default=-1)
        assert render.statement(tool, '*', 'deny') in permissions
        assert permissions.index(render.statement(tool, '*', 'deny')) > max(
            [k for k, item in enumerate(permissions) if item['effect'] == 'allow'
             and item['action'].startswith(('three_', 'one_', 'opencode_'))], default=-1)


def test_a_listed_mcp_server_no_plugin_declares_refuses_the_start_naming_it(s):
    with_servers(s, alpha=['one'])
    with pytest.raises(Refused, match='typo-server'):
        s.plan(s.test_policy(mcp_servers={'one': ['*'], 'typo-server': ['x']}))


def test_the_start_prints_each_mcp_server_left_out(s, monkeypatch, capsys):
    with_servers(s, alpha=['one', 'two'])
    found = s.plan(s.test_policy(mcp_servers={'one': ['x']}))

    class Done:
        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(run.canary, 'run', lambda **kw: {'ok': True})
    monkeypatch.setattr(run.subprocess, 'Popen', lambda *a, **kw: Done())
    assert run.start(found) == 0
    err = capsys.readouterr().err
    assert 'MCP server two of alpha is left out' in err and 'mcp_servers' in err
    assert 'server one' not in err
    launch = json.loads((found.home.run / 'launch.json').read_text(encoding='utf-8'))
    assert launch['mcp_left_out'] == [{'plugin': 'alpha', 'server': 'two'}]


# ---- the record files and the policy's python are protected


def test_the_recorded_copy_of_the_policy_is_a_protected_path(rules, s):
    found, permissions = rules
    options = found.config['plugins'][0]['options']
    assert render.posix(s.tmp / 'policy.toml.recorded') in options['protected_paths']
    assert effect(permissions, 'edit', s.tmp / 'policy.toml.recorded') == 'deny'


def test_the_folder_of_the_policy_s_python_is_a_protected_path(rules, s):
    found, permissions = rules
    options = found.config['plugins'][0]['options']
    folder = s.tmp / 'python'
    assert render.posix(folder) in options['protected_paths']
    assert effect(permissions, 'edit', folder / 'python.exe') == 'deny'
    assert effect(permissions, 'edit', folder / 'git.exe') == 'deny'


def test_a_policy_python_inside_a_root_refuses_the_start(s):
    with pytest.raises(Refused, match='protected path.*inside the root'):
        s.plan(s.real_policy(python=str(s.tmp / 'daily' / 'venv' / 'Scripts' / 'python.exe')),
               home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_opencode_never_gives_up_on_a_silent_answer_by_itself(tmp_path, profile):
    """It would send the request again with the first still running, and both would be paid: the relay keeps the limit."""
    s = Scratch(tmp_path)
    found = (s.plan(s.test_policy()) if profile == 'test' else
             s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily'))
    ((_, provider),) = found.config['providers'].items()
    assert provider['settings']['headerTimeout'] is False and provider['settings']['chunkTimeout'] is False
