"""The relay: a local HTTP server on 127.0.0.1, run inside the launcher's process, the only holder of the provider
key, and the session's proxy.

- `POST /v1/chat/completions` with this run's capability as its bearer is forwarded to the upstream
  (`<upstream>/v1/chat/completions`) with `http.client`, which reads no proxy variable, carrying
  `Authorization: Bearer <key>` and none of the incoming headers but the body's type. A request without the
  capability, or carrying the key itself, is refused, and so is one that carries anything but text, images held in
  it, functions and the settings of an answer (`fields`): a router would open an address or search the web for whoever
  wrote it.
- Prices: a request whose `model` has no price is refused (400). The relay writes the output cap into the body
  (`max_tokens`, and `max_completion_tokens` when present, at most `max_output_tokens`) and reserves the worst cost: the
  forwarded body's bytes as input tokens (a token is at least one byte), `fields.IMAGE_TOKENS` for an image, plus the
  capped output, at the model's prices. When the run's total, the day's or the month's (UTC) would pass its ceiling with
  that reservation, the request is refused with 402 and the ceiling's name, and nothing is forwarded. The answer settles
  the request (`settled_cost`). On the owner's own provider key (`usage.is_byok` true) it is what the answer says was
  charged: the router's fee, `usage.cost`, plus what the provider bills, `usage.cost_details.upstream_inference_cost`.
  Otherwise it is the larger of `usage.cost` and the `usage` tokens at the model's prices, which counts tokens read from
  the provider's cache at the full input price, and with neither the reservation.
- The key is in no answer to the session and in no word kept of one: an error of the provider's that shows it, or a
  piece of it, goes on without (`without_key`).
- A failed request that may have been billed is not sent again. opencode repeats 408, 409, 429 and every status of 500
  and over by itself, and the owner would pay for both, so such an answer carries `x-should-retry: false`, which
  opencode obeys (read in its 2.2.5 binary), and settles at the reservation: an upstream that failed once the request
  went out, and an error status without `usage`. What was refused before any generation (`REFUSALS`) and an upstream
  that could not be reached settle at 0, and the client may try again. The one wait for an answer is this relay's,
  `UPSTREAM_TIMEOUT_S` of silence; the rendered configuration turns opencode's own off (`render.provider`).
- A streamed answer goes on event by event, and is settled before the client can know that it ended. One that ends
  badly (cut, without a `finish_reason` opencode knows, or with an error inside) ends for the client with an error event
  opencode shows and does not repeat (`stream.failure`), since no header on a 200 stops it from repeating.
- A client that closes its connection, as opencode does when the owner stops an answer, closes the provider's too, at
  any moment of the answer: with the providers whose cancellation OpenRouter supports, Anthropic and OpenAI among them,
  that ends the generation and its billing. Unless the answer had already said what the whole of it cost, it settles at
  the reservation, and the relay then asks the provider for the record of that generation (`GET /v1/generation`,
  documented by OpenRouter), a few times over a minute and once at each later start of the same month. A record that
  says the provider did stop (`record_cost`) corrects the settlement; nothing else does.
- The ledger: reservations and settlements are appended to `<state>/ledger.ndjson`, which the next start replays,
  so the day and month ceilings hold across runs. A ledger that exists and cannot be read, or holds a line that is
  not a ledger entry, refuses the start; the relay holds an exclusive lock on `<state>/relay.lock` for its life.
- A proxied request (an absolute URL, or `CONNECT`) is refused with 403 and logged with its host, so a client that
  honours the proxy variables reaches only the provider and the hosts the policy puts in `NO_PROXY`.

Every request gets one line in `<run>/relay-log.ndjson`: never a body, a header value, the key or the capability;
a field that is not sent on is named.
Under `same-user` a program the session runs can still read the key from this process or rewrite the ledger; the
key's own credit limit at the provider is the hard cap.
"""

from __future__ import annotations

import contextlib
import hmac
import http.client
import http.server
import json
import math
import os
import re
import secrets
import socketserver
import threading
import time
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from toolframe.launcher import fields, stream

