"""Reading what an opencode session showed, with no run of a harness: the model requests the stub logged, the
listings the test entry wrote, the output of the plugin commands, the Git specifier, and the facts about the
craft-collection skill folders that use the plugin folder variable.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from probes import stub_model

VARIABLE = 'CLAUDE_PLUGIN_ROOT'
KINDS = ('skills', 'commands', 'agents')
SKILL_BLOCK = re.compile(r'<available_skills>(.*?)</available_skills>', re.DOTALL)
SKILL_ID = re.compile(r'<id>([^<]+)</id>')
VARIABLE_PATH = re.compile(r'\$\{CLAUDE_PLUGIN_ROOT\}/[^\s"\'`<>)\]]*')
PIN = re.compile(r'[#@][0-9a-f]{40}')


# ---- what the model was offered


def skill_ids_in_prompt(text: str) -> list[str]:
    """The ids in the `<available_skills>` block of a system prompt, in order, duplicates kept."""
    found = SKILL_BLOCK.search(text or '')
    return SKILL_ID.findall(found.group(1)) if found else []


def _first_offering(log: list[dict], conversation: str) -> dict | None:
    """The body of the first model request of `conversation` that offers tools."""
    for entry in stub_model.model_requests(log):
        body = entry['body']
        if stub_model.conversation_of(body) == conversation and body.get('tools'):
            return body
    return None


def _text(content: Any) -> str:
    return ''.join(stub_model._texts(content))


def _system_text(body: Mapping) -> str:
    return '\n'.join(_text(m.get('content')) for m in body.get('messages', []) if m.get('role') == 'system')


def offered_skill_ids(log: list[dict], conversation: str) -> list[str]:
    """The skill ids the first tool-offering request of `conversation` lists in its system prompt."""
    body = _first_offering(log, conversation)
    return skill_ids_in_prompt(_system_text(body)) if body else []


def offered_subagents(log: list[dict], conversation: str) -> list[str]:
    """The subagent names the `subagent` tool's description lists, in the first tool-offering request."""
    body = _first_offering(log, conversation)
    for tool in (body or {}).get('tools') or []:
        function = tool.get('function') or tool
        if function.get('name') != 'subagent':
            continue
        description = str(function.get('description') or '')
        _, _, tail = description.partition('Available subagents:')
        return re.findall(r'^- ([^\s:]+):', tail, re.MULTILINE)
    return []


def log_holds(log: list[dict], conversation: str, text: str) -> bool:
    """Whether any model request of `conversation` carries `text` in its messages."""
    for entry in stub_model.model_requests(log):
        body = entry['body']
        if stub_model.conversation_of(body) == conversation and text in json.dumps(body['messages']):
            return True
    return False


def system_holds(log: list[dict], conversation: str, text: str) -> bool:
    """Whether the system prompt of the first tool-offering request of `conversation` carries `text`."""
    body = _first_offering(log, conversation)
    return bool(body) and text in _system_text(body)


def any_system_holds(log: list[dict], conversation: str, text: str) -> bool:
    """Whether the system prompt of any tool-offering request of `conversation` carries `text`."""
    return any(
        stub_model.conversation_of(entry['body']) == conversation
        and entry['body'].get('tools')
        and text in _system_text(entry['body'])
        for entry in stub_model.model_requests(log)
    )


# ---- what the entry listed


def read_listing(folder: Path, when: str) -> dict | None:
    """The listing the test entry wrote at `when` (`setup` or `context`) into `folder`; None when absent."""
    path = Path(folder) / f'listing-{when}.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def entries(listing: Mapping | None, kind: str, name: str) -> list[dict]:
    """The entries of `kind` in a listing named `name`: a command by its name, any other kind by its id."""
    items = (listing or {}).get(kind)
    if not isinstance(items, list):
        return []
    key = 'name' if kind == 'commands' else 'id'
    return [item for item in items if isinstance(item, dict) and item.get(key) == name]


