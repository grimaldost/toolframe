"""engineering-discipline's own `uv_enforce.py`, run through its published `hooks.json` entry by the runner.

The plugin root is read from `TOOLFRAME_CRAFT_COLLECTION`; its list row takes the version from the plugin's
`plugin.json` and the hooks digest by the rule, when the test runs. Bytecode writing is off, so the clone is not
written to.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.bridge.helpers import Bridge, rows_for

REASON = 'This is a uv-managed project'


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    craft = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not craft:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the real script is read from that clone')
    if not shutil.which('uv'):
        pytest.skip('uv is not on PATH: the published entry runs `uv run`')
    root = Path(craft) / 'plugins' / 'engineering-discipline'
    rows = rows_for(root, {'PreToolUse': ['shell']}, only={'engineering-discipline/uv_enforce-pre'})
    assert len(rows) == 1
    result = Bridge(tmp_path, [root], rows)
    (result.work / 'uv.lock').write_text('version = 1\n', encoding='utf-8')
    (tmp_path / 'plain').mkdir()
    return result


ENV = {'PYTHONDONTWRITEBYTECODE': '1', 'CLAUDE_ALLOW_PIP': ''}


def test_pip_install_in_a_uv_folder_is_denied_with_uv_enforce_s_reason(bridge):
    answer = bridge.pre('pip install requests', env_extra=ENV)
    assert answer['decision'] == 'deny', answer
    [ending] = answer['entries']
    assert ending['entry'] == 'engineering-discipline/uv_enforce-pre' and ending['exit_code'] == 2
    assert any(REASON in reason for reason in answer['reasons'])


def test_pip_version_in_a_uv_folder_gets_no_opinion(bridge):
    answer = bridge.pre('pip --version', env_extra=ENV)
    assert answer['decision'] == 'none', answer
    assert answer['entries'][0]['ending'] == 'no-opinion'


def test_pip_install_in_a_plain_folder_gets_no_opinion(bridge):
    answer = bridge.pre('pip install requests', env_extra=ENV, workdir=str(bridge.folder / 'plain'))
    assert answer['decision'] == 'none', answer


def test_a_workdir_into_the_uv_folder_from_a_plain_agent_folder_is_denied(bridge, tmp_path):
    from tests.bridge.helpers import envelope, shell_event
    event = shell_event('pip install requests', workdir=str(bridge.work))
    answer = bridge.run('pre', ENV, envelope(event, tmp_path / 'plain'))[0]
    assert answer['decision'] == 'deny'
