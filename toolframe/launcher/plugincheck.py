"""The plugins' hook entries against the adapter's list: what a session would go without, found before it starts.

An entry runs only when the list has a row for it at its plugin's version, so at another version none of a plugin's
entries run, its guards among them. `real` refuses such a start and `test` says which entries will not run. The other
ways a guard is gone with nothing wrong in the plugin found are a line in both profiles: a plugin the list has rows
for that no root carries, hooks a plugin declares in its manifest, and an entry the list has at another version and
not at the one found. A list with no rows is refused in `real`. A list, or a plugin's manifest or hooks file, that
cannot be read as one refuses the start in both profiles.
"""

from __future__ import annotations

import json
import posixpath
from pathlib import Path

from toolframe.launcher.policy import Policy, Refused

# The one hooks file the adapter reads, from the plugin root.
HOOKS_FILE = 'hooks/hooks.json'


def read_rows(entries, path: Path) -> list[dict]:
    """The list's rows, each a table naming its entry, plugin and version as text, as the adapter compares them."""
    malformed = f'the list {path} holds rows that are not tables naming an entry, a plugin and a version as text'
    try:
        rows = entries.read_list(path)
    except entries.ReadError as error:
        raise Refused(str(error)) from None
    except (OSError, TypeError, AttributeError):
        raise Refused(malformed) from None
    if not isinstance(rows, list) or not all(
            isinstance(row, dict) and all(isinstance(row[key], str) for key in ('entry', 'plugin', 'plugin_version'))
            for row in rows):
        raise Refused(malformed)
    return rows


def _well_formed(events: object) -> bool:
    """Whether a hooks file's `hooks` object holds lists of groups, each holding a list of entries."""
    return isinstance(events, dict) and all(
        isinstance(groups, list) and all(
            isinstance(group, dict) and isinstance(group.get('hooks', []), list)
            and all(isinstance(item, dict) for item in group.get('hooks', [])) for group in groups)
        for groups in events.values())


def read_plugin(entries, root: Path):
    """The plugin of `root` as the adapter reads it; Refused when its manifest or hooks file cannot be read as one."""
    unreadable = f'the hooks file of the plugin root {root} cannot be read as one'
    hooks_file = root / 'hooks' / 'hooks.json'
    try:
        plugin = entries.read_plugin(root)
        # The adapter's reader takes a shape that means nothing as no entry.
        sound = not hooks_file.is_file() or _well_formed(json.loads(hooks_file.read_text(encoding='utf-8'))['hooks'])
    except entries.ReadError as error:
        raise Refused(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused(unreadable) from None
    if not sound:
        raise Refused(unreadable)
    return plugin


def _names_the_file_read(declared: str) -> bool:
    path = declared.replace('\\', '/').removeprefix('${CLAUDE_PLUGIN_ROOT}/')
    return posixpath.normpath(path) == HOOKS_FILE


def manifest_hooks(root: Path) -> bool:
    """Whether the manifest of `root` declares hooks of its own: its `hooks` field, when it is not empty and does
    not only name the file the adapter reads."""
    declared = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')).get('hooks')
    if isinstance(declared, dict):
        return any(declared.values())
    items = declared if isinstance(declared, list) else [declared]
    return any(item and not (isinstance(item, str) and _names_the_file_read(item)) for item in items)


def check(pol: Policy) -> list[str]:
    """One line for each way the session goes without a plugin's hook entries; Refused in `real` for a plugin the
    list has rows for at other versions only, and for a list with no rows. A plugin with hook entries and none on
    the list is a line in both profiles."""
    # Imported here, after the command line has turned bytecode writing off.
    from toolframe.bridge import entries

    rows = read_rows(entries, pol.allowed_list)
    if not rows and pol.real:
        raise Refused(f'the list {pol.allowed_list} has no row, so no plugin\'s hook entry would run, its guards among '
                      'them')
    plugins = [read_plugin(entries, Path(root)) for root in pol.plugin_roots]
    lines, refused = [], []
    if not rows:
        lines.append(f'launcher: loss: the list {pol.allowed_list} has no row, so no plugin\'s hook entry runs')
    for plugin in plugins:
        listed = [row for row in rows if row['plugin'] == plugin.name]
        accepted = sorted({row['plugin_version'] for row in listed})
        if manifest_hooks(plugin.root):
            lines.append(f'launcher: loss: the hooks the plugin {plugin.name} declares in its plugin.json do not run: '
                         f'the adapter reads {HOOKS_FILE} only')
        if plugin.version in accepted:
            at_found = {row['entry'] for row in listed if row['plugin_version'] == plugin.version}
            lacking = sorted({row['entry'] for row in listed} - at_found)
            if lacking:
                lines.append(f'launcher: loss: at version {plugin.version} the plugin {plugin.name} lacks entries the '
                             f'list has for another of its versions, which do not run: {", ".join(lacking)}')
            continue
        if listed and pol.real:
            refused.append(f'the plugin {plugin.name} is at version {plugin.version} and the list accepts '
                           f'{", ".join(accepted)}')
            continue
        # A version with no hooks file has lost the entries the list names.
        lost = [entry.id for entry in plugin.entries] or sorted({row['entry'] for row in listed})
        if lost:
            why = (f'its version {plugin.version} is not on the list, which accepts {", ".join(accepted)}' if listed
                   else 'the plugin has no entry on the list')
            lines.append(f'launcher: loss: the hook entries of the plugin {plugin.name} do not run, since {why}: '
                         f'{", ".join(lost)}')
    if refused:
        raise Refused(f'{"; ".join(refused)}; at another version none of a plugin\'s hook entries run, its guards '
                      f'among them (the list {pol.allowed_list})')
    carried = {plugin.name for plugin in plugins}
    for name in sorted({row['plugin'] for row in rows} - carried):
        missing = sorted({row['entry'] for row in rows if row['plugin'] == name})
        lines.append(f'launcher: loss: the hook entries of the plugin {name} do not run, since no plugin root carries '
                     f'a plugin of that name: {", ".join(missing)}')
    return lines
