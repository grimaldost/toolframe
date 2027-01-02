"""The repository's rules files: which ones a start names in the `instructions` of the rendered `opencode.json`.

`OPENCODE_DISABLE_PROJECT_CONFIG` keeps a repository's `opencode.json` out of a session and also keeps opencode from
finding the repository's `AGENTS.md`, so the launcher finds the files and names them by absolute path. opencode reads
what `instructions` names outside the guard's and its own read rules, so this module decides what goes in:

- `folders`: the session's folder and those above it, up to the first that holds a `.git` entry (with none above, the
  session's folder alone) and never above the policy's root that holds the session;
- `find`: in each of them `AGENTS.md`, or `CLAUDE.md` where there is no `AGENTS.md`; a file left out has no stand-in;
- `located`: where a file really is. It refuses a link, a junction or any other reparse point at the file or at a
  folder between it and the top, and a real path that is not the file's own. The start and every look of the watch
  (`strayed`) ask it, each time about the state at that moment, not about a difference from the start, and ask again
  an answer that a tool saving the file can cause (`_twice`);
- `_path_refusal` and `_text_refusal`: a path the policy closes, one opencode could read as a pattern, a file that is
  not a regular one, is over the ceiling, is a link git wrote as text, or holds a null byte.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from toolframe.launcher import render, tree
from toolframe.launcher.policy import Policy, shown
from toolframe.launcher.watch import READ_AGAIN_S

NAMES = ('AGENTS.md', 'CLAUDE.md')
# The largest rules file that goes in, in bytes, for each file on its own.
CEILING = 64 * 1024
# opencode 2.2.5 looks an absolute entry up by its file name in its folder, but reads the whole entry as a glob when
# that folder is gone (read in its binary, not measured). These are the characters that would then match another name.
PATTERN = re.compile(r'[*?\[\]{}]|[!@+]\(')
# How a line about a file left out starts, and one about a file that went in with something to say.
LEFT_OUT = 'launcher: loss: the rules file '
NOTE = 'launcher: the rules file '


class Strayed(Exception):
    """A rules file that would be read through a link or somewhere else; the message says which path and why."""


class Elsewhere(Strayed):
    """Strayed by the real path alone, no link seen: also what Windows answers while a tool replaces the file."""


@dataclass(frozen=True)
class Rules:
    """What a start decided: the project's top (the last folder looked at), the files that go in, the session's folder
    first, one line for each file left out, and one for each that went in under more than one name."""

    top: Path | None = None
    named: tuple[Path, ...] = ()
    left_out: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def instructions(self) -> list[str]:
        """The files that go in, as the configuration names them."""
        return [render.posix(path) for path in self.named]


def folders(workdir: Path, roots: Iterable[Path]) -> list[Path]:
    """The folders looked at, `workdir` first: up to the first that holds a `.git` entry, whatever that repository's
    configuration says of its work tree, cut at the first that is one of the policy's `roots`. `workdir` alone when no
    folder above it holds one."""
    limits = {tree.norm(root) for root in roots}
    way = [Path(workdir), *Path(workdir).parents]
    top = next((number for number, folder in enumerate(way) if os.path.lexists(folder / '.git')), 0)
    root = next((number for number, folder in enumerate(way) if tree.norm(folder) in limits), top)
    return way[:min(top, root) + 1]


def located(path: Path, top: Path) -> Path | None:
    """The real path of the rules file `path`, its name spelt as the folder holds it, or None when nothing is there.
    Strayed when the file, `top` or a folder between them is a reparse point; Elsewhere when the real path is another
    one (a link above `top`, or a save under way); OSError when that cannot be told."""
    current = Path(top)
    for part in ['', *Path(os.path.relpath(path, top)).parts]:
        current = current / part
        try:
            found = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if tree.stat_is_reparse(found):
            raise Strayed(f'{current} is a link, a junction or another reparse point')
    try:
        real = os.path.realpath(path, strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if os.path.normcase(real) != os.path.normcase(path):
        raise Elsewhere(f'{path} is reached through a link: its real path is {real}')
    return Path(real)


def closed_paths(policy: Policy, home: render.Home, facts: render.Facts) -> list[Path]:
    """The paths under which no file is ever named, each as written and with its links resolved: the forbidden roots,
    the protected paths and the owner's secrets."""
    listed = [*policy.forbidden_roots, *render.model_forbidden(home, facts), *render.protected_paths(policy),
              *render.owner_secrets(policy, facts), *render.claude_homes(facts)]
    return [form for path in listed for form in (path, tree.real(path))]