def norm_path(path: str) -> str:
    """A path with forward slashes and without the `\\\\?\\` prefix."""
    text = str(path).replace('\\', '/')
    return text[4:] if text.startswith('//?/') else text


def under(path: str, root: str) -> bool:
    """Whether `path` lies below `root`, comparing with forward slashes and without regard to case."""
    base = norm_path(root).rstrip('/').lower() + '/'
    return norm_path(path).lower().startswith(base)


def leaked_real_skills(listing: Mapping | None, roots: Iterable[str]) -> list[str]:
    """The ids of the skills a listing holds from the real user's skill roots, sorted."""
    roots = list(roots)
    found = {
        entry.get('id')
        for entry in (listing or {}).get('skills', []) or []
        if isinstance(entry, dict) and any(under(str(entry.get('path', '')), root) for root in roots)
    }
    return sorted(name for name in found if name)


def skill_list(listing: Mapping | None, condition: str) -> dict:
    """The skills a listing holds, as the evidence of a skill list: id, name and path with forward slashes."""
    skills = (listing or {}).get('skills')
    return {
        'condition': condition,
        'skills': [
            {'id': item.get('id'), 'name': item.get('name'), 'path': norm_path(str(item.get('path', '')))}
            for item in (skills if isinstance(skills, list) else [])
            if isinstance(item, dict)
        ],
    }


def count_loads(listing: Mapping | None, offered: list[str], skill: str) -> dict:
    """How many times `skill` loaded: its entries in the listing, its ids in the prompt's list, and the paths."""
    found = entries(listing, 'skills', skill)
    in_prompt = offered.count(skill)
    return {
        'listing': len(found),
        'prompt': in_prompt,
        'twice': len(found) > 1 or in_prompt > 1,
        'paths': [norm_path(str(entry.get('path', ''))) for entry in found],
    }


def listed_by(conditions: Mapping[str, Mapping[str, bool]]) -> dict[str, list[str]]:
    """Per kind, the conditions (in order) in which the kind's test content was listed."""
    return {kind: [name for name, seen in conditions.items() if seen.get(kind)] for kind in KINDS}


def lists_by_itself(conditions: Mapping[str, Mapping[str, bool]], alone: str = 'package-only') -> dict[str, bool]:
    """Per kind, whether the package's folder alone, with an entry that registers nothing, got it listed."""
    seen = conditions.get(alone, {})
    return {kind: bool(seen.get(kind)) for kind in KINDS}


# ---- the skill tool's result


def parse_skill_result(text: str) -> dict:
    """What a `skill` tool result shows: for a loaded skill its name, base directory, sampled files, whether it says
    that relative paths are relative to that directory, and how many `${CLAUDE_PLUGIN_ROOT}` it left unexpanded; for
    a failed load the error message."""
    head = re.match(r'<skill_content name="([^"]*)">', text or '')
    if not head:
        try:
            message = json.loads(text)['error']['message']
        except (ValueError, KeyError, TypeError):
            return {'loaded': False}
        return {'loaded': False, 'error': message}
    base = re.search(r'^Base directory for this skill: (.*)$', text, re.MULTILINE)
    body = text[: base.start()] if base else text
    files = re.findall(r'<file>(.*?)</file>', text)
    return {
        'loaded': True,
        'name': head.group(1),
        'base_directory': base.group(1).strip() if base else None,
        'relative_paths_note': 'Relative paths in this skill' in text,
        'files': files,
        'plugin_folder_variable': body.count('${' + VARIABLE + '}'),
    }


# ---- the plugin commands' output


def parse_plugin_list(output: str) -> list[dict]:
    """The rows of `plugin list`: id, version and source."""
    rows = []
    header = False
    for line in output.splitlines():
        parts = line.split(None, 2)
        if parts[:3] == ['ID', 'VERSION', 'SOURCE']:
            header = True
        elif header and len(parts) == 3:
            rows.append({'id': parts[0], 'version': parts[1], 'source': parts[2].strip()})
    return rows


