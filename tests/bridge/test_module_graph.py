"""The adapter digest's files are exactly what the runner and the plugin load: `ADAPTER_FILES` lists every Python
module `runner.py` imports from the bridge folder (absolute and relative imports, followed transitively), the type
table, and every JavaScript module `opencode/index.js` imports from `opencode/` (followed transitively)."""

from __future__ import annotations

import shutil
from pathlib import Path

from tests.bridge.helpers import BRIDGE
from toolframe.bridge import allowed


def test_every_loaded_file_is_listed_and_every_listed_file_is_loaded():
    assert allowed.module_graph_problems(BRIDGE) == []
    assert sorted(allowed.ADAPTER_FILES) == allowed.loaded_files(BRIDGE)


def test_the_list_holds_the_content_module_and_the_launch_check():
    assert {'opencode/content.js', 'opencode/lib/launch.js', 'tables/opencode.toml'} <= set(allowed.ADAPTER_FILES)


def copy(tmp_path: Path) -> Path:
    folder = tmp_path / 'bridge'
    shutil.copytree(BRIDGE, folder, ignore=shutil.ignore_patterns('__pycache__'))
    return folder


def append(path: Path, line: str) -> None:
    path.write_text(path.read_text(encoding='utf-8') + line, encoding='utf-8')


def test_a_module_the_runner_imports_without_listing_it_is_named(tmp_path):
    folder = copy(tmp_path)
    (folder / 'extra.py').write_text('VALUE = 1\n', encoding='utf-8')
    append(folder / 'datafolder.py', '\nimport extra  # noqa\n')
    assert allowed.module_graph_problems(folder) == [
        'extra.py is loaded by the runner or the plugin and is not in ADAPTER_FILES']


def test_a_relative_import_inside_a_function_is_followed(tmp_path):
    folder = copy(tmp_path)
    (folder / 'events' / 'later.py').write_text('VALUE = 1\n', encoding='utf-8')
    append(folder / 'events' / 'stop.py', '\n\ndef later():\n    from . import later\n    return later\n')
    assert allowed.module_graph_problems(folder) == [
        'events/later.py is loaded by the runner or the plugin and is not in ADAPTER_FILES']


def test_a_javascript_module_the_plugin_imports_without_listing_it_is_named(tmp_path):
    folder = copy(tmp_path)
    (folder / 'opencode' / 'lib' / 'extra.js').write_text('export const x = 1;\n', encoding='utf-8')
    append(folder / 'opencode' / 'events' / 'idle.js', '\nimport { x } from "../lib/extra.js";\n')
    assert allowed.module_graph_problems(folder) == [
        'opencode/lib/extra.js is loaded by the runner or the plugin and is not in ADAPTER_FILES']


def test_a_listed_module_nothing_loads_is_named(tmp_path):
    folder = copy(tmp_path)
    plugin = folder / 'opencode' / 'index.js'
    text = plugin.read_text(encoding='utf-8')
    # The context hook's module is the one only the plugin's entry file imports (the prompt module imports the idle
    # module).
    plugin.write_text(text.replace('import { onContext } from "./events/context.js";\n', ''), encoding='utf-8')
    assert allowed.module_graph_problems(folder) == [
        'opencode/events/context.js is in ADAPTER_FILES and nothing the runner or the plugin loads imports it']


def test_a_standard_library_import_is_not_a_bridge_file(tmp_path):
    folder = copy(tmp_path)
    append(folder / 'datafolder.py', '\nimport json.decoder  # noqa\nfrom os import path  # noqa\n')
    append(folder / 'opencode' / 'lib' / 'launch.js', '\nimport { join } from "node:path";\n')
    assert allowed.module_graph_problems(folder) == []
