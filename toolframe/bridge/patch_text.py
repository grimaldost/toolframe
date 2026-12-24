"""The patch-text reader: the file operations a `patch` call's `patchText` asks for, read by the markers opencode
2.2.5 holds.

The text is read as opencode reads it before it applies a patch: trimmed (ECMAScript's whitespace, which is not
Python's), opencode's heredoc wrapper stripped (an optional `cat`, `<<`, an optionally quoted word, the body, the same
word), and each line read with one trailing carriage return dropped and trimmed. Then:

- the first line must be `*** Begin Patch`;
- a line starting `*** Add File: X` names X as a `write`; `*** Update File: X` names X as an `edit`;
  `*** Delete File: X` names X as a `delete`; `*** Move to: Y` right after an `*** Update File: X` header names a
  `move` from X to Y (beside X's `edit`), and anywhere else a `write` of Y, so no file the text names is left out.
  A header names its file wherever it stands, indented or not;
- `*** Begin Patch`, `*** End Patch`, `*** End of File` and a line starting `*** Environment ID:` name no file, and
  every line that does not start with `*** ` (a hunk header `@@`, a context line, a `+` or `-` line) passes;
- any other line starting with `*** ` makes the text unreadable, since it could name a file the reader would not
  judge, and so does a text that names no file.

`operations` answers the operations in the order the text names them, with the paths as the text writes them
(trimmed, not resolved), or None for an unreadable text.

Standard library only; imported by the runner's modules as a sibling module.
"""

from __future__ import annotations

import re

UNREADABLE = '[toolframe bridge] the patch text cannot be read, so the files it changes cannot be judged'
# The whitespace ECMAScript's `String.prototype.trim` removes: its WhiteSpace and LineTerminator code points.
ECMA_WHITESPACE = ''.join(chr(c) for c in (*range(0x09, 0x0E), 0x20, 0xA0, 0x1680, *range(0x2000, 0x200B),
                                           0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF))
_SPACE = '[' + re.escape(ECMA_WHITESPACE) + ']'
_HEREDOC = re.compile(rf'(?:cat{_SPACE}+)?<<([\'"]?)([A-Za-z0-9_]+)\1{_SPACE}*\n(.*?)\n\2{_SPACE}*', re.DOTALL)
BEGIN = '*** Begin Patch'
QUIET = ('*** Begin Patch', '*** End Patch', '*** End of File')
QUIET_PREFIX = '*** Environment ID:'
HEADER = '*** '
ADD, UPDATE, DELETE, MOVE = '*** Add File: ', '*** Update File: ', '*** Delete File: ', '*** Move to: '


def trim(text: str) -> str:
    return text.strip(ECMA_WHITESPACE)


def lines(text: str) -> list[str]:
    """The text's lines as opencode reads them: trimmed whole, unwrapped, then each line without one trailing
    carriage return and trimmed."""
    text = trim(text)
    wrapped = _HEREDOC.fullmatch(text)
    if wrapped is not None:
        text = wrapped.group(3)
    return [trim(raw.removesuffix('\r')) for raw in text.split('\n')]


def operations(text: object) -> list[dict] | None:
    """The file operations the patch text asks for, in its order; None when the text cannot be read."""
    if not isinstance(text, str):
        return None
    read = lines(text)
    if not read or read[0] != BEGIN:
        return None
    found: list[dict] = []
    updated: str | None = None  # the file of the last header, when that header was an Update File
    for line in read:
        if line.startswith(ADD):
            found.append({'kind': 'write', 'path': trim(line[len(ADD):])})
            updated = None
        elif line.startswith(UPDATE):
            updated = trim(line[len(UPDATE):])
            found.append({'kind': 'edit', 'path': updated})
        elif line.startswith(DELETE):
            found.append({'kind': 'delete', 'path': trim(line[len(DELETE):])})
            updated = None
        elif line.startswith(MOVE):
            target = trim(line[len(MOVE):])
            found.append({'kind': 'move', 'from': updated, 'to': target} if updated is not None
                         else {'kind': 'write', 'path': target})
        elif line.startswith(HEADER) and line not in QUIET and not line.startswith(QUIET_PREFIX):
            return None
    return found or None