ROUTE = '/v1/chat/completions'
MAX_BODY = 32 * 1024 * 1024
LEDGER = 'ledger.ndjson'
LOG = 'relay-log.ndjson'
LOCK = 'relay.lock'
UPSTREAM_TIMEOUT_S = 600
# What of the provider's key a word of its error may not show: a run of it this long, or, around what stands for the
# rest (`sk-...wxyz`), this much of its start or of its end.
KEY_PIECE, KEY_END = 8, 3
KEY_WORD, KEY_CUT = re.compile(r'[^\s"\'`,;:()<>{}\[\]\\=]+'), re.compile(r'[*.…•]{2,}|…|•')
TAIL_S = 2  # how long an answer that ended in an error may still say what it cost
RECORD_TIMEOUT_S = 30
MAX_RECORD = 1024 * 1024
RECORD_WAITS_S = (1, 4, 15, 40)  # before each question for a stopped answer's record, which may not exist at first
LEAVING_S = 1  # how long a stop waits for the answers the session left open to be settled
# An assumption, above what the model of `pins.toml` is known to write; a policy that names a faster one needs more.
# What replaces it: the tokens a second of a whole answer of that model, and, in the record of a second one stopped
# while it reasoned, whether the reasoning by then is counted.
UNSEEN_TOKENS_PER_S = 300
GENERATION_ID = re.compile(r'[A-Za-z0-9_-]{1,200}')
# The provider's statuses that refuse a request before any generation. 502 is not one: OpenRouter also answers it when
# the provider's answer was invalid or empty, and what it does not charge for then, the owner's own provider key may
# be.
REFUSALS = frozenset({400, 401, 402, 403, 404, 413, 422, 429, 503, 529})
RETRY_AFTER = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ,:.+-]{0,63}')


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(reason: str) -> Exception:
    from toolframe.launcher.policy import Refused

    return Refused(reason)


def read_ledger(ledger: Path) -> list[dict]:
    """The ledger's entries; [] when it does not exist. Refused when it cannot be read or holds a bad line."""
    if not ledger.exists():
        return []
    try:
        lines = ledger.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise _refused(f'the relay ledger {ledger} cannot be read: {type(error).__name__}') from None
    items = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            ok = (isinstance(item, dict) and item.get('kind') in ('reserve', 'settle')
                  and isinstance(item.get('request'), str) and isinstance(item.get('time'), str)
                  and _number(item.get('usd')) is not None)
        except (ValueError, RecursionError):
            ok = False
        if not ok:
            raise _refused(f'the relay ledger {ledger} holds a line that is not a ledger entry (line {number})')
        items.append(item)
    return items


def _requests(ledger: Path) -> dict[str, tuple[str, float, bool]]:
    """Each request of the ledger once, its settlement when it has one, else its reservation: the time, the USD and
    whether that is its real cost (a settlement marked `estimate` repeats the reservation)."""
    requests: dict[str, tuple[str, float, bool]] = {}
    for item in read_ledger(ledger):
        settled = item['kind'] == 'settle'
        if settled or item['request'] not in requests:
            known = settled and not item.get('estimate')
            requests[item['request']] = (item['time'], float(item['usd']), known)
    return requests


def unknown_costs(ledger: Path) -> list[dict]:
    """The settlements still at a reservation whose real cost the provider can be asked for."""
    last = {item['request']: item for item in read_ledger(ledger) if item['kind'] == 'settle'}
    return [item for item in last.values() if item.get('estimate') and isinstance(item.get('model'), str)
            and isinstance(item.get('generation'), str) and GENERATION_ID.fullmatch(item['generation'])]


def spend_by_day(ledger: Path) -> dict[str, tuple[float, int]]:
    """For each UTC day of the ledger, oldest first: the USD spent and how many of its requests have no known cost and
    count at their reservation. {} when the ledger does not exist."""
    days: dict[str, tuple[float, int]] = {}
    for stamp, usd, settled in _requests(ledger).values():
        spent, unsettled = days.get(stamp[:10], (0.0, 0))
        days[stamp[:10]] = (spent + usd, unsettled + (not settled))
    return dict(sorted(days.items()))


def totals(ledger: Path, now: datetime) -> tuple[float, float]:
    """The day's and the month's spend (UTC) in the ledger: each request at its settlement, else its reservation."""
    day = month = 0.0
    for stamp, usd, _ in _requests(ledger).values():
        if stamp[:7] == now.strftime('%Y-%m'):
            month += usd
            if stamp[:10] == now.strftime('%Y-%m-%d'):
                day += usd
    return day, month


def usage_of(raw: bytes) -> dict | None:
    """`usage` of a JSON answer or of the last SSE chunk that carries one."""
    text = raw.decode('utf-8', errors='replace')
    lines = stream.LINE_END.split(text)
    candidates = [text] + [line[5:].strip() for line in lines if line.startswith('data:')]
    found = None
    for item in candidates:
        try:
            value = json.loads(item, strict=False)  # a control character raw in the text hides no cost
        except (ValueError, RecursionError):
            continue
        usage = value.get('usage') if isinstance(value, dict) else None
        if isinstance(usage, dict):
            found = usage
    return found