def _twice(look: Callable[[], object]) -> object:
    """What `look` answers, asked again after `READ_AGAIN_S` when it answers what a tool saving the file can cause."""
    try:
        return look()
    except (Elsewhere, OSError):
        time.sleep(READ_AGAIN_S)
    return look()


def _path_refusal(path: Path, session_folders: list[Path], closed: list[Path], permissions: list[dict]) -> str | None:
    """Why the file at the real path `path` is left out before it is opened, or None."""
    if any(tree.within(path, folder) for folder in closed):
        return 'it lies under a forbidden root, a protected path or an owner secret of the policy'
    # The forms opencode's read tool matches a path by: absolute, and relative to a session folder.
    forms = [render.posix(path), *(render.posix(path)[len(render.posix(folder).rstrip('/')) + 1:]
                                   for folder in session_folders if tree.within(path, folder))]
    if any(render.decide(permissions, 'read', form) == 'deny' for form in forms):
        return "the session's read rules deny it"
    if not tree.ROOTED.match(str(path)):
        return f'its path is not one that {tree.ROOTED_WORDS}'
    if PATTERN.search(str(path)):
        return ('its path holds a character opencode could read as a pattern (* ? [ ] { }, or ! @ + before a '
                'parenthesis)')
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return 'it is not a regular file'
    return None


def _text_target(path: Path, text: bytes, top: Path) -> Path | None:
    """The file of the project a link git wrote as text leads to, or None when `text`, what `path` holds, is no such
    link. Under `core.symlinks=false` git writes a link's target and nothing else, not even a line end."""
    try:
        target = text.decode('utf-8')
    except UnicodeDecodeError:
        return None
    if not target or '\n' in target or '\r' in target or os.path.isabs(target):
        return None
    found = Path(os.path.normpath(path.parent / target))
    if not tree.within(found, top):
        return None
    try:
        # Never asked for through a link inside the project, which could lead anywhere.
        real = located(found, top)
    except (Strayed, OSError, ValueError):
        return None
    return real if real is not None and os.path.isfile(real) else None


def _text_refusal(path: Path, text: bytes, top: Path) -> str | None:
    if len(text) > CEILING:
        return f'it is over {CEILING // 1024} KiB ({CEILING} bytes), the most one rules file may hold'
    if _text_target(path, text, top) is not None:
        return 'it is a link git wrote as text: all it holds is the path of another file of the project'
    if b'\0' in text:
        return 'it is not UTF-8 text'
    return None


def _read(path: Path) -> tuple[bytes, int]:
    """The text of `path`, no further than one byte over the ceiling, and how many names the file has."""
    with open(path, 'rb') as handle:
        return handle.read(CEILING + 1), os.fstat(handle.fileno()).st_nlink


