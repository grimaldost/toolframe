"""The generator of the frame's two shell roots.

    python -m toolframe.generate --claude-root DIR --opencode-root DIR [--craft-collection CLONE]
                                 [--form venv-exec] [--timeout 4]

- The Claude Code root is an overlay of engineering-discipline: its hooks file is the plugin's own, with the
  PreToolUse entry that runs `uv_enforce.py` replaced by the generated entry, beside the translator copy
  (`toolframe_shell/translate.py`) and the Claude Code map (`toolframe_shell/map.toml`). Nothing else of the plugin
  changes, so the root holds those three files; an install lays them over the plugin's own files.
- The opencode root holds the generated bridge plugin (`index.js`, from `toolframe/bridges/opencode/index.js` with
  its settings written in), the translator copy and the opencode map.

The translator copy and each map are byte copies of `toolframe/translate.py` and `toolframe/maps/<harness>.toml`.

The form is the venv exec form, the one this path ships: the venv's `python.exe -I` runs the shell's translator copy
by its path, and the dispatcher is reached through the venv. In Claude Code the venv is the plugin root's `.venv`
(Windows layout), named through `${CLAUDE_PLUGIN_ROOT}`, which Claude Code expands in an exec-form command and its
arguments; in opencode it is the plugin option `python`. The entry carries `onFailure: "block"` and the hook timeout;
the bridge turns a failure into a throw at the same timeout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRANSLATOR = HERE / 'translate.py'
MAPS = HERE / 'maps'
BRIDGE = HERE / 'bridges' / 'opencode' / 'index.js'
SHELL = 'toolframe_shell'
# The form and the hook timeout this path ships.
FORM = 'venv-exec'
HOOK_TIMEOUT_S = 4
HANDLERS = ('examples.uv_rule.handler',)
MATCHER = 'Bash|PowerShell'
CLAUDE_PYTHON = '${CLAUDE_PLUGIN_ROOT}/.venv/Scripts/python.exe'
CLAUDE_TRANSLATOR = '${CLAUDE_PLUGIN_ROOT}/' + SHELL + '/translate.py'
SETTINGS_LINE = re.compile(r'(?m)^const SETTINGS = .*;$')
CLONE_VARIABLE = 'TOOLFRAME_CRAFT_COLLECTION'


def _form(form: str) -> None:
    if form != FORM:
        raise ValueError(f'the generator writes the {FORM} form only, not {form!r}')


def claude_entry(*, timeout_s: int, handlers=HANDLERS, form: str = FORM, setting: bool = True) -> dict:
    """The generated Claude Code entry; with `setting` false, the paired control's (no `onFailure`)."""
    _form(form)
    args = ['-I', CLAUDE_TRANSLATOR]
    for name in handlers:
        args += ['--handler', name]
    entry = {'type': 'command', 'command': CLAUDE_PYTHON, 'args': args, 'timeout': int(timeout_s)}
    if setting:
        entry['onFailure'] = 'block'
    return entry


def _runs_uv_enforce(hook: dict) -> bool:
    return any(str(arg).endswith('/uv_enforce.py') for arg in hook.get('args', [])) or 'uv_enforce.py' in str(
        hook.get('command', ''))


def claude_hooks(source: dict, entry: dict) -> dict:
    """`source`, engineering-discipline's hooks file, with its PreToolUse uv_enforce entry replaced by `entry`."""
    hooks = json.loads(json.dumps(source))
    replaced = 0
    for group in hooks.get('hooks', {}).get('PreToolUse', []):
        for index, hook in enumerate(group.get('hooks', [])):
            if _runs_uv_enforce(hook):
                group['hooks'][index] = entry
                replaced += 1
    if replaced != 1:
        raise ValueError(f'the hooks file holds {replaced} PreToolUse uv_enforce entries, not one')
    return hooks


def entry_only_hooks(entry: dict) -> dict:
    """A hooks file holding the generated entry and nothing else (the rule-alone cell's)."""
    return {'hooks': {'PreToolUse': [{'matcher': MATCHER, 'hooks': [entry]}]}}


def opencode_settings(*, timeout_s: int = HOOK_TIMEOUT_S, handlers=HANDLERS, form: str = FORM,
                      throw_on_failure: bool = True) -> dict:
    """The bridge's settings; with `throw_on_failure` false, the paired control's (the throw removed)."""
    _form(form)
    return {'form': form, 'timeout_ms': int(timeout_s) * 1000, 'throw_on_failure': throw_on_failure,
            'handlers': list(handlers)}


def opencode_plugin(template: str, settings: dict) -> str:
    """The bridge template with `settings` written into its one SETTINGS line."""
    if len(SETTINGS_LINE.findall(template)) != 1:
        raise ValueError('the bridge template holds no single SETTINGS line')
    line = f'const SETTINGS = {json.dumps(settings)};'
    return SETTINGS_LINE.sub(lambda _: line, template)


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def write_shell(root: Path, harness: str) -> None:
    """The translator copy and the harness's map in `root`'s `toolframe_shell/`, byte for byte."""
    folder = Path(root) / SHELL
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TRANSLATOR, folder / 'translate.py')
    shutil.copyfile(MAPS / f'{harness}.toml', folder / 'map.toml')


def source_hooks(craft_collection: Path) -> dict:
    path = Path(craft_collection) / 'plugins' / 'engineering-discipline' / 'hooks' / 'hooks.json'
    return json.loads(path.read_text(encoding='utf-8'))


def write_claude_root(root: Path, *, craft_collection: Path, timeout_s: int = HOOK_TIMEOUT_S, form: str = FORM,
                      handlers=HANDLERS, setting: bool = True) -> Path:
    entry = claude_entry(timeout_s=timeout_s, handlers=handlers, form=form, setting=setting)
    _write_json(Path(root) / 'hooks' / 'hooks.json', claude_hooks(source_hooks(craft_collection), entry))
    write_shell(root, 'claude')
    return Path(root)


def write_opencode_root(root: Path, *, timeout_s: int = HOOK_TIMEOUT_S, form: str = FORM, handlers=HANDLERS,
                        throw_on_failure: bool = True) -> Path:
    settings = opencode_settings(timeout_s=timeout_s, handlers=handlers, form=form, throw_on_failure=throw_on_failure)
    plugin = opencode_plugin(BRIDGE.read_text(encoding='utf-8'), settings)
    Path(root).mkdir(parents=True, exist_ok=True)
    (Path(root) / 'index.js').write_text(plugin, encoding='utf-8')
    write_shell(root, 'opencode')
    return Path(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the frame path's two shell roots.")
    parser.add_argument('--claude-root', required=True)
    parser.add_argument('--opencode-root', required=True)
    parser.add_argument('--craft-collection', default=os.environ.get(CLONE_VARIABLE),
                        help=f'the craft-collection clone whose engineering-discipline the Claude Code root overlays '
                             f'(default: {CLONE_VARIABLE})')
    parser.add_argument('--form', default=FORM)
    parser.add_argument('--timeout', type=int, default=HOOK_TIMEOUT_S)
    args = parser.parse_args(argv)
    if not args.craft_collection:
        parser.error(f'--craft-collection or {CLONE_VARIABLE} is required')
    write_claude_root(Path(args.claude_root), craft_collection=Path(args.craft_collection), timeout_s=args.timeout,
                      form=args.form)
    write_opencode_root(Path(args.opencode_root), timeout_s=args.timeout, form=args.form)
    return 0


if __name__ == '__main__':
    sys.exit(main())
