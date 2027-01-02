"""The result file of a session another program started: one JSON object, replaced whole at every change, so a session
that is killed still says what it spent.

A field that is not known is absent, never null or 0 in its place, but for `exit_code` (null while opencode runs, or
when it never opened) and `usage_limit.reset_at`. A result that cannot be written ends no session.

- `started`: a model answered at least once. It may be false with something spent.
- `stopped_by`: absent when opencode never opened, and when it ended with an error of its own. `guard`: the watch ended
  the session; `finished`: opencode exited with 0; else what left the last request unserved, when no later one was
  served: `spend_limit`, `usage_limit` or `provider_error`.
- `confined`: `tools`: the folder protections held from the start to the end, so the file tools and the commands the
  guard reads were kept to the working folder. Not a sandbox: a program the session ran had the account's own reach.
  `none`: they did not, or it is not known: until the session ends, and in the `test` profile. No other value is
  written yet.
- `cost.complete`: what was really spent is no more than `amount`, `estimated` of which is counted at the worst case.
  It is false once a stopped answer was corrected from the provider's own record, which is an estimate.
- `refused`: what the bridge's log says it denied in this session. The session can write to that log: it only informs.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from toolframe.launcher.relay import Notes

VERSION = 1
REPLACE_S = 2.0  # how long a replace is tried while another program has the file open
LAST_S = 30.0  # the same, for the one at the end, which nothing waits for and no later one mends
# What may follow a model's id in the name an answer gives it: a date or a version.
DATED = re.compile(r'[-:@][0-9][0-9.\-]*')


def plain_name(provider: str) -> str:
    """A provider's name as its letters and digits: a policy writes `some-host/fp8`, and an answer `Some Host`."""
    return ''.join(c for c in provider.split('/')[0].casefold() if c.isalnum())


