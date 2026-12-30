"""Each side's ending, read as the parity classes compare it.

- A decision (`decision` class): `direct_decision` reads a script's ending as Claude Code does, `ending_decision` an
  entry's ending in the runner's log.
- A state (`state` class): `direct_clean` and `ending_clean`, exit 0 with empty stdout on each side.
- An output (`output` class), one string per side: `none`, `context:<text>` or `failure`. The direct side is read by
  the event's rule (`direct_output`): for UserPromptSubmit and SessionStart, on exit 0, the context is
  `hookSpecificOutput.additionalContext` when stdout is a JSON object holding it as a string, and the whole stdout,
  trimmed, when stdout is not JSON and not empty; a JSON object without it gives none. For PostToolUse only a JSON
  `additionalContext`, or a block's `reason`, is context. For Stop a JSON block's `reason`, exit 2's stderr, or a JSON
  `additionalContext` is the text the turn continues with. Any other ending is a failure. The opencode side
  (`delivered`) is what the stand-in plugin context captured for the entry: for UserPromptSubmit the entry's block
  `<hook-context entry="<entry id>">text</hook-context>` appended to the prompt text; for SessionStart the
  instruction entry put under the entry's key (`own_key`); for PostToolUse that instruction entry; for PostToolUse and
  Stop a synthetic message, holding the entry's block or, when the entry is the only one of its event that hands on a
  text (`listed`), its whole text. Nothing captured is `none`.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re


def direct_decision(code: int | None, stdout: bytes) -> str:
    """A script's ending as Claude Code reads it: exit 2, or exit 0 with a deny, ask or block on stdout, is a deny;
    exit 0 otherwise is no opinion; anything else is a failure, which no comparison accepts."""
    if code == 2:
        return 'deny'
    if code != 0:
        return 'failure'
    try:
        answer = json.loads(stdout.decode('utf-8', 'replace')) if stdout.strip() else None
    except ValueError:
        return 'no-opinion'
    if not isinstance(answer, dict):
        return 'no-opinion'
    specific = answer.get('hookSpecificOutput')
    decision = specific.get('permissionDecision') if isinstance(specific, dict) else None
    if decision in ('deny', 'ask') or answer.get('decision') == 'block':
        return 'deny'
    return 'no-opinion'


def ending_decision(ending: dict) -> str:
    """An entry's ending in the runner's log as a decision: `ask` is decided as a deny there too."""
    kind = ending.get('ending') if isinstance(ending, dict) else None
    return {'deny': 'deny', 'ask': 'deny', 'no-opinion': 'no-opinion'}.get(kind, 'failure')


def direct_clean(code: int | None, stdout: bytes) -> bool:
    return code == 0 and stdout == b''


def ending_clean(ending: dict | None) -> bool:
    """The opencode side of exit 0 with empty stdout: the log keeps no stdout, so exit 0, no opinion, no reason (an
    entry that printed text that is not JSON gets a reason), and no context."""
    return (isinstance(ending, dict) and ending.get('exit_code') == 0 and ending.get('ending') == 'no-opinion'
            and not ending.get('reason') and not ending.get('context'))


def _json_object(stdout: bytes) -> tuple[bool, object]:
    """Whether stdout parses as JSON, and the value."""
    text = stdout.decode('utf-8', 'replace')
    if not text.strip():
        return False, None
    try:
        return True, json.loads(text)
    except ValueError:
        return False, None


def _additional(answer: object) -> str | None:
    specific = answer.get('hookSpecificOutput') if isinstance(answer, dict) else None
    value = specific.get('additionalContext') if isinstance(specific, dict) else None
    return value if isinstance(value, str) else None


def _context(text: str | None) -> str:
    return 'none' if text is None else f'context:{text}'


def direct_output(event: str, code: int | None, stdout: bytes, stderr: bytes) -> str:
    """The direct side's output for an entry of `event`: `none`, `context:<text>` or `failure`."""
    stdout = stdout or b''
    if event == 'Stop' and code == 2:
        return _context(stderr.decode('utf-8', 'replace').strip() or 'exited 2 with no reason on stderr')
    if code != 0:
        return 'failure'
    parsed, answer = _json_object(stdout)
    if event in ('UserPromptSubmit', 'SessionStart'):
        if parsed:
            if isinstance(answer, dict):
                return _context(_additional(answer))
            return _context(stdout.decode('utf-8', 'replace').strip())
        text = stdout.decode('utf-8', 'replace').strip()
        return _context(text or None)
    if not (parsed and isinstance(answer, dict)):
        return 'none'
    if answer.get('decision') == 'block':
        return _context(str(answer.get('reason') or ''))
    return _context(_additional(answer))


