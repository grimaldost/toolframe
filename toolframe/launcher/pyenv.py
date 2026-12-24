"""A Python plugin's environment: a plugin root holding a `pyproject.toml` runs its hooks in `<root>/.venv`.

Unsynced, the first hook would create `.venv` inside the plugin root mid-session, which the 2 s watch reads as a
change and stops the session. So a start refuses such a plugin, naming it and the command that syncs it, and `setup`
runs that command. A plugin is synced when `<root>/.venv/pyvenv.cfg` exists and `uv sync --check` (offline, with
`--frozen` when the plugin has a `uv.lock`) finds nothing to change.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from toolframe.launcher.policy import Refused

CHECK_TIMEOUT_S = 300


def is_python_plugin(root: Path) -> bool:
    return (Path(root) / 'pyproject.toml').is_file()


def _posix(path: Path) -> str:
    return str(path).replace('\\', '/')


def sync_command(root: Path, uv: str = 'uv') -> list[str]:
    """The command that syncs the plugin's environment, as `setup` runs it."""
    frozen = ['--frozen'] if (Path(root) / 'uv.lock').is_file() else []
    return [uv, 'sync', *frozen, '--no-dev', '--project', _posix(Path(root))]


def shown_command(root: Path) -> str:
    """The sync command as a person types it, the same in PowerShell and in Git Bash."""
    *head, project = sync_command(root)
    return ' '.join(head) + f' "{project}"'


def plugin_name(root: Path) -> str:
    try:
        name = json.loads((Path(root) / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')).get('name')
    except (OSError, ValueError, AttributeError):
        name = None
    return name if isinstance(name, str) and name else Path(root).name


def _path_of(environ: dict) -> str | None:
    return next((value for name, value in environ.items() if name.upper() == 'PATH'), None)


def check_synced(root: Path, environ: dict) -> None:
    """Refuse the start when a Python plugin's environment is not synced, naming the plugin and the sync command."""
    if not is_python_plugin(root):
        return
    name = plugin_name(root)
    refusal = (f'the plugin {name} is a Python project whose environment is not synced ({_posix(Path(root))}); '
               f'run: {shown_command(root)}')
    if not (Path(root) / '.venv' / 'pyvenv.cfg').is_file():
        raise Refused(refusal)
    uv = shutil.which('uv', path=_path_of(environ))
    if uv is None:
        raise Refused(f'{refusal}, with uv on PATH (uv is not on the launcher\'s PATH, so the check cannot run)')
    command = sync_command(root, uv)
    command[2:2] = ['--check', '--offline']
    done = subprocess.run(command, env=environ, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=CHECK_TIMEOUT_S, check=False, encoding='utf-8',
                          errors='replace')
    if done.returncode != 0:
        raise Refused(refusal)
