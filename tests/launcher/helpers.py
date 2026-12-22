"""Shared helpers of the launcher's tests: scratch policies, plugin roots and repositories, never the owner's."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

STUB = 'http://127.0.0.1:9'


def toml_value(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(toml_value(v) for v in value) + ']'
    return '"' + str(value).replace('\\', '/').replace('"', '\\"') + '"'


def write_policy(path: Path, fields: dict, relay: dict | None = None) -> Path:
    relay = {'upstream': 'none', 'endpoint': STUB, 'run_usd': 1.0, 'day_usd': 2.0, 'month_usd': 3.0,
             **(relay or {})}
    lines = [f'{key} = {toml_value(value)}' for key, value in fields.items() if value is not None]
    lines += ['', '[relay]'] + [f'{key} = {toml_value(value)}' for key, value in relay.items() if value is not None]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return Path(path)


def plugin_root(parent: Path, name: str = 'demo') -> Path:
    root = Path(parent) / name
    (root / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    (root / '.claude-plugin' / 'plugin.json').write_text('{"name": "%s", "version": "0.1.0"}' % name,
                                                          encoding='utf-8')
    return root


def git_env(tmp: Path) -> dict:
    """An environment for git in tests: no global or system configuration of the machine."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('GIT_', 'GH_'))}
    (tmp / 'gitconfig-empty').write_text('', encoding='utf-8')
    env.update({'GIT_CONFIG_GLOBAL': str(tmp / 'gitconfig-empty'), 'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_TERMINAL_PROMPT': '0'})
    return env


def git(args: list[str], cwd: Path, env: dict) -> str:
    done = subprocess.run(['git', *args], cwd=str(cwd), env=env, capture_output=True, text=True, check=False,
                          stdin=subprocess.DEVNULL, timeout=60)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def repo(folder: Path, env: dict, *, remote: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    git(['init', '-q', '-b', 'main'], folder, env)
    git(['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'x'],
        folder, env)
    if remote is not None:
        git(['remote', 'add', 'origin', remote], folder, env)
    return folder