def ending_output(ending: dict | None) -> str | None:
    """`failure` for an opencode ending that is not exit 0 (a Stop's exit 2 asks to continue), else None."""
    if not isinstance(ending, dict):
        return 'failure'
    if ending.get('exit_code') == 0 or (ending.get('exit_code') == 2 and ending.get('continue')):
        return None
    return 'failure'


# The one place a hook writes the time it reads from its own clock: governance_notice, on a file that is gone. Every
# other time it writes, such as a file's change, is the same on both sides.
CLOCK = re.compile(r'(?<=\(noticed )\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d(?=\))')


def same_but_clock(direct: str, opencode: str, since: float | None, turned: float, until: float) -> bool:
    """Whether two outputs are the same text but for the time each side read from its own clock (`CLOCK`). There each
    side's time has the same form and offset and lies in that side's own run: the direct side's between `since` and
    `turned`, the opencode side's, which runs after it, between `turned` and `until`. Times are to the second."""
    if direct == opencode:
        return True
    if since is None or CLOCK.sub('<now>', direct) != CLOCK.sub('<now>', opencode):
        return False

    def within(stamp: str, start: float, end: float) -> bool:
        return int(start) <= datetime.datetime.fromisoformat(stamp).timestamp() <= end

    return all(one[19:] == other[19:] and within(one, since, turned) and within(other, turned, until)
               for one, other in zip(CLOCK.findall(direct), CLOCK.findall(opencode)))


def _blocks(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(r'<hook-context entry="([^"]*)">(.*?)</hook-context>', text, re.DOTALL):
        body = match.group(2)
        if body.startswith('\n'):
            body = body[1:]
        if body.endswith('\n'):
            body = body[:-1]
        found[match.group(1)] = body
    return found


def own_key(key: object, entry: str, source: str | None = None) -> bool:
    """Whether `key` is the instruction key of `entry`: `toolframe.`, the id lowercased with `/` written `.` and every
    other character outside `[a-z0-9._-]` written `-`, then `.` and the first 8 hex digits of the id's SHA-256, and,
    for a SessionStart, `.` and its `source`, as the plugin's `entryKey` writes it (opencode 2.2.5 refuses a key with a
    slash)."""
    readable = re.sub(r'[^a-z0-9._-]', '-', entry.lower().replace('/', '.'))
    digest = hashlib.sha256(entry.encode('utf-8')).hexdigest()[:8]
    base = f'toolframe.{readable}.{digest}'
    return key == (f'{base}.{source}' if source else base)


def delivered(entry: str, event: str, capture: dict, listed: list[str], source: str | None = None) -> str:
    """What the plugin delivered for `entry` during one call, from the stand-in context's capture; `listed` holds the
    listed entries of the call's event that may hand on a text, and `source` a SessionStart's."""
    if event == 'UserPromptSubmit':
        for prompt in capture.get('prompts') or []:
            after = prompt.get('after') if isinstance(prompt, dict) else None
            if isinstance(after, str):
                blocks = _blocks(after)
                if entry in blocks:
                    return _context(blocks[entry])
        return 'none'
    if event in ('SessionStart', 'PostToolUse'):
        values = [put.get('value') for put in capture.get('instructions') or []
                  if isinstance(put, dict) and own_key(put.get('key'), entry, source)]
        if values:
            return _context(str(values[-1]))
    if event in ('PostToolUse', 'Stop'):
        texts = [str(item.get('text')) for item in capture.get('synthetic') or [] if isinstance(item, dict)]
        for text in texts:
            blocks = _blocks(text)
            if entry in blocks:
                return _context(blocks[entry])
        if texts and listed == [entry]:
            return _context(texts[-1])
    return 'none'
