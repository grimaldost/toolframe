"""The content of Claude Code plugin folders: skills, commands, agents, MCP servers and output styles.

The runner's `content` command (`run`) reads every plugin root of the options and answers one JSON object, which the
plugin's `opencode/content.js` registers in opencode. This module only reads: it runs nothing, imports no hook
script, and never expands a variable (the plugin expands `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` where it
registers the text).

What a plugin root holds, as Claude Code reads it:

- `.claude-plugin/plugin.json`: `name` (required) and `version`; `skills`, `commands`, `agents` and `outputStyles`
  may name further folders or files (a path or a list of paths, relative to the root), read beside the default
  folders; `mcpServers` declares MCP servers inline (a map of servers, or an object holding `mcpServers`), or names a
  file of that shape by a path, or a list of either.
- `skills/<skill>/SKILL.md`: one skill per folder; frontmatter `name`, `description`, `disable-model-invocation`.
- `commands/**/*.md`: one command per file, named by its path under the folder with `:` between the parts
  (`commands/group/x.md` is `group:x`); frontmatter `description` (else the body's first line) and
  `argument-hint`.
- `agents/*.md`: one agent per file, named by its frontmatter `name` (else the file name); `description`, `tools`
  (a comma-separated string or a list), `model`, `effort`, `temperature`; the body is the agent's system prompt.
- `.mcp.json`: an object holding `mcpServers`, or a map of servers itself.
- `output-styles/*.md`: frontmatter `name` (else the file name), `description`, `keep-coding-instructions`.

Frontmatter is read by `split_frontmatter`, a reader of the YAML subset these files use (plain, quoted and block
scalars, flow and block lists, nested mappings, comments), on the standard library. A file that cannot be read is a
problem of its plugin, named in `problems`, and the rest of the plugin is still read; a root whose manifest cannot be
read fails the whole answer.

Every `content` answer appends one line to `<data_folder>/content-log.jsonl`, the content's own log.

Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

SKILL_FILE = 'SKILL.md'
MANIFEST = Path('.claude-plugin') / 'plugin.json'
MANIFEST_TEXT = '.claude-plugin/plugin.json'
MCP_FILE = '.mcp.json'
CONTENT_LOG = 'content-log.jsonl'
KINDS = ('skills', 'commands', 'agents', 'mcp_servers', 'output_styles')


class ContentError(Exception):
    """A plugin root, or one of its files, cannot be read."""


# ---- the frontmatter reader


INT = re.compile(r'[-+]?\d+')
FLOAT = re.compile(r'[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?')
KEY = re.compile(r'''^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s'"#\-:][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+(.*)|\s*)$''')
ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', '/': '/', '0': '\0', ' ': ' ', 'b': '\b',
           'f': '\f'}


def split_frontmatter(text: str) -> tuple[dict, str]:
    """The frontmatter of a Markdown file as a dict, and its body. A file that does not open with a `---` line, or
    whose frontmatter is never closed, is all body; a frontmatter that cannot be read raises ContentError."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip('\r\n').rstrip() != '---':
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].rstrip('\r\n').rstrip() in ('---', '...'):
            head = [line.rstrip('\r\n') for line in lines[1:index]]
            data = parse_yaml(head) if head else {}
            if not isinstance(data, dict):
                raise ContentError('the frontmatter is not a mapping')
            return data, ''.join(lines[index + 1:])
    return {}, text


def parse_yaml(lines: list[str]):
    """A YAML document of the subset frontmatter uses, given as lines without their line ends."""
    lines = [line.replace('\t', '    ') if not line.strip() else line for line in lines]
    start = _next(lines, 0)
    if start >= len(lines):
        return {}
    indent = _indent(lines[start])
    if _is_item(lines[start]):
        value, end = _sequence(lines, start, indent)
    else:
        value, end = _mapping(lines, start, indent)
    end = _next(lines, end)
    if end < len(lines):
        raise ContentError(f'the line {lines[end]!r} cannot be read')
    return value


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(' '))


