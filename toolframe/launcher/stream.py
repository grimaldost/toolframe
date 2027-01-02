"""What the relay passes a streamed answer on with: the events as they arrive, what they have said so far, the event
that stands for an answer that ended badly, and the watch on a client that leaves.

opencode 2.2.5 sends a request again when its stream ends without a `finish_reason` it knows (`FINISHES`), and when an
error inside it has no status or one it repeats (408, 409, 429, 500 and over); the header that stops it is not read on a
200 (read in its binary). An error event of status 400 and type `invalid_request_error` is shown and not repeated, so
`failure` is one.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import select
import socket
import ssl
import threading
from collections.abc import Callable, Iterator

LINE_END = re.compile(r'\r\n|\n|\r')
# An event ends at a blank line. A last `\r` may be half of a `\r\n` still to come, unless another precedes it.
EVENT_END = re.compile(rb'(?:\r\n|\n|\r(?!\n|\Z)){2}|\r\r\Z')
DONE = b'data: [DONE]\n\n'
FINISHES = frozenset({'stop', 'end', 'length', 'content_filter', 'function_call', 'tool_calls'})
COUNTS = ('cost', 'prompt_tokens', 'completion_tokens')
WATCH_S = 0.25
PEEK = socket.MSG_PEEK | getattr(socket, 'MSG_DONTWAIT', 0)


def _data(event: bytes) -> object:
    """What an event's data holds: '[DONE]', its JSON, or None when it has none that can be read."""
    lines = LINE_END.split(event.decode('utf-8', errors='replace'))
    data = '\n'.join(line[5:].strip() for line in lines if line.startswith('data:'))
    if data == '[DONE]':
        return data
    try:
        return json.loads(data, strict=False)
    except (ValueError, RecursionError):
        return None


def events(answer: http.client.HTTPResponse, over: Callable[[], bool] = lambda: False) -> Iterator[bytes]:
    """The events of a streamed answer, each as soon as its blank line arrives, byte for byte. A last event without its
    blank line is given when it can be read. They stop when `over`, asked at each read, says so. Raises `OSError` or
    `HTTPException` when the answer is cut."""
    held, seen = b'', 0
    while piece := answer.read1(65536):
        if over():
            return
        held += piece
        while end := EVENT_END.search(held, seen):
            yield held[:end.end()]
            held, seen = held[end.end():], 0
        seen = max(0, len(held) - 4)  # a blank line may be half here, and what stands before it holds none
    if answer.length:  # `read1` says nothing of an answer shorter than its Content-Length
        raise http.client.IncompleteRead(b'', answer.length)
    if _data(held) is not None:
        yield held + b'\n\n'


class Said:
    """What an answer has said so far: the events of a stream, one by one, or a whole JSON body."""

    def __init__(self) -> None:
        self.usage: dict | None = None
        self.settled = False  # `usage` came with the end of the answer or after it, so it counts the whole of it
        self.id: object = None  # the provider's id of the answer: its header's, else its first event's
        self.spoke = False  # an event with data came before any error: with a model that reasons unseen, it may cost
        self.generated = False  # some text, reasoning or tool call came
        self.finished = False  # the answer gave a `finish_reason` opencode takes for an end
        self.done = False  # `data: [DONE]`
        self.error: dict | None = None
        self.model = self.provider = None  # who answered, in the answer's words

    def hear(self, event: bytes) -> None:
        """Take in one whole event."""
        value = _data(event)
        if value == '[DONE]':
            self.done = True
        elif isinstance(value, dict):
            reason = self.take(value)
            unknown = isinstance(reason, str) and reason and reason not in FINISHES
            if unknown and not self.finished and self.error is None:  # opencode keeps the first finish it knows
                self.error = {}
        self.spoke |= self.error is None and not self.done and b'data:' in event

    def take(self, value: dict) -> object:
        """Take in a JSON object of the answer; the `finish_reason` of its first choice, the only one opencode reads."""
        self.id = self.id or value.get('id')
        self.model, self.provider = value.get('model') or self.model, value.get('provider') or self.provider
        choices = value.get('choices')
        choices = [c for c in choices if isinstance(c, dict)] if isinstance(choices, list) else []
        for part in (c.get(name) for c in choices for name in ('delta', 'message')):
            self.generated |= isinstance(part, dict) and any(v for k, v in part.items() if k != 'role')
        self.generated |= any(c.get('text') for c in choices)
        reason = choices[0].get('finish_reason') if choices else None
        if self.error is None and (value.get('error') or reason in ('error', 'network_error')):
            self.error = value['error'] if isinstance(value.get('error'), dict) else {}
        self.finished |= isinstance(reason, str) and reason in FINISHES
        usage = value.get('usage')
        if isinstance(usage, dict) and (self.usage is None or any(usage.get(name) for name in COUNTS)):
            self.usage, self.settled = usage, self.finished or self.error is not None
        return reason

    @property
    def answered(self) -> bool:
        """Whether a model said something, or that it had nothing more to say."""
        return self.generated or self.finished

    def counted(self) -> dict | None:
        """The `usage`, unless it counts nothing of an answer that did bring something: its cost is then not said."""
        nothing = self.generated and self.usage is not None and not any(self.usage.get(name) for name in COUNTS)
        return None if nothing else self.usage