def parse_plugin_check(output: str) -> list[dict]:
    """The rows of `plugin check`: id, version and state (`current`, `update available`)."""
    rows = []
    for line in output.splitlines():
        found = re.match(r'^\s+(\S+)\s+(\S+)\s+\((.+)\)\s*$', line)
        if found:
            rows.append({'id': found.group(1), 'version': found.group(2), 'state': found.group(3)})
    return rows


# ---- the Git specifier


def git_specifier(bare: str | Path, ref: str, subfolder: str) -> str:
    """The specifier of a package in a subfolder of a local bare repository, through a `file://` URL: its commit
    pin or branch after `#`, its subfolder after `::path:`."""
    where = norm_path(str(bare))
    url = 'file:///' + where if re.match(r'^[A-Za-z]:/', where) else 'file://' + where
    return f'git+{url}#{ref}::path:{subfolder}'


def specifier_problems(spec: str) -> list[str]:
    """What a Git specifier lacks of the three things the install probe needs: a `file://` URL, a `::path:`
    subfolder and a 40-digit commit pin (`#<sha>` or `@<sha>`)."""
    problems = []
    if 'file://' not in spec:
        problems.append('no file:// URL')
    if '::path:' not in spec:
        problems.append('no ::path: subfolder')
    if not PIN.search(spec):
        problems.append('no commit pin')
    return problems


def installed_copies(root: str | Path, package: str, marker: str) -> list[dict]:
    """The installed folders of an npm-style package under `root` (`<...>/node_modules/<package>`), in path order,
    each with whether it holds the file `marker`. An update installs into a new folder, so the copies tell whether
    the new commit's file arrived."""
    base = Path(root)
    if not base.is_dir():
        return []
    folders = sorted(p for p in base.rglob(package) if p.is_dir() and p.parent.name == 'node_modules')
    return [{'folder': folder.as_posix(), 'holds': (folder / marker).is_file()} for folder in folders]


# ---- the craft-collection skill folders and the plugin folder variable


def skill_folders(craft_collection: str | Path) -> list[str]:
    """The skill folders (`plugins/<plugin>/skills/<skill>`, relative, with forward slashes) of the clone that hold
    a file naming the plugin folder variable."""
    root = Path(craft_collection)
    found = []
    for folder in sorted((root / 'plugins').glob('*/skills/*')):
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob('*')):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                continue
            if VARIABLE in text:
                found.append(folder.relative_to(root).as_posix())
                break
    return found


def variable_paths(text: str) -> list[str]:
    """The distinct `${CLAUDE_PLUGIN_ROOT}/...` paths a text names, in order."""
    seen: dict[str, None] = {}
    for path in VARIABLE_PATH.findall(text):
        seen.setdefault(path.rstrip('.,;:'), None)
    return list(seen)


def reach(path: str, plugin_root: Path, skill: str) -> dict:
    """How a variable path of a skill's text reaches its file: through the plugin root the variable names, and
    through the skill's own folder when the path points into it (the form a skill-relative path takes)."""
    rel = path.removeprefix('${' + VARIABLE + '}/')
    own = f'skills/{skill}/'
    in_own = rel.startswith(own) or rel.rstrip('/') == f'skills/{skill}'
    skill_relative = rel[len(own):] if rel.startswith(own) else None
    return {
        'path': path,
        'by_plugin_root': (Path(plugin_root) / rel).exists(),
        'in_own_folder': in_own,
        'skill_relative': skill_relative,
        'by_skill_folder': bool(skill_relative) and (Path(plugin_root) / 'skills' / skill / skill_relative).exists(),
    }


def name_collisions(skill_dirs: Iterable[Path]) -> dict[str, list[str]]:
    """The skill folder names that more than one of the `skills` folders holds, with the folders."""
    seen: dict[str, list[str]] = {}
    for folder in skill_dirs:
        for child in sorted(Path(folder).iterdir()):
            if child.is_dir():
                seen.setdefault(child.name, []).append(str(folder))
    return {name: dirs for name, dirs in seen.items() if len(dirs) > 1}
