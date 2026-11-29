"""The payload recorder: the command set, the scrub that takes machine paths and ids out of a payload, and the
payload files under `probes/payloads/`.

The recorder itself is `hook.py` (Claude Code's PreToolUse and PostToolUse) and `opencode/index.js` (opencode's
`execute.before`, `execute.after` and the shell domain's `create.before`); each writes the event exactly as the
harness gave it and runs no recorded command. `run.py` drives the sessions and writes the records and the payload
files.

A payload file, `probes/payloads/<harness>-<version>/<tool>-<agent kind>-<command slug>.json` with `<harness>`
`claude-code` or `opencode`, is one JSON object: `payload`, the recorded event with every machine path, session id
and transcript path replaced by a placeholder; `command`, the command of the set; `expected_decision`,
`uv_enforce.verdict(command, cwd_has_uv, False)` at the pinned craft-collection, computed when it was recorded;
`cwd_has_uv`, whether the recorded working folder was a uv project; and, for a subagent, `agent_id`, the subagent's
id as the payload carries it. The user shell's file is `opencode-<version>/user-shell.json`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
PAYLOADS = REPO / 'probes' / 'payloads'
COMMANDS = (
    ('pip-install-requests', 'pip install requests'),
    ('python-m-pip-install-x', 'python -m pip install x'),
    ('py-3-m-pip-install-x', 'py -3 -m pip install x'),
    ('uv-pip-install-x', 'uv pip install x'),
    ('grep-pip-install-docs', 'grep "pip install" docs'),
)
POST_COMMAND = 'echo toolframe-probe'
HARNESS_FOLDERS = {'claude': 'claude-code', 'opencode': 'opencode'}
DECISIONS = ('block', 'allow')
USER_SHELL = 'user-shell.json'
# A string that still names a place on this machine: a drive path, a Git Bash drive or temporary-folder path, or
# the user's AppData folder.
MACHINE = re.compile(r'(?<![A-Za-z0-9])[A-Za-z]:[\\/]|(?<![\w.])/(?:[A-Za-z]|tmp)/|AppData', re.IGNORECASE)
# Values replaced whole by their key: the transcript path, and the processor's identifier, revision and count, which
# name the machine without being a path or a name.
WHOLE_KEYS = {
    'transcript_path': '<transcript-path>',
    'PROCESSOR_IDENTIFIER': '<processor-identifier>',
    'PROCESSOR_REVISION': '<processor-revision>',
    'NUMBER_OF_PROCESSORS': '<processor-count>',
}


def expected_decision(craft_collection: str | Path, command: str, cwd_has_uv: bool) -> str:
    """`uv_enforce.verdict(command, cwd_has_uv, False)` of the craft-collection clone at `craft_collection`."""
    from probes.homes import sessions

    return sessions.uv_enforce(str(craft_collection)).verdict(command, cwd_has_uv, False)


def cwd_is_uv_project(craft_collection: str | Path, cwd: str | None) -> bool:
    from probes.homes import sessions

    return bool(sessions.uv_enforce(str(craft_collection)).cwd_is_uv_project(cwd))


# ---- file names


def payload_folder(harness: str, version: str, root: Path = PAYLOADS) -> Path:
    return Path(root) / f'{HARNESS_FOLDERS[harness]}-{version}'


def payload_path(harness: str, version: str, tool: str, kind: str, slug: str, root: Path = PAYLOADS) -> Path:
    return payload_folder(harness, version, root) / f'{tool}-{kind}-{slug}.json'


def user_shell_path(version: str, root: Path = PAYLOADS) -> Path:
    return payload_folder('opencode', version, root) / USER_SHELL


def slug_of(command: str) -> str:
    return dict((c, s) for s, c in COMMANDS)[command]


# ---- reading a recording


def recording_command(event: Any) -> str | None:
    """The shell command an event carries: Claude Code's `tool_input.command`, opencode's `input.command` (or,
    in the two-argument form `{input, output}`, `output.args.command`), the shell domain's `command`."""
    if not isinstance(event, dict):
        return None
    for path in (('tool_input', 'command'), ('output', 'args', 'command'), ('input', 'command')):
        node: Any = event
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, str):
            return node
    command = event.get('command')
    return command if isinstance(command, str) and 'env' in event else None


def event_call_id(event: Any) -> str | None:
    """The tool call id an event carries: opencode's `id` (or `input.callID` in the two-argument form), Claude
    Code's `tool_use_id`."""
    if not isinstance(event, dict):
        return None
    if isinstance(event.get('input'), dict) and 'output' in event:
        value = event['input'].get('callID')
    else:
        value = event.get('id', event.get('tool_use_id'))
    return value if isinstance(value, str) else None


def stub_call_ids(log: Iterable[dict]) -> list[str]:
    """The ids of the tool calls the stub answered, in its log's order."""
    ids = []
    for entry in log:
        reply = entry.get('reply')
        if isinstance(reply, dict) and isinstance(reply.get('id'), str):
            ids.append(reply['id'])
    return ids


# ---- the scrub