def heard(raw: bytes) -> Said:
    """What a whole JSON body says; nothing, when it is not a JSON object."""
    said = Said()
    value = _data(b'data: ' + b' '.join(raw.splitlines()))
    if isinstance(value, dict):
        said.take(value)
    return said


def heard_events(raw: bytes) -> Said:
    """What a streamed answer says, read to its end: an older client gets it whole."""
    said, seen = Said(), 0
    for end in EVENT_END.finditer(raw):
        said.hear(raw[seen:end.end()])
        seen = end.end()
    return said


def without(event: bytes, clean: Callable[[object], object]) -> bytes:
    """`event`, unchanged unless `clean` changes what its data holds."""
    said = _data(event)
    if said is None:
        text = event.decode('utf-8', 'replace')
        return event if clean(text) == text else clean(text).encode()
    return event if clean(said) == said else b'data: ' + json.dumps(clean(said)).encode() + b'\n\n'


def error_code(error: object) -> int | None:
    """The HTTP status an error object carries as its `code`, or None."""
    code = error.get('code') if isinstance(error, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599 else None


def failure(code: int | None) -> bytes:
    """The event that ends, for the client, an answer the provider did not finish."""
    said = f' (it said {code})' if code else ''
    message = (f'toolframe relay: the provider stopped this answer before its end{said}. It may have been billed, so '
               'it was not sent again: ask the session to go on.')
    error = {'code': 400, 'type': 'invalid_request_error', 'message': message}
    return b'data: ' + json.dumps({'error': error}).encode() + b'\n\n'


def end(sock: socket.socket) -> None:
    """End a connection from another thread than the one that may be reading it, which then stops waiting."""
    try:
        # The plain socket's shutdown also under TLS, where the wrapper's own would race the reading thread.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
        if os.name == 'nt' and not isinstance(sock, ssl.SSLSocket):
            socket.close(sock.detach())  # there, what wakes a read of a plain socket
    except OSError:
        pass


class Watch:
    """Ends the provider's connection as soon as the client closes its own, even while neither says anything, and calls
    `gone`, once, without waiting for the thread that reads the provider."""

    def __init__(self, client: socket.socket, provider: socket.socket, gone: Callable[[], None]) -> None:
        self.client, self.provider, self.gone = client, provider, gone
        self.left = False
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _closed(self) -> bool:
        """Whether the client closed its connection, after waiting `WATCH_S` at most."""
        try:
            if not select.select([self.client], [], [], WATCH_S)[0]:
                return False
            if self.client.recv(1, PEEK):
                self.stopped.wait(WATCH_S)  # it sent something more, which is not for this thread
                return False
        except BlockingIOError:  # the thread that serves the client read it first
            return False
        except (OSError, ValueError):
            pass
        return True

    def _run(self) -> None:
        while not self.stopped.is_set():
            if self._closed():
                return self.leave()

    def leave(self) -> None:
        """The client left: end the provider's connection and say so, unless the answer is already over."""
        with self.lock:
            if self.stopped.is_set():
                return
            self.left = True
            self.stopped.set()
            end(self.provider)
            self.gone()

    def stop(self) -> bool:
        """The answer is over: nothing is watched any more. True when the client had left before."""
        with self.lock:
            self.stopped.set()
            return self.left