def _number(value: object) -> float | None:
    """`value` as an amount: a finite number of at least 0, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def cost_of(raw: bytes) -> float | None:
    """`usage.cost` of a JSON answer or of the last SSE chunk that carries one."""
    usage = usage_of(raw)
    return _number(usage.get('cost')) if usage else None


def settled_cost(raw: bytes, price: tuple[float, float]) -> float | None:
    """What the answer `raw` cost, in USD (`usage_cost`); None when it does not say."""
    return usage_cost(usage_of(raw), price)


def usage_cost(usage: dict | None, price: tuple[float, float]) -> float | None:
    """What an answer with this `usage` cost, in USD; None when it does not say.

    On the owner's own provider key (`is_byok` true) `usage.cost` is the router's fee alone and the provider bills
    `cost_details.upstream_inference_cost`: the two are added, cache prices included. A provider's bill of 0 for an
    answer that counted tokens is not believed. Every other answer costs the larger of the reported `usage.cost` and
    the `usage` tokens at `price`; without that key `cost` holds the whole price and the upstream cost may repeat it,
    so the two are not added."""
    if not usage:
        return None
    reported = _number(usage.get('cost'))
    prompt, completion = _number(usage.get('prompt_tokens')), _number(usage.get('completion_tokens'))
    details = usage.get('cost_details')
    billed = _number(details.get('upstream_inference_cost')) if isinstance(details, dict) else None
    if usage.get('is_byok') is True and reported is not None and billed is not None:
        if billed > 0 or not (prompt or completion):
            return _number(reported + billed)
    priced = None
    if prompt is not None or completion is not None:
        priced = _number((prompt or 0.0) * price[0] / 1e6 + (completion or 0.0) * price[1] / 1e6)
    found = [v for v in (reported, priced) if v is not None]
    return max(found) if found else None


def _record(raw: bytes, generation: str) -> dict:
    """The record of `generation` in `raw`; {} when it holds none."""
    try:
        found = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    found = found.get('data') if isinstance(found, dict) else None
    return found if isinstance(found, dict) and found.get('id') == generation else {}


def record_cost(found: dict, price: tuple[float, float], seconds: object) -> float | None:
    """What the record `found` says a stopped answer cost, in USD; None when it does not settle the question.

    Only `cancelled` true says that the provider stopped: otherwise it may have gone on, and bill more than the record
    holds. It never counts less than its tokens at `price`. On the owner's own provider key the provider bills by
    itself, beside the router's fee, and the record holds an estimate of that bill, which may miss reasoning that was
    never shown: the output is then at least what a fast model writes in the `seconds` the answer lasted. The input
    price of a policy is a cache write's, so the prompt counts as one."""
    byok = found.get('is_byok')
    fee, bill = _number(found.get('total_cost')), _number(found.get('upstream_inference_cost')) if byok else 0.0
    prompt, completion = _number(found.get('native_tokens_prompt')), _number(found.get('native_tokens_completion'))
    if found.get('cancelled') is not True or not isinstance(byok, bool) or None in (fee, bill) or not prompt:
        return None
    unseen = _number(seconds) if byok else 0.0
    if completion is None or unseen is None:
        return None
    completion = max(completion, unseen * UNSEEN_TOKENS_PER_S)
    least = (prompt * price[0] + completion * price[1]) / 1e6
    return _number(fee + max(bill, least) if byok else max(fee, least))


def without_key(value: object, key: str) -> object:
    """A text, or what a JSON value holds, with no word that shows the key or a piece of it: a provider may answer a
    wrong key with the whole of it, or with its first and last letters."""
    if isinstance(value, dict):
        return {without_key(name, key): without_key(held, key) for name, held in value.items()}
    if isinstance(value, list):
        return [without_key(held, key) for held in value]
    if not isinstance(value, str):
        return value
    size = min(KEY_PIECE, len(key))
    pieces = {key[i:i + size] for i in range(len(key) - size + 1)}

    def shown(found: re.Match) -> str:
        first, *others = KEY_CUT.split(re.sub(r'(?<![*.…•])\.$', '', found[0]))  # a full stop is no cut
        cut = others and (len(first) >= KEY_END and key.startswith(first)
                          or len(others[-1]) >= KEY_END and key.endswith(others[-1]))
        return '[the key]' if cut or any(piece in found[0] for piece in pieces) else found[0]

    return KEY_WORD.sub(shown, value)


def error_without_key(raw: bytes, key: str) -> bytes:
    """The body of an error, unchanged unless it shows the key."""
    try:
        said = json.loads(raw)
        clean = without_key(said, key)
    except (ValueError, RecursionError):
        said = raw.decode('utf-8', 'replace')
        clean = without_key(said, key)
    if clean == said:
        return raw
    return clean.encode() if isinstance(clean, str) else json.dumps(clean).encode()


def encoded(body: dict) -> bytes:
    """`body` as JSON with its letters as they are: written as `\\uXXXX`, one of two bytes would count as six tokens."""
    try:
        return json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except UnicodeEncodeError:  # half of a surrogate pair, which only an escape can hold
        return json.dumps(body, allow_nan=False).encode('utf-8')