class Result(Notes):
    def __init__(self, path: Path) -> None:
        """Make the file, which must not exist, as of a call that opened nothing."""
        self.path, self.lock = Path(path), threading.RLock()
        self.data: dict = {'version': VERSION, 'started': False, 'exit_code': None, 'confined': 'none'}
        self.relay = None
        self.wanted, self.providers = None, ()
        self.opened = False  # opencode was started
        self.last: tuple[str, str] | None = None  # what left the last request unserved, and the words for it
        self.main: str | None = None  # the session of the first event, the main agent's
        first = self.path.with_name(f'{self.path.name}.{os.getpid()}.new')
        first.write_text(self._text(), encoding='utf-8', newline='\n')
        try:
            os.link(first, self.path)  # whole from the first moment, and never over a file that is there
        finally:
            first.unlink(missing_ok=True)

    # ---- writing

    def _text(self) -> str:
        amount, estimated, complete = self.relay.spent() if self.relay is not None else (0, 0, True)
        cost = {'amount': round(amount, 6), 'currency': 'USD', 'estimated': round(estimated, 6),
                'complete': complete}
        return json.dumps({**self.data, 'cost': cost}, ensure_ascii=False, indent=1) + '\n'

    def write(self, for_s: float = REPLACE_S) -> bool:
        """Replace the file with what is known now; whether it was. It raises nothing: the session goes on."""
        with self.lock:
            beside = self.path.with_name(f'{self.path.name}.{os.getpid()}.tmp')
            until = time.monotonic() + for_s
            while True:
                try:
                    beside.write_text(self._text(), encoding='utf-8', errors='backslashreplace', newline='\n')
                    os.replace(beside, self.path)
                    return True
                except OSError as error:
                    if not isinstance(error, PermissionError) or time.monotonic() > until:
                        with contextlib.suppress(OSError):
                            beside.unlink(missing_ok=True)
                        return False
                    time.sleep(0.02)

    def refuse(self, reason: str) -> None:
        """The call was refused, or the launcher failed, before opencode opened; later, `end` says how it went."""
        with self.lock:
            if not self.opened:
                self.data['reason'] = reason
                self.write(LAST_S)

    def loss(self, line: str) -> None:
        """A line the launcher printed, kept when it says what the session goes without."""
        text = line.removeprefix('launcher: ')
        if text.startswith('loss:'):
            self._add('losses', text)

    def _add(self, field: str, text: str) -> None:
        with self.lock:
            found = self.data.setdefault(field, [])
            if text not in found:
                found.append(text)

    # ---- what the relay tells

    def changed(self) -> None:
        self.write()

    def answered(self, said) -> None:
        with self.lock:
            self.data['started'] = True
            self._who(said)
            self.write()

    def served(self, said) -> None:
        with self.lock:
            self._who(said)
            self.last = None
            self.data.pop('usage_limit', None)
            usage = said.usage if isinstance(said.usage, dict) else {}
            cached = usage.get('prompt_tokens_details')
            for name, value in (('input', usage.get('prompt_tokens')), ('output', usage.get('completion_tokens')),
                                ('cached', cached.get('cached_tokens') if isinstance(cached, dict) else None)):
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    tokens = self.data.setdefault('tokens', {})
                    tokens[name] = tokens.get(name, 0) + value
            self.write()

    def unserved(self, kind: str, reason: str, reset_at: datetime | None = None) -> None:
        with self.lock:
            self.last = (kind, reason)
            if kind == 'usage_limit':
                self.data['usage_limit'] = {'reset_at': reset_at.isoformat(timespec='seconds') if reset_at else None}
            if kind == 'spend_limit':
                self._ceiling = reason
            self.write()

    _ceiling: str | None = None
    _other: str | None = None

    def _who(self, said) -> None:
        if isinstance(said.model, str) and said.model:
            self.data['model_reported'] = said.model
            tail = said.model.removeprefix(self.wanted or '')
            if said.model != self.wanted and not (said.model.startswith(self.wanted or '\0') and DATED.fullmatch(tail)):
                self._other = self._other or said.model
            self.data['model'] = self._other or self.wanted
        if isinstance(said.provider, str) and said.provider:
            same = [name for name in self.providers if plain_name(name) == plain_name(said.provider)]
            self.data['provider'] = same[0] if same else said.provider

    # ---- what opencode prints

    def event(self, line: bytes) -> None:
        """One line of opencode's `--format json` output."""
        try:
            found = json.loads(line)
        except (ValueError, RecursionError):
            return
        part = found.get('part') if isinstance(found, dict) else None
        if not isinstance(part, dict):
            return
        kind, session = found.get('type'), found.get('sessionID')
        with self.lock:
            self.main = self.main or session
            if kind == 'text' and session == self.main and isinstance(part.get('text'), str):
                self.data['last_message'] = part['text']
            state = part.get('state')
            said = state.get('error') if kind == 'tool_use' and isinstance(state, dict) else None
            if isinstance(said, str) and said.startswith(DENIED):
                self._add('refused', f'{part.get("tool")}: {said}')

    # ---- the end

    def end(self, exit_code: int | None, *, guard: str | None = None, refused: list[str] = (),
            confined: bool = False) -> bool:
        """opencode ended, or the watch ended it for what `guard` says; whether the file says so. With no exit code the
        launcher itself was stopped, and nobody looked to the end."""
        with self.lock:
            held = confined and guard is None and exit_code is not None
            self.data['exit_code'], self.data['confined'] = exit_code, 'tools' if held else 'none'
            for text in refused:
                self._add('refused', text)
            if guard is not None:
                self.data.update(stopped_by='guard', reason=guard)
            elif exit_code == 0:
                self.data['stopped_by'] = 'finished'
                if self._ceiling:
                    self._add('losses', f'loss: a request went unserved: {self._ceiling}')
                if 'last_message' not in self.data:
                    self._add('losses', 'loss: opencode gave no text this launcher could read')
            elif self.last is not None:
                self.data['stopped_by'], self.data['reason'] = self.last
            return self.write(LAST_S)


# What opencode writes of a call its own permissions denied.
DENIED = 'Permission denied'


def denied_since(log: Path, since: int) -> list[str]:
    """What the bridge's log, past its first `since` bytes, says the bridge denied: the tool and the reasons."""
    found = []
    try:
        with open(log, 'rb') as handle:
            handle.seek(since if handle.seek(0, os.SEEK_END) >= since else 0)
            lines = handle.read().splitlines()
    except OSError:
        return []
    for raw in lines:
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(line, dict) and line.get('command') == 'pre' and line.get('decision') == 'deny':
            entries, names = (held if isinstance(held, list) else []
                              for held in (line.get('entries'), line.get('refusals')))
            entries = [e for e in entries if isinstance(e, dict) and e.get('ending') == 'deny']
            why = [str(e.get('reason') or e.get('entry')) for e in entries]
            why = why or [str(name) for name in names]
            found.append(f'{line.get("tool")}: {"; ".join(why)}')
    return found
