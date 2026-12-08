"""The runner runs as `python -I runner.py` from a copy of the bridge folder alone, on the standard library only."""

from __future__ import annotations

import ast
import shutil
import sys

from tests.bridge.helpers import BRIDGE, Bridge, make_plugin, recording, rows_for

SIBLINGS = {'runner', 'payload', 'entries', 'shell_rule', 'canary', 'status', 'allowed'}


def imported(path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split('.')[0] for n in ast.walk(tree)
              if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
    return names


def test_every_bridge_module_imports_the_standard_library_or_a_sibling_only():
    allowed = set(sys.stdlib_module_names) | {'__future__'} | SIBLINGS
    for path in sorted(BRIDGE.glob('*.py')):
        assert imported(path) <= allowed, (path.name, imported(path) - allowed)


def test_a_copy_of_the_bridge_folder_alone_plans_and_runs_entries(tmp_path):
    copy = tmp_path / 'only' / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path / 'b', [root], rows_for(root), runner=copy / 'runner.py')
    plan = bridge.plan()
    assert plan['ok'] is True and plan['known_tools']
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none'
    assert len(bridge.recorded('gates', 'gate')) == 1