def _variants(folder: str) -> list[str]:
    forward = folder.replace('\\', '/').rstrip('/')
    found = [forward, forward.replace('/', '\\')]
    drive = re.match(r'^([A-Za-z]):/(.*)$', forward)
    if drive:
        found.append(f'/{drive.group(1).lower()}/{drive.group(2)}')
    return found


def _name_pattern(names: Iterable[str]) -> re.Pattern | None:
    words = sorted({n for n in names if n}, key=len, reverse=True)
    if not words:
        return None
    return re.compile(r'(?<![A-Za-z0-9])(?:' + '|'.join(re.escape(w) for w in words) + r')(?![A-Za-z0-9])',
                      re.IGNORECASE)


@dataclass
class Scrub:
    """Replaces, in every string of a JSON value, each of `ids` (exact text) and each folder of `paths` (in its
    Windows, forward-slash and Git Bash forms, longest first) by its placeholder, and the whole value of each key of
    `WHOLE_KEYS`. A string that still names a place on this machine, or holds one of `names` (the user's and the
    computer's names) as a word, is then replaced whole, by `<machine-path>` or `<machine-value>`. Keys stay as
    the harness gave them."""

    paths: list[tuple[str, str]]
    ids: list[tuple[str, str]]
    names: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        pairs = [(variant, placeholder) for folder, placeholder in self.paths for variant in _variants(folder)]
        pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._paths = [(re.compile(re.escape(text), re.IGNORECASE), placeholder) for text, placeholder in pairs]
        self._names = _name_pattern(self.names)

    def text(self, value: str) -> str:
        for text, placeholder in self.ids:
            if text:
                value = value.replace(text, placeholder)
        for pattern, placeholder in self._paths:
            value = pattern.sub(lambda _: placeholder, value)
        if MACHINE.search(value):
            return '<machine-path>'
        if self._names is not None and self._names.search(value):
            return '<machine-value>'
        return value

    def __call__(self, value: Any, key: str | None = None) -> Any:
        if key in WHOLE_KEYS and isinstance(value, str):
            return WHOLE_KEYS[key]
        if isinstance(value, dict):
            return {k: self(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self(v) for v in value]
        if isinstance(value, str):
            return self.text(value)
        return value


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def leftovers(value: Any, names: Iterable[str]) -> list[str]:
    """The strings of `value` that still name a place on this machine or hold one of `names` as a word."""
    pattern = _name_pattern(names)
    return [s for s in _strings(value) if MACHINE.search(s) or (pattern is not None and pattern.search(s))]


# ---- the payload file


def payload_file(
    recording: dict,
    *,
    scrub: Scrub,
    names: Iterable[str],
    command: str,
    expected_decision: str,
    cwd_has_uv: bool,
    harness: str,
    harness_version: str,
    tool: str | None,
    kind: str | None,
    agent_id: str | None = None,
    **extra: Any,
) -> dict:
    """The payload file of one recording; ValueError when a machine path or name would remain in it."""
    data: dict[str, Any] = {
        'payload': scrub(recording),
        'command': command,
        'expected_decision': expected_decision,
        'cwd_has_uv': cwd_has_uv,
        'harness': harness,
        'harness_version': harness_version,
        'tool': tool,
        'agent_kind': kind,
    }
    if agent_id is not None:
        data['agent_id'] = scrub.text(agent_id)
    data.update(extra)
    left = leftovers(data, names)
    if left:
        raise ValueError(f'a machine path or name would remain in the payload file: {left[:3]}')
    return data


def payload_problems(data: Any, *, names: Iterable[str], harness: str | None = None, user_shell: bool = False) -> list[str]:
    """Why `data` is not a valid payload file; [] when it is."""
    if not isinstance(data, dict) or not isinstance(data.get('payload'), dict):
        return ['payload: an object is required']
    problems = []
    strings = set(_strings(data['payload']))
    if not user_shell or 'command' in data:
        if data.get('command') not in {c for _, c in COMMANDS}:
            problems.append(f'command: {data.get("command")!r} is not one of the command set')
        if data.get('command') not in strings:
            problems.append('command: it does not appear as a string in the payload')
        if data.get('expected_decision') not in DECISIONS:
            problems.append(f'expected_decision: {data.get("expected_decision")!r} is not block or allow')
        if not isinstance(data.get('cwd_has_uv'), bool):
            problems.append('cwd_has_uv: a boolean is required')
    if 'agent_id' in data and data['agent_id'] not in strings:
        problems.append('agent_id: it does not appear as a string in the payload')
    if harness == 'claude' and not user_shell and data['payload'].get('hook_event_name') != 'PreToolUse':
        problems.append('payload.hook_event_name: PreToolUse is required')
    left = leftovers(data, names)
    if left:
        problems.append(f'a machine path or name remains: {left[:3]}')
    return problems


def load_payloads(root: Path = PAYLOADS) -> list[tuple[Path, dict]]:
    """Every payload file under `root`, read, in name order."""
    root = Path(root)
    if not root.is_dir():
        return []
    return [(path, json.loads(path.read_text(encoding='utf-8'))) for path in sorted(root.glob('*/*.json'))]
