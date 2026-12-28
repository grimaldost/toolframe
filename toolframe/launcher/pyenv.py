"""A Python plugin's environment: a plugin root holding a `pyproject.toml` runs its hooks in `<root>/.venv`.

Unsynced, the first hook would create `.venv` inside the plugin root mid-session, which the 2 s watch reads as a
change and stops the session. So a start refuses such a plugin, naming it and the command that syncs it, and `setup`
runs that command. A plugin is synced when it has a `uv.lock` (without one, uv's check passes and the first hook
writes the lock into the plugin root), `<root>/.venv/pyvenv.cfg` exists, and `uv sync --frozen --check --offline`
finds nothing to change. The environment holds uv's default groups, `dev` included, as the plugin's own
`uv run --project <root>` leaves it: an MCP server started that way syncs those groups first, so an environment synced
without them gains files at the session's first start. uv is found on PATH by absolute entries only, outside every root (`programs`), and the check
runs under the session's uv variables, not the launcher's (a `UV_PROJECT_ENVIRONMENT` there would check another
environment).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable
from pathlib import Path

from toolframe.launcher import programs
from toolframe.launcher.policy import Refused

CHECK_TIMEOUT_S = 300


def is_python_plugin(root: Path) -> bool:
    return (Path(root) / 'pyproject.toml').is_file()


def _posix(path: Path) -> str:
    return str(path).replace('\\', '/')


def sync_command(root: Path, uv: str = 'uv') -> list[str]:
    """The command that syncs the plugin's environment, as `setup` runs it: `uv sync [--frozen] --project <root>`,
    with the default groups, as `uv run --project <root>` syncs them."""
    frozen = ['--frozen'] if (Path(root) / 'uv.lock').is_file() else []
    return [uv, 'sync', *frozen, '--project', _posix(Path(root))]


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


def uv_variable(name: str) -> bool:
    """Whether the variable `name` changes which environment or which packages uv uses."""
    upper = name.upper()
    return upper.startswith('UV_') or upper in ('VIRTUAL_ENV', 'CONDA_PREFIX')


def check_environment(environ: dict, session: dict) -> dict:
    """The environment of the synced check: the launcher's, its uv variables replaced by the session's."""
    return {**{k: v for k, v in environ.items() if not uv_variable(k)},
            **{k: v for k, v in session.items() if uv_variable(k)}}


def check_synced(root: Path, environ: dict, *, roots: Iterable[Path] = ()) -> None:
    """Refuse the start when a Python plugin's environment is not synced, naming the plugin and the sync command."""
    if not is_python_plugin(root):
        return
    name = plugin_name(root)
    refusal = (f'the plugin {name} is a Python project whose environment is not synced ({_posix(Path(root))}); '
               f'run: {shown_command(root)}')
    if not (Path(root) / '.venv' / 'pyvenv.cfg').is_file():
        raise Refused(refusal)
    if not (Path(root) / 'uv.lock').is_file():
        raise Refused(f'the plugin {name} is a Python project with no uv.lock ({_posix(Path(root))}), so its '
                      'environment cannot be checked; its first hook would write the lock into the plugin folder')
    try:
        uv = str(programs.resolve('uv', environ, roots))
    except programs.NotOnPath as why:
        raise Refused(f'{refusal}, with uv on PATH ({why})') from None
    command = sync_command(root, uv)
    command[2:2] = ['--check', '--offline']
    done = subprocess.run(command, env=environ, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=CHECK_TIMEOUT_S, check=False, encoding='utf-8',
                          errors='replace')
    if done.returncode != 0:
        raise Refused(refusal)