def find(policy: Policy, home: render.Home, facts: render.Facts, session_folders: list[Path],
         permissions: list[dict]) -> Rules:
    """The rules files of a session. `session_folders` are the session's folder and, when git gives another, its work
    tree's top, the folders a relative `read` rule is matched from; `permissions` are the session's rendered ones."""
    searched = folders(session_folders[0], policy.start_roots)
    top = searched[-1]
    closed = closed_paths(policy, home, facts)
    named, left_out, notes = [], [], []

    def judged(path: Path) -> tuple[Path, bytes, int, str | None] | None:
        """(real path, text, names, why it is left out) of the file at `path`, or None when there is none."""
        real = located(path, top)
        if real is None:
            return None
        why = _path_refusal(real, session_folders, closed, permissions)
        if why is not None:
            return real, b'', 1, why
        text, names = _read(real)
        return real, text, names, _text_refusal(real, text, top)

    def unsaid(path: Path, chosen: Path, rules: bytes) -> bool:
        """Whether the `CLAUDE.md` at `path`, beside the file `chosen` that went in with the text `rules`, may hold
        rules of its own: not when it is absent, a link or no file, has the same text, or only names `chosen`."""
        try:
            real = located(path, top)
            if real is None or _path_refusal(real, session_folders, closed, permissions) is not None:
                return False
            text, _ = _read(real)
        except Strayed:
            return False
        target = _text_target(real, text, top)
        return not (text == rules or text.strip() == b'@' + NAMES[0].encode('ascii')
                    or (target is not None and tree.norm(target) == tree.norm(chosen)))

    for folder in searched:
        for name in NAMES:
            path = folder / name
            try:
                found = _twice(lambda path=path: judged(path))
                if found is None:
                    continue
                real, text, names, why = found
            except Strayed as reason:
                why = str(reason)
            except OSError as error:
                why = f'it cannot be read ({type(error).__name__})'
            if why is not None:
                left_out.append(shown(f'{LEFT_OUT}{path} is left out: {why}'))
                break
            named.append(real)
            if names > 1:
                notes.append(shown(f'{NOTE}{real} has more than one name (a hard link); its text goes in, whatever '
                                   'its other names are'))
            beside = folder / NAMES[1]
            if name == NAMES[0]:
                try:
                    say = _twice(lambda beside=beside, real=real, text=text: unsaid(beside, real, text))
                except OSError:
                    say = True
                if say:
                    left_out.append(shown(f'{LEFT_OUT}{beside} is left out: one file of a folder goes in, and the '
                                          f'{NAMES[0]} beside it does'))
            # A file that is there decides for its folder, whether it goes in or not.
            break
    return Rules(top=top, named=tuple(named), left_out=tuple(left_out), notes=tuple(notes))


def strayed(rules: Rules) -> str | None:
    """Why the session may no longer read a file the start named, or None: the file or a folder on the way to it is a
    link now, its real path has left the project, or neither can be told. A file that is gone, edited or written again
    is no reason, and neither is one answer a save under way can cause."""
    for path in rules.named:
        try:
            _twice(lambda path=path: located(path, rules.top))
        except Strayed as why:
            return f'{why} (opencode reads the rules file {path} there)'
        except OSError as error:
            return f'the rules file {path} cannot be looked at: {type(error).__name__}'
    return None


def lines(instructions: Iterable[str], notes: Iterable[str], left_out: Iterable[str]) -> list[str]:
    """What the start and `status` print: a line for each file that went in, or that none did, the notes on them, and
    the lines of those left out."""
    named = [shown(f'launcher: repository rules: {path}') for path in instructions]
    return [*(named or ['launcher: repository rules: none']), *notes, *left_out]


def _texts(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError('not a list of texts')
    return value


def rendered_lines(home: render.Home) -> list[str]:
    """The lines of the last start in `home`, read from the configuration it rendered (the files that went in) and
    from its evidence (the rest); none when no start rendered a configuration there. A session can have written either
    file, so any content is answered with lines, and the evidence gives only lines about rules files."""
    malformed = (OSError, ValueError, TypeError, AttributeError, RecursionError)
    try:
        instructions = _texts(json.loads(home.config.read_text(encoding='utf-8')).get('instructions', []))
    except FileNotFoundError:
        return []
    except malformed as error:
        return [shown(f'launcher: repository rules: {home.config} cannot be read: {type(error).__name__}')]
    try:
        last = max((home.dir / 'runs').glob('*/launch.json'), key=lambda path: path.stat().st_mtime_ns, default=None)
        kept = json.loads(last.read_text(encoding='utf-8')) if last is not None else {}
        notes, left_out = ([shown(line) for line in _texts(kept.get(key, [])) if line.startswith(start)]
                           for key, start in (('rules_notes', NOTE), ('rules_left_out', LEFT_OUT)))
    except malformed:
        notes, left_out = [], ['launcher: loss: the evidence of the last start cannot be read, so the rules files it '
                               'left out are not known']
    return lines(instructions, notes, left_out)