def retry_time(value: str | None) -> datetime | None:
    """The moment a `Retry-After` names, in seconds from now or as a date; None when it names none."""
    value = (value or '').strip()
    try:
        seconds = re.fullmatch(r'[0-9.]+', value)
        found = _now() + timedelta(seconds=float(value)) if seconds else parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def capped(body: dict, cap: int) -> tuple[dict, int]:
    """`body` with its output limit at most `cap`, and that limit."""
    out = dict(body)
    limit = cap
    for key in ('max_tokens', 'max_completion_tokens'):
        value = out.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            limit = min(limit, value)
    out['max_tokens'] = limit
    if 'max_completion_tokens' in out:
        out['max_completion_tokens'] = limit
    return out, limit


def _lock(path: Path):
    """An open handle holding an exclusive lock on `path`; Refused when another process holds it."""
    handle = open(path, 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise _refused(f'another relay holds the lock {path} on this state folder') from None
    return handle


def _unlock(handle) -> None:
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    handle.close()


class Notes:
    """What a relay tells whoever started it, as it happens, from the threads that serve; this one keeps nothing."""

    def changed(self) -> None:
        """A request is about to be sent, its worst cost reserved, or what was spent is known better."""

    def answered(self, said: stream.Said) -> None:
        """A model began to answer."""

    def served(self, said: stream.Said) -> None:
        """An answer came whole."""

    def unserved(self, kind: str, reason: str, reset_at: datetime | None = None) -> None:
        """A request got no whole answer: `spend_limit`, a ceiling of this relay; `usage_limit`, the provider's own
        limit, over at `reset_at`; `provider_error`, anything else of the provider's."""


class Relay(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *, upstream: str, key: str, ceilings: dict[str, float], prices: dict[str, tuple[float, float]],
                 max_output_tokens: int, state: Path, run: Path, run_id: str, providers: dict | None = None,
                 output_caps: dict[str, int] | None = None,
                 only: str | None = None, effort: str | None = None, patience_s: float | None = None,
                 notes: Notes | None = None) -> None:
        """`only`, the one model this run may ask for; `effort`, the reasoning effort of its every request;
        `patience_s`, the longest wait a provider's 429 may ask and still be tried again by the client."""
        self.ledger = Path(state) / LEDGER
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.state_lock = _lock(Path(state) / LOCK)
        try:
            read_ledger(self.ledger)
            super().__init__(('127.0.0.1', 0), Handler)
        except BaseException:
            _unlock(self.state_lock)
            raise
        self.upstream = urlsplit(upstream)
        self.key = key
        self.capability = secrets.token_hex(32)
        self.ceilings = ceilings
        self.prices = dict(prices)
        self.max_output_tokens, self.output_caps = max_output_tokens, dict(output_caps or {})
        self.providers = dict(providers or {})  # model -> the companies a router may send it to
        self.log_path = Path(run) / LOG
        self.run_id = run_id
        self.run_total = 0.0
        self.lock = threading.Lock()
        self.count = 0
        self.reserved: dict[str, float] = {}
        self.only, self.effort, self.patience_s, self.notes = only, effort, patience_s, notes or Notes()
        self.notes.relay = self
        # Of this run: the requests settled at a reservation, or corrected from a record, and whether any was corrected.
        self.estimates: dict[str, float] = {}
        self.corrected = False
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()

    def handle_error(self, request, client_address) -> None:
        """A client that drops its connection is not an error worth printing."""

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server_address[1]}'

    def start(self) -> Relay:
        month = _now().strftime('%Y-%m')  # an older month counts for no ceiling
        left = [item for item in unknown_costs(self.ledger)
                if item['model'] in self.prices and item['time'][:7] == month]
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()
        if left:
            threading.Thread(target=self._ask_all, args=(left[::-1],), daemon=True).start()  # the newest first
        return self

    def stop(self) -> None:
        if self.thread is not None:
            self.shutdown()
        until = time.monotonic() + LEAVING_S
        while self.reserved and time.monotonic() < until:
            time.sleep(0.02)
        with self.lock:
            self.stopping.set()  # nothing more is written to the ledger: what is still open stays at its reservation
        self.server_close()
        _unlock(self.state_lock)

    def log(self, **fields) -> None:
        fields['time'] = _now().isoformat()
        with self.lock, open(self.log_path, 'a', encoding='utf-8') as out:
            out.write(json.dumps(fields) + '\n')

    def _append(self, item: dict) -> None:
        with open(self.ledger, 'a', encoding='utf-8') as out:
            out.write(json.dumps(item) + '\n')
            out.flush()

    def worst_cost(self, model: str, body_bytes: int, output_limit: int) -> float:
        price_in, price_out = self.prices[model]
        return body_bytes * price_in / 1e6 + output_limit * price_out / 1e6

    def spent(self) -> tuple[float, float, bool]:
        """What this run cost, how much of it is an estimate, and whether it surely cost no more than that."""
        with self.lock:
            return self.run_total, sum(self.estimates.values()) + sum(self.reserved.values()), not self.corrected

    def reserve(self, amount: float) -> tuple[str | None, str | None]:
        """(request id, None) when the reservation fits every ceiling, else (None, the ceiling's name, or `stopped`)."""
        with self.lock:
            if self.stopping.is_set():
                return None, 'stopped'
            now = _now()
            day, month = totals(self.ledger, now)
            for name, spent in (('run', self.run_total), ('day', day), ('month', month)):
                if spent + amount > self.ceilings[name] + 1e-9:
                    return None, name
            self.count += 1
            request = f'{self.run_id}-{self.count}'
            self.run_total += amount
            self.reserved[request] = amount
            self._append({'kind': 'reserve', 'request': request, 'time': now.isoformat(), 'usd': amount})
            return request, None

    def settle(self, request: str, usd: float | None, *, stopped: dict | None = None, **log) -> None:
        """Settle `request` at `usd`, or at its reservation when its cost is not known (None), and log it with `log`. A
        local write that fails loses only its line, so the answer already paid for still reaches the client: the ledger
        then holds the reservation, which is never less. Of a `stopped` answer whose `generation` is known, with its
        `model` and the `seconds` it lasted, the real cost is then asked for."""
        with self.lock:
            reserved = self.reserved.pop(request, 0.0)
            item = {'kind': 'settle', 'request': request, 'time': _now().isoformat(),
                    'usd': reserved if usd is None else usd}
            if usd is None:
                self.estimates[request] = reserved
                item['estimate'] = True
                item.update(stopped or {})
            self.run_total += item['usd'] - reserved
            if self.stopping.is_set():
                return
            try:
                self._append(item)
            except OSError:
                pass
        try:
            self.log(**log, request=request)
        except OSError:
            pass
        if 'generation' in item:
            threading.Thread(target=self._ask, args=(item, RECORD_WAITS_S, True), daemon=True).start()

    def _ask_all(self, items: list[dict]) -> None:
        for item in items:
            self._ask(item, (0,), False)

    def _ask(self, item: dict, waits: tuple[float, ...], this_run: bool) -> None:
        """Ask the provider what the stopped answer that `item` settled cost, after each of `waits`, and correct it."""
        for wait in waits:
            if self.stopping.wait(wait):
                return
            raw, said = self._question(item['generation'])
            found = _record(raw, item['generation'])
            cost = record_cost(found, self.prices[item['model']], item.get('seconds'))
            try:
                self.log(kind='generation', request=item['request'], used=cost is not None, **said)
            except OSError:
                pass
            if cost is not None:
                return self._correct(item, this_run, usd=min(cost, item['usd']))
            if not this_run and found.get('cancelled') is False:  # the provider went on: no later answer changes that
                return self._correct(item, this_run, usd=item['usd'], estimate=True)

    def _question(self, generation: str) -> tuple[bytes, dict]:
        """The provider's answer about `generation`, empty when it gives none, and what to log of the question."""
        connection, late = self.connect(RECORD_TIMEOUT_S), threading.Event()
        timer = threading.Timer(RECORD_TIMEOUT_S, lambda: (late.set(), connection.sock and stream.end(connection.sock)))
        timer.daemon = True
        timer.start()
        try:
            connection.request('GET', f'{self.upstream.path.rstrip("/")}/v1/generation?id={generation}',
                               headers={'Authorization': f'Bearer {self.key}'})
            answer, raw = connection.getresponse(), b''
            while piece := answer.read1(65536):
                raw += piece
                if len(raw) > MAX_RECORD:
                    return b'', {'status': answer.status, 'error': 'TooLong'}
            # `read1` says nothing of a body that was cut.
            whole = answer.status == 200 and not answer.length and not late.is_set()
            return raw if whole else b'', {'status': answer.status}
        except (OSError, http.client.HTTPException) as error:
            return b'', {'error': type(error).__name__}
        finally:
            timer.cancel()
            connection.close()

    def _correct(self, item: dict, this_run: bool, **to) -> None:
        """Settle again, `to` another amount or state, what `item` settled at a reservation, on the day it was spent."""
        with self.lock:
            if self.stopping.is_set():
                return
            try:
                self._append({'kind': 'settle', 'request': item['request'], 'time': item['time'], **to})
            except OSError:
                return
            if this_run:
                self.run_total += to['usd'] - item['usd']
                self.estimates[item['request']], self.corrected = to['usd'], True
        self.notes.changed()

    def connect(self, timeout: float) -> http.client.HTTPConnection:
        """A connection to the upstream, not open yet."""
        https = self.upstream.scheme == 'https'
        return (http.client.HTTPSConnection if https else http.client.HTTPConnection)(
            self.upstream.hostname, self.upstream.port, timeout=timeout)