def _skip(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith('#')


def _next(lines: list[str], index: int) -> int:
    while index < len(lines) and _skip(lines[index]):
        index += 1
    return index


def _is_item(line: str) -> bool:
    stripped = line.lstrip(' ')
    return stripped == '-' or stripped.startswith('- ')


def _plain_comment(text: str) -> str:
    """A plain scalar without its trailing comment (` #` starts one)."""
    found = re.search(r'(^|\s)#', text)
    return (text[:found.start()] if found else text).strip()


def _scalar(text: str):
    if text in ('', '~') or text.lower() == 'null':
        return None
    if text.lower() == 'true':
        return True
    if text.lower() == 'false':
        return False
    if INT.fullmatch(text):
        return int(text)
    if FLOAT.fullmatch(text):
        return float(text)
    return text


def _unquote_key(key: str) -> str:
    if key.startswith('"'):
        return _double(key[1:])[0]
    if key.startswith("'"):
        return key[1:-1].replace("''", "'")
    return key


def _double(text: str) -> tuple[str, str | None]:
    """The double-quoted scalar that `text` continues (its opening quote already read): the value, and the rest of
    the line after the closing quote, or None when the line ends first."""
    out = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            return ''.join(out), text[index + 1:]
        if char == '\\' and index + 1 < len(text):
            code = text[index + 1]
            if code == 'u' and index + 6 <= len(text):
                out.append(chr(int(text[index + 2:index + 6], 16)))
                index += 6
                continue
            if code == 'x' and index + 4 <= len(text):
                out.append(chr(int(text[index + 2:index + 4], 16)))
                index += 4
                continue
            out.append(ESCAPES.get(code, code))
            index += 2
            continue
        out.append(char)
        index += 1
    return ''.join(out), None


def _single(text: str) -> tuple[str, str | None]:
    out = []
    index = 0
    while index < len(text):
        if text[index] == "'":
            if text[index + 1:index + 2] == "'":
                out.append("'")
                index += 2
                continue
            return ''.join(out), text[index + 1:]
        out.append(text[index])
        index += 1
    return ''.join(out), None


def _quoted(first: str, lines: list[str], index: int) -> tuple[str, int]:
    """A quoted scalar that starts at `first` and may go on over the next lines, folded with spaces."""
    read = _double if first[0] == '"' else _single
    parts: list[str] = []
    text = first[1:]
    while True:
        value, rest = read(text)
        if rest is not None:
            parts.append(value)
            if _plain_comment(rest):
                raise ContentError(f'text after a quoted scalar: {rest!r}')
            return ' '.join(p for p in (parts[0].rstrip(), *[p.strip() for p in parts[1:]]) if p) \
                if len(parts) > 1 else parts[0], index
        parts.append(value)
        if index >= len(lines):
            raise ContentError('a quoted scalar is never closed')
        text = lines[index].strip()
        index += 1


def _flow(text: str):
    """A one-line flow list or mapping, one level deep."""
    text = _plain_comment(text) if not text.endswith((']', '}')) else text
    opening, closing = text[0], {'[': ']', '{': '}'}[text[0]]
    if not text.endswith(closing):
        raise ContentError(f'a flow collection is not closed on its line: {text!r}')
    items, current, quote = [], '', None
    for char in text[1:-1]:
        if quote:
            current += char
            if char == quote:
                quote = None
        elif char in '"\'':
            quote = char
            current += char
        elif char == ',':
            items.append(current.strip())
            current = ''
        else:
            current += char
    if current.strip():
        items.append(current.strip())

    def value(item: str):
        if item[:1] in '"\'':
            return _quoted(item, [], 0)[0]
        return _scalar(item)

    if opening == '[':
        return [value(item) for item in items]
    found = {}
    for item in items:
        key, _, rest = item.partition(':')
        found[_unquote_key(key.strip())] = value(rest.strip())
    return found


def _block_scalar(lines: list[str], index: int, parent: int, header: str) -> tuple[str, int]:
    style, chomp = header[0], 'clip'
    for flag in header[1:]:
        if flag == '-':
            chomp = 'strip'
        elif flag == '+':
            chomp = 'keep'
    body: list[str] = []
    content_indent = None
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            body.append('')
            index += 1
            continue
        level = _indent(line)
        if level <= parent:
            break
        if content_indent is None:
            content_indent = level
        if level < content_indent:
            break
        body.append(line[content_indent:])
        index += 1
    trailing = 0
    while body and body[-1] == '':
        body.pop()
        trailing += 1
    if style == '|':
        text = '\n'.join(body)
    else:
        text = ''
        for line in body:
            if line == '':
                text += '\n'
            else:
                if text and not text.endswith('\n'):
                    text += ' '
                text += line
    if not body:
        return '', index
    if chomp == 'clip':
        text += '\n'
    elif chomp == 'keep':
        text += '\n' * (trailing + 1)
    return text, index


def _value(rest: str, lines: list[str], index: int, indent: int, item_parent: bool = False):
    """The value written after a key (or a list dash) on its line, `rest`, with what it takes of the next lines."""
    if rest[:1] in '|>':
        return _block_scalar(lines, index, indent, _plain_comment(rest))
    if rest[:1] in '"\'':
        return _quoted(rest, lines, index)
    if rest[:1] in '[{':
        return _flow(rest), index
    parts = [_plain_comment(rest)]
    while index < len(lines) and not _skip(lines[index]) and _indent(lines[index]) > indent:
        parts.append(_plain_comment(lines[index]))
        index += 1
    if len(parts) == 1:
        return _scalar(parts[0]), index
    return ' '.join(parts), index


def _nested(lines: list[str], index: int, indent: int, allow_same_level_list: bool):
    """The block under a key with nothing after its colon: a list, a mapping, or nothing (null)."""
    found = _next(lines, index)
    if found < len(lines):
        level = _indent(lines[found])
        if level > indent or (allow_same_level_list and level == indent and _is_item(lines[found])):
            if _is_item(lines[found]):
                return _sequence(lines, found, level)
            return _mapping(lines, found, level)
    return None, index


def _mapping(lines: list[str], index: int, indent: int) -> tuple[dict, int]:
    result: dict = {}
    while True:
        index = _next(lines, index)
        if index >= len(lines):
            break
        line = lines[index]
        level = _indent(line)
        if level < indent or (level == indent and _is_item(line)):
            break
        if level > indent:
            raise ContentError(f'the line {line!r} is indented more than its mapping')
        found = KEY.match(line.strip())
        if not found:
            raise ContentError(f'the line {line!r} is not a key and a value')
        key, rest = _unquote_key(found.group(1)), (found.group(2) or '').strip()
        index += 1
        if not rest or rest.startswith('#'):
            value, index = _nested(lines, index, indent, allow_same_level_list=True)
        else:
            value, index = _value(rest, lines, index, indent)
        result[key] = value
    return result, index


def _sequence(lines: list[str], index: int, indent: int) -> tuple[list, int]:
    items: list = []
    lines = list(lines)
    while True:
        index = _next(lines, index)
        if index >= len(lines):
            break
        line = lines[index]
        level = _indent(line)
        if level != indent or not _is_item(line):
            if level > indent:
                raise ContentError(f'the line {line!r} is indented more than its list')
            break
        rest = line.strip()[1:].strip()
        if not rest or rest.startswith('#'):
            value, index = _nested(lines, index + 1, indent, allow_same_level_list=False)
        elif rest[:1] not in '"\'[{|>' and KEY.match(rest):
            # A mapping that starts on the dash's line: read it as if the dash were a space.
            lines[index] = ' ' * (indent + 2) + rest
            value, index = _mapping(lines, index, indent + 2)
        else:
            value, index = _value(rest, lines, index + 1, indent)
        items.append(value)
    return items, index


# ---- one plugin root


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as error:
        raise ContentError(f'{path} cannot be read: {error}') from error


def _markdown(path: Path) -> tuple[dict, str]:
    text = _read_text(path)
    try:
        return split_frontmatter(text)
    except (ContentError, ValueError) as error:
        raise ContentError(f'the frontmatter of {path} cannot be read: {error}') from error


def _text(value) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _paths(manifest: dict, key: str) -> list[str]:
    value = manifest.get(key)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _inside(root: Path, rel: str) -> Path | None:
    """`rel` read from the root, when it stays inside the root."""
    path = (root / rel).resolve()
    base = root.resolve()
    return path if path == base or base in path.parents else None


def _folders(root: Path, manifest: dict, default: str, key: str, problems: list[str]) -> list[Path]:
    found = [root / default]
    for rel in _paths(manifest, key):
        path = _inside(root, rel)
        if path is None:
            problems.append(f'{MANIFEST_TEXT}: {key} names {rel}, which is outside the plugin root')
        elif path not in found:
            found.append(path)
    return found


def _skills(root: Path, manifest: dict, problems: list[str]) -> list[dict]:
    skills = []
    seen: set[str] = set()
    for folder in _folders(root, manifest, 'skills', 'skills', problems):
        candidates = [folder] if (folder / SKILL_FILE).is_file() else \
            sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
        for skill_dir in candidates:
            path = skill_dir / SKILL_FILE
            if not path.is_file() or skill_dir.name in seen:
                continue
            try:
                data, body = _markdown(path)
            except ContentError as error:
                problems.append(str(error))
                continue
            seen.add(skill_dir.name)
            skills.append({'skill': skill_dir.name, 'path': str(path),
                           'name': _text(data.get('name')) or skill_dir.name,
                           'description': _text(data.get('description')) or '',
                           'disable_model_invocation': data.get('disable-model-invocation') is True,
                           'frontmatter': data, 'body': body})
    return skills


def _markdown_files(folder: Path, recursive: bool) -> list[Path]:
    if folder.is_file():
        return [folder] if folder.suffix == '.md' else []
    if not folder.is_dir():
        return []
    found = folder.rglob('*.md') if recursive else folder.glob('*.md')
    return sorted(p for p in found if p.is_file())


def _first_line(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip().lstrip('#').strip()
        if stripped:
            return stripped
    return ''


def _commands(root: Path, manifest: dict, problems: list[str]) -> list[dict]:
    commands = []
    seen: set[str] = set()
    for folder in _folders(root, manifest, 'commands', 'commands', problems):
        for path in _markdown_files(folder, recursive=True):
            rel = path.relative_to(folder) if folder.is_dir() else Path(path.name)
            name = ':'.join(rel.with_suffix('').parts)
            if name in seen:
                continue
            try:
                data, body = _markdown(path)
            except ContentError as error:
                problems.append(str(error))
                continue
            seen.add(name)
            commands.append({'command': name, 'path': str(path),
                             'description': _text(data.get('description')) or _first_line(body),
                             'argument_hint': _text(data.get('argument-hint')), 'frontmatter': data, 'body': body})
    return commands


def _tools(value) -> list[str] | None:
    if value is None:
        return None
    items = value if isinstance(value, list) else str(value).split(',')
    return [str(item).strip() for item in items if str(item).strip()]


def _agents(root: Path, manifest: dict, problems: list[str]) -> list[dict]:
    agents = []
    seen: set[str] = set()
    for folder in _folders(root, manifest, 'agents', 'agents', problems):
        for path in _markdown_files(folder, recursive=False):
            try:
                data, body = _markdown(path)
            except ContentError as error:
                problems.append(str(error))
                continue
            name = _text(data.get('name')) or path.stem
            if name in seen:
                problems.append(f'{path}: a second agent named {name} is left out')
                continue
            seen.add(name)
            temperature = data.get('temperature')
            agents.append({'name': name, 'path': str(path), 'description': _text(data.get('description')) or '',
                           'tools': _tools(data.get('tools')), 'model': _text(data.get('model')),
                           'effort': _text(data.get('effort')),
                           'temperature': temperature if isinstance(temperature, (int, float))
                           and not isinstance(temperature, bool) else None,
                           'frontmatter': data, 'body': body})
    return agents


def _server_map(value, where: str, problems: list[str]) -> dict:
    if isinstance(value, dict) and isinstance(value.get('mcpServers'), dict):
        value = value['mcpServers']
    if not isinstance(value, dict):
        problems.append(f'{where} holds no map of MCP servers')
        return {}
    return value


def _mcp_file(root: Path, rel: str, problems: list[str]) -> dict:
    path = _inside(root, rel)
    if path is None:
        problems.append(f'{MANIFEST_TEXT}: mcpServers names {rel}, which is outside the plugin root')
        return {}
    try:
        data = json.loads(_read_text(path))
    except (ContentError, ValueError) as error:
        problems.append(f'{rel} cannot be read as JSON: {error}')
        return {}
    return _server_map(data, rel, problems)


def _mcp_servers(root: Path, manifest: dict, problems: list[str]) -> list[dict]:
    sources: list[tuple[str, dict]] = []
    if (root / MCP_FILE).is_file():
        sources.append((MCP_FILE, _mcp_file(root, MCP_FILE, problems)))
    declared = manifest.get('mcpServers')
    for item in declared if isinstance(declared, list) else [] if declared is None else [declared]:
        if isinstance(item, str):
            sources.append((MANIFEST_TEXT, _mcp_file(root, item, problems)))
        else:
            sources.append((MANIFEST_TEXT, _server_map(item, f'{MANIFEST_TEXT} mcpServers', problems)))
    servers = []
    seen: set[str] = set()
    for source, mapping in sources:
        for name, config in mapping.items():
            if name in seen:
                problems.append(f'{source}: a second MCP server named {name} is left out')
                continue
            if not isinstance(config, dict):
                problems.append(f'{source}: the MCP server {name} is not an object')
                continue
            seen.add(name)
            servers.append({'name': name, 'source': source, 'config': config})
    return servers


def _output_styles(root: Path, manifest: dict, problems: list[str]) -> list[dict]:
    styles = []
    for folder in _folders(root, manifest, 'output-styles', 'outputStyles', problems):
        for path in _markdown_files(folder, recursive=False):
            try:
                data, body = _markdown(path)
            except ContentError as error:
                problems.append(str(error))
                continue
            styles.append({'name': _text(data.get('name')) or path.stem, 'path': str(path),
                           'description': _text(data.get('description')) or '',
                           'keep_coding_instructions': data.get('keep-coding-instructions') is True,
                           'frontmatter': data, 'body': body})
    return styles


def read_plugin(root: Path) -> dict:
    """One plugin root's content. ContentError when its manifest cannot be read or names no plugin."""
    root = Path(root)
    try:
        manifest = json.loads(_read_text(root / MANIFEST))
    except (ContentError, ValueError) as error:
        raise ContentError(f'the plugin root {root} has no readable {MANIFEST_TEXT}: {error}') from error
    name = manifest.get('name') if isinstance(manifest, dict) else None
    if not isinstance(name, str) or not name:
        raise ContentError(f'the plugin root {root} has no name in {MANIFEST_TEXT}')
    problems: list[str] = []
    return {'name': name, 'version': _text(manifest.get('version')), 'root': str(root),
            'skills': _skills(root, manifest, problems), 'commands': _commands(root, manifest, problems),
            'agents': _agents(root, manifest, problems), 'mcp_servers': _mcp_servers(root, manifest, problems),
            'output_styles': _output_styles(root, manifest, problems), 'problems': problems}


# ---- the runner's command


def append_log(data: Path, line: dict) -> None:
    """One line appended to `<data_folder>/content-log.jsonl`, the content's own log: the bridge's log
    (`bridge-log.jsonl`) holds the hook calls alone, so delivering content changes none of its lines."""
    try:
        Path(data).mkdir(parents=True, exist_ok=True)
        with open(Path(data) / CONTENT_LOG, 'a', encoding='utf-8', newline='\n') as handle:
            handle.write(json.dumps(line) + '\n')
    except OSError:
        pass  # The log is evidence beside the answer; losing a line changes nothing delivered.


def run(options: dict, envelope: dict, data: Path) -> dict:
    """The runner's `content`: every plugin root of the options read, each with its data folder
    (`<data_folder>/plugins/<name>`, as its hook entries get it); one line with each plugin's counts in the
    content's log."""
    try:
        plugins = []
        for root in options['plugin_roots']:
            plugin = read_plugin(Path(root))
            plugin['data'] = str(Path(data) / 'plugins' / plugin['name'])
            plugins.append(plugin)
        answer = {'ok': True, 'plugins': plugins}
    except ContentError as error:
        answer = {'ok': False, 'error': str(error), 'plugins': []}
    counts = [{'plugin': p['name'], **{kind: len(p[kind]) for kind in KINDS}, 'problems': len(p['problems'])}
              for p in answer['plugins']]
    append_log(Path(data), {'time': datetime.now(UTC).isoformat(), 'source': 'runner', 'command': 'content',
                            'content': counts, 'error': answer.get('error')})
    return answer
