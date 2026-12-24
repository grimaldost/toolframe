"""The plugin's launch check (`lib/launch.js`): a session that carries the launcher's token option runs only with the
launcher's token in its environment and in its data folder; the launcher's shell inputs and fixed shell apply only
then. Run under Node, the module imported alone, and through the plugin with the stand-in context."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.bridge.test_opencode_plugin import BRIDGE, Home, before, node, shell_call, shell_plugin
from toolframe.launcher import token as launch_token

LAUNCH = BRIDGE / 'opencode' / 'lib' / 'launch.js'
GIT_BASH = 'C:/Program Files/Git/bin/bash.exe'
CALLER = r'''
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [module, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const launch = await import(pathToFileURL(module).href);
const out = {};
try { out.check = await launch.checkLaunch(spec.options); } catch (e) { out.check = { thrown: String(e?.message ?? e) }; }
try { out.accepts = await launch.acceptsLaunchToken(spec.options); } catch (e) { out.accepts = { thrown: String(e) }; }
const event = spec.event;
await launch.onShellCreate(event, { options: spec.options });
out.event = event;
console.log(JSON.stringify(out));
'''


def call(tmp_path: Path, options: dict, env_token: str | None, event: dict | None = None) -> dict:
    driver = tmp_path / 'caller.mjs'
    driver.write_text(CALLER, encoding='utf-8')
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps({'options': options, 'event': event or {'command': 'x', 'shell': 'pwsh', 'env': {}}}),
                    encoding='utf-8')
    env = {k: v for k, v in __import__('os').environ.items() if k != launch_token.ENV}
    if env_token is not None:
        env[launch_token.ENV] = env_token
    done = subprocess.run([node(), str(driver), str(LAUNCH), str(spec)], capture_output=True, text=True,
                          encoding='utf-8', env=env, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def launched(tmp_path: Path) -> tuple[dict, str]:
    """Options as the launcher writes them, and the token it passes in the environment."""
    data = tmp_path / 'data'
    value = launch_token.new()
    launch_token.write(data, value)
    return {'data_folder': str(data), 'launch_token': launch_token.digest(value)}, value


def test_without_the_token_option_the_check_refuses_and_accepts_nothing(tmp_path):
    out = call(tmp_path, {'data_folder': str(tmp_path / 'data')}, None)
    assert out['check']['ok'] is False
    assert 'launch_token' in out['check']['reason'] and 'test_no_launcher' in out['check']['reason']
    assert out['accepts'] is False


@pytest.mark.parametrize('value', [False, 'true', 1, None])
def test_a_test_no_launcher_value_other_than_true_does_not_lift_the_refusal(tmp_path, value):
    out = call(tmp_path, {'data_folder': str(tmp_path / 'data'), 'test_no_launcher': value}, None)
    assert out['check']['ok'] is False


def test_with_test_no_launcher_true_and_no_token_option_the_check_passes_and_accepts_nothing(tmp_path):
    out = call(tmp_path, {'data_folder': str(tmp_path / 'data'), 'test_no_launcher': True}, None)
    assert out['check'] == {'ok': True}
    assert out['accepts'] is False


def test_test_no_launcher_does_not_lift_the_check_of_a_token_option(tmp_path):
    options, _ = launched(tmp_path)
    out = call(tmp_path, {**options, 'test_no_launcher': True}, None)
    assert out['check']['ok'] is False and 'absent' in out['check']['reason']


def test_the_launcher_s_token_in_the_environment_passes_and_is_accepted(tmp_path):
    options, value = launched(tmp_path)
    out = call(tmp_path, options, value)
    assert out['check'] == {'ok': True}
    assert out['accepts'] is True


@pytest.mark.parametrize('env_token, why', [(None, 'absent'), ('0' * 64, 'differs')])
def test_a_session_without_the_launcher_s_token_is_refused(tmp_path, env_token, why):
    options, _ = launched(tmp_path)
    out = call(tmp_path, options, env_token)
    assert out['check']['ok'] is False
    assert why in out['check']['reason']
    assert out['accepts'] is False


def test_a_data_folder_naming_another_token_is_refused(tmp_path):
    options, value = launched(tmp_path)
    launch_token.write(tmp_path / 'data', launch_token.new())
    out = call(tmp_path, options, value)
    assert out['check']['ok'] is False and 'data folder' in out['check']['reason']
    assert out['accepts'] is False


def test_the_option_may_name_the_token_itself_and_a_data_folder_without_the_file_passes(tmp_path):
    # The spec names the nonce in the option and refuses an absent or different token in the environment; the
    # launcher itself names the digest, so the rendered configuration never holds the token.
    value = launch_token.new()
    out = call(tmp_path, {'data_folder': str(tmp_path / 'empty-data'), 'launch_token': value}, value)
    assert out['check'] == {'ok': True}
    assert out['accepts'] is True
    out = call(tmp_path, {'data_folder': str(tmp_path / 'empty-data'), 'launch_token': value}, launch_token.new())
    assert out['check']['ok'] is False and 'differs' in out['check']['reason']


def test_a_bare_start_with_the_rendered_digest_as_its_token_is_refused(tmp_path):
    # The rendered configuration shows the digest; naming it as the environment's token does not pass, with or
    # without the data folder's record.
    value = launch_token.new()
    named = launch_token.digest(value)
    for data in (tmp_path / 'empty-data', tmp_path / 'data'):
        if data.name == 'data':
            launch_token.write(data, value)
        out = call(tmp_path, {'data_folder': str(data), 'launch_token': named}, named)
        assert out['check']['ok'] is False and out['accepts'] is False


def test_a_fresh_token_is_not_shaped_as_a_digest():
    import re

    assert not re.fullmatch(r'[0-9a-f]{64}', launch_token.new())


def test_a_malformed_token_option_is_refused(tmp_path):
    out = call(tmp_path, {'data_folder': str(tmp_path / 'data'), 'launch_token': 'not-a-digest'}, 'x' * 64)
    assert out['check']['ok'] is False
    assert out['accepts'] is False


def test_in_a_launched_session_the_shell_hook_sets_the_fixed_shell_and_hides_the_token(tmp_path):
    options, value = launched(tmp_path)
    options.update(config_shell='', env_shell=GIT_BASH)
    event = {'command': 'echo hi', 'shell': 'C:/Program Files/PowerShell/7/pwsh.exe',
             'env': {launch_token.ENV: value, 'PATH': 'x'}}
    out = call(tmp_path, options, value, event)
    assert out['event']['shell'] == GIT_BASH
    assert launch_token.ENV not in out['event']['env']
    assert out['event']['env']['PATH'] == 'x'


def test_outside_a_launched_session_the_shell_hook_changes_nothing(tmp_path):
    options, _ = launched(tmp_path)
    options.update(config_shell='', env_shell=GIT_BASH)
    event = {'command': 'echo hi', 'shell': 'pwsh', 'env': {'PATH': 'x'}}
    out = call(tmp_path, options, None, event)
    assert out['event'] == event


def test_the_digest_is_the_sha256_of_the_token_text():
    value = launch_token.new()
    assert value.startswith(launch_token.PREFIX)
    assert len(value) >= 32 and all(c in '0123456789abcdef' for c in value[len(launch_token.PREFIX):])
    assert launch_token.digest(value) == hashlib.sha256(value.encode('ascii')).hexdigest()
    assert launch_token.new() != value


# ---- through the plugin


def test_a_plugin_entry_with_a_token_option_refuses_every_call_without_the_token(tmp_path, monkeypatch):
    monkeypatch.delenv(launch_token.ENV, raising=False)
    root, rows = shell_plugin(tmp_path)
    data = tmp_path / 'home' / 'data'
    value = launch_token.new()
    launch_token.write(data, value)
    home = Home(tmp_path / 'home', [root], rows, launch_token=launch_token.digest(value))
    out = home.run([before(shell_call(call='a')), before(shell_call(call='b'))])
    assert [r['thrown'] for r in out['results']] == [True, True]
    assert all('launch' in r['message'] for r in out['results'])


def test_a_plugin_entry_with_neither_a_token_option_nor_test_no_launcher_refuses_every_call(tmp_path, monkeypatch):
    monkeypatch.delenv(launch_token.ENV, raising=False)
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows, test_no_launcher=None)
    out = home.run([before(shell_call(call='a')), before(shell_call(call='b'))])
    assert [r['thrown'] for r in out['results']] == [True, True], out['results']
    assert all('launch_token' in r['message'] for r in out['results'])


def test_a_plugin_entry_with_a_token_option_runs_with_the_launcher_s_token(tmp_path, monkeypatch):
    root, rows = shell_plugin(tmp_path)
    data = tmp_path / 'home' / 'data'
    value = launch_token.new()
    launch_token.write(data, value)
    monkeypatch.setenv(launch_token.ENV, value)
    home = Home(tmp_path / 'home', [root], rows, launch_token=launch_token.digest(value))
    out = home.run([before(shell_call(call='a'))])
    assert out['results'][0]['thrown'] is False, out['results']