class ClientLeft(Exception):
    """The client's connection is closed: nothing more can be sent to it."""


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True  # each event leaves at once
    server: Relay

    def log_message(self, *args) -> None:
        pass

    def _reply(self, code: int, body: bytes, ctype: str = 'application/json', *, final: bool = False,
               retry_after: str = '') -> None:
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        if final:
            self.send_header('x-should-retry', 'false')
        if RETRY_AFTER.fullmatch(retry_after):
            self.send_header('Retry-After', retry_after)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, reason: str, *, final: bool = False) -> None:
        """An error of the relay's own; `final` asks the client not to send the request again."""
        body = json.dumps({'error': {'message': f'toolframe relay: {reason}', 'type': 'relay'}}).encode()
        self._reply(code, body, final=final)

    def _body(self) -> bytes | None:
        length = self.headers.get('Content-Length')
        if length is None or not length.isdigit() or int(length) > MAX_BODY:
            return None
        return self.rfile.read(int(length))

    def do_CONNECT(self) -> None:
        host = self.path.split(':', 1)[0]
        self.server.log(kind='CONNECT-refused', host=host)
        self.close_connection = True
        self._error(403, f'CONNECT to {host} refused: only the provider is reachable')

    def _proxied(self) -> bool:
        if self.path.startswith(('http://', 'https://')) or '://' in self.path.split('/', 1)[0]:
            host = urlsplit(self.path).hostname or ''
            self.server.log(kind=f'PROXY-{self.command}-refused', host=host)
            self.close_connection = True
            self._error(403, f'proxied request to {host} refused')
            return True
        return False

    def do_GET(self) -> None:
        if self._proxied():
            return
        self.server.log(kind='GET', path=self.path.split('?', 1)[0], status=404)
        self._error(404, 'no such route')

    def do_POST(self) -> None:
        if self._proxied():
            return
        route = self.path.split('?', 1)[0]
        body = self._body()
        if route != ROUTE:
            self.server.log(kind='POST', path=route, status=404)
            return self._error(404, 'no such route')
        bearer = self.headers.get('Authorization', '')
        given = bearer[7:] if bearer.startswith('Bearer ') else ''
        if not hmac.compare_digest(given.encode(), self.server.capability.encode()):
            self.server.log(kind='POST', path=route, status=401, decision='no-capability')
            return self._error(401, 'this run\'s capability is required')
        key = self.server.key.encode()
        headers = ' '.join(f'{k}:{v}' for k, v in self.headers.items()).encode()
        if body is None or key in body or key in headers:
            self.server.log(kind='POST', path=route, status=400, decision='refused-body')
            return self._error(400, 'the request cannot be forwarded')
        try:
            parsed = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            parsed = None
        if not isinstance(parsed, dict):
            self.server.log(kind='POST', path=route, status=400, decision='refused-body')
            return self._error(400, 'the request body is not a JSON object')
        model = parsed.get('model')
        if self.server.only not in (None, model):
            self.server.log(kind='POST', path=route, status=400, decision='refused-other-model')
            return self._error(400, f'this session runs on {self.server.only} alone', final=True)
        if not isinstance(model, str) or model not in self.server.prices:
            self.server.log(kind='POST', path=route, status=400, decision='refused-unpriced-model')
            return self._error(400, 'the model has no price in the policy; the relay refuses unpriced models')
        try:
            what = fields.refused(parsed)
        except RecursionError:
            what = 'a request nested this deep'
        if what is not None:
            self.server.log(kind='POST', path=route, status=400, decision='refused-field', refused=what[:200])
            return self._error(400, f'the relay does not send on {what[:200]}', final=True)
        parsed, limit = capped(parsed, self.server.output_caps.get(model, self.server.max_output_tokens))
        if self.server.effort:
            parsed['reasoning'] = {'effort': self.server.effort}
            for name in ('reasoning_effort', 'verbosity'):  # with some models either one wins over it
                parsed.pop(name, None)
        if model in self.server.providers:  # whatever the client asked for
            parsed['provider'] = {'only': list(self.server.providers[model]), 'allow_fallbacks': False}
        images = fields.images(parsed)
        try:
            body = encoded(parsed)
        except (ValueError, RecursionError):  # a number without end, or a nesting this deep
            self.server.log(kind='POST', path=route, status=400, decision='refused-body')
            return self._error(400, 'the request cannot be forwarded', final=True)
        worst = self.server.worst_cost(model, len(body) + images * fields.IMAGE_TOKENS, limit)
        request, ceiling = self.server.reserve(worst)
        if ceiling == 'stopped':
            return self._error(503, 'the relay has stopped', final=True)
        if request is None:
            self.server.log(kind='POST', path=route, status=402, decision=f'refused-{ceiling}-ceiling')
            most = self.server.ceilings[ceiling]
            reason = (f'the {ceiling} spend ceiling is reached: this request may cost {worst:.2f} USD, and the ceiling '
                      f'is {most:.2f}')
            self.server.notes.unserved('spend_limit', reason)
            return self._error(402, reason)
        self.server.notes.changed()  # before it is sent: whoever is killed then has still said it
        upstream = self.server.upstream
        connection = self.server.connect(UPSTREAM_TIMEOUT_S)
        try:
            connection.connect()
        except OSError as error:
            connection.close()
            self.server.settle(request, 0.0, kind='POST', path=route, status=502, decision='upstream-unreachable',
                               error=type(error).__name__)
            self.server.notes.unserved('provider_error', 'the provider cannot be reached')
            return self._error(502, 'the upstream cannot be reached; nothing was sent')
        price = self.server.prices[model]
        said, log, began = stream.Said(), {'kind': 'POST', 'path': route}, time.monotonic()

        def gone() -> None:
            self.close_connection = True
            cost = self._known_cost(said, price)
            known = isinstance(said.id, str) and GENERATION_ID.fullmatch(said.id) and self.server.key not in said.id
            stopped = {'generation': said.id, 'model': model, 'seconds': round(time.monotonic() - began, 3)}
            self.server.settle(request, cost, stopped=stopped if known else None, **log, decision='client-left',
                               settled_from='reservation' if cost is None else 'usage')
            self.server.notes.changed()

        watch = stream.Watch(self.connection, connection.sock, gone)
        try:
            connection.request('POST', upstream.path.rstrip('/') + ROUTE, body=body, headers={
                'Authorization': f'Bearer {self.server.key}',
                'Content-Type': 'application/json',
            })
            answer = connection.getresponse()
            ctype = answer.getheader('Content-Type', 'application/json')
            said.id = answer.getheader('X-Generation-Id')
            events = ctype.split(';')[0].strip().lower() == 'text/event-stream'
            streams = events and 200 <= answer.status < 300 and answer.status not in (204, 205)
            if streams and self.request_version == 'HTTP/1.1':
                log['status'] = answer.status
                return self._pass_on(request, price, answer, ctype, said, watch, log)
            raw = answer.read()
        except (OSError, http.client.HTTPException) as error:
            if watch.stop():
                return
            self.server.settle(request, None, **{**log, 'status': 502}, decision='upstream-failed',
                               error=type(error).__name__)
            self.server.notes.unserved('provider_error', 'the provider stopped answering')
            return self._error(502, 'the upstream stopped answering a request it may have billed; it is not sent again',
                               final=True)
        finally:
            left = watch.stop()
            connection.close()
        if not left:
            self._pass_whole(request, price, answer, raw, ctype, parsed.get('stream') is True and not events, log)

    def _pass_whole(self, request: str, price: tuple[float, float], answer: http.client.HTTPResponse, raw: bytes,
                    ctype: str, streamed: bool, log: dict) -> None:
        """Settle and send on an answer that was read to its end; `streamed`, a request for a stream that got none."""
        status, said = answer.status, stream.heard(raw)
        good = 200 <= status < 300
        if good and said.error is not None:
            status = stream.error_code(said.error) or 502
        odd = good and said.error is None and (streamed or not raw.strip())  # opencode would ask again for it
        cost = None if said.usage and not said.counted() else settled_cost(raw, price)
        source = ('usage' if cost is not None else
                  'refusal' if status in REFUSALS and not said.generated else 'reservation')
        if source == 'refusal':
            cost = 0.0
        self.server.settle(request, cost, **log, status=502 if odd else status, decision='forwarded',
                           settled_from=source)
        failed = not 200 <= status < 300
        if odd or failed:
            self._tell_unserved(502 if odd else status, said.error, answer)
        elif (told := said if said.answered else stream.heard_events(raw)).answered:
            self.server.notes.answered(told)
            self.server.notes.served(told)
        else:
            self.server.notes.unserved('provider_error', 'the provider answered with no text and no end')
        if odd:
            return self._error(502, 'the upstream answered with something else than the stream it was asked for; it '
                                    'may have been billed and is not sent again', final=True)
        if failed:
            raw = error_without_key(raw, self.server.key)
        self._reply(status, raw, ctype, final=failed and (cost != 0 or self._too_long(status, answer)),
                    retry_after=answer.getheader('Retry-After', '') if failed else '')

    def _pass_on(self, request: str, price: tuple[float, float], answer: http.client.HTTPResponse, ctype: str,
                 said: stream.Said, watch: stream.Watch, log: dict) -> None:
        """Send on a streamed answer event by event, and settle it before the client can know that it ended."""
        last, decision, broken, until, told = stream.DONE, 'forwarded', {}, None, False
        try:
            self._start_stream(answer.status, ctype)
            for event in stream.events(answer, lambda: until is not None and time.monotonic() > until):
                said.hear(event)
                if said.answered and not told:
                    told = True
                    self.server.notes.answered(said)
                if said.error is not None and until is None:  # a `usage` may still follow: wait for it, but not long
                    last, until = event, time.monotonic() + TAIL_S
                    with contextlib.suppress(OSError):  # closed already, with the rest of the answer read
                        watch.provider.settimeout(TAIL_S)
                elif said.done and until is None:
                    last = event
                if said.done:
                    break
                if until is None:
                    self._send_piece(event)
        except ClientLeft:
            watch.leave()
        except (OSError, http.client.HTTPException) as error:
            broken = {'error': type(error).__name__}
        if watch.stop():
            return
        code = stream.error_code(said.error)
        silent = not said.spoke and not said.generated and said.usage is None
        refused = said.error is not None and silent and code in REFUSALS
        bad = said.error is not None or not said.finished
        cost = 0.0 if refused else self._known_cost(said, price)
        if refused:
            last = stream.without(last, lambda said: without_key(said, self.server.key)) + stream.DONE
        elif bad:
            last, decision = stream.failure(code) + stream.DONE, 'stream-failed'
        source = 'refusal' if refused else 'reservation' if cost is None else 'usage'
        self.server.settle(request, cost, **log, decision=decision, **broken, settled_from=source)
        if refused or bad:
            self._tell_unserved(code, said.error, answer)
            if refused and self._too_long(code, answer):  # opencode would wait, and ask again
                last = stream.failure(code) + stream.DONE
        else:
            self.server.notes.served(said)
        try:
            self._send_piece(last)
            self._send_piece(b'')
        except ClientLeft:
            self.close_connection = True

    def _too_long(self, status: int | None, answer: http.client.HTTPResponse) -> bool:
        """Whether the provider's limit is over later than this run may wait for."""
        reset = retry_time(answer.getheader('Retry-After')) if status == 429 else None
        patience = self.server.patience_s
        return reset is not None and patience is not None and (reset - _now()).total_seconds() > patience

    def _tell_unserved(self, status: int | None, error: dict | None, answer: http.client.HTTPResponse) -> None:
        text = without_key(error.get('message'), self.server.key) if isinstance(error, dict) else None
        reason = f'the provider answered {status}' if status else 'the provider stopped the answer before its end'
        reason += f': {text[:500]}' if isinstance(text, str) and text else ''
        kind = 'usage_limit' if status == 429 else 'provider_error'
        self.server.notes.unserved(kind, reason, retry_time(answer.getheader('Retry-After')) if status == 429 else None)

    @staticmethod
    def _known_cost(said: stream.Said, price: tuple[float, float]) -> float | None:
        """The cost a stream said, when it came with the end of the answer: a count some providers send as they go says
        what it had cost by then."""
        return usage_cost(said.counted(), price) if said.settled else None

    def _start_stream(self, status: int, ctype: str) -> None:
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Transfer-Encoding', 'chunked')
        try:
            self.end_headers()
        except OSError:
            raise ClientLeft from None

    def _send_piece(self, data: bytes) -> None:
        """One chunk of a chunked body; the empty one ends it."""
        try:
            self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
        except OSError:
            raise ClientLeft from None

    def handle_other(self) -> None:
        if self._proxied():
            return
        self.server.log(kind=self.command, path=self.path.split('?', 1)[0], status=405)
        self._error(405, 'method not served')

    def __getattr__(self, name: str):
        if name.startswith('do_'):
            return self.handle_other
        raise AttributeError(name)


def read_key(path: Path) -> str:
    from toolframe.launcher.policy import Refused

    try:
        key = Path(path).read_text(encoding='utf-8').strip()
    except OSError as error:
        raise Refused(f'the relay key file cannot be read: {type(error).__name__}') from None
    if not key or any(c.isspace() for c in key):
        raise Refused('the relay key file does not hold one key')
    return key


def wait_ready(url: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    parts = urlsplit(url)
    while time.monotonic() < deadline:
        try:
            connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=1)
            connection.request('GET', '/ready')
            connection.getresponse().read()
            connection.close()
            return
        except OSError:
            time.sleep(0.05)
