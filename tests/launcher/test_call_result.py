"""The result of a session another program called, and what is passed on of opencode's output: the whole command, a
stand-in opencode that sends its requests through the relay and prints event lines as opencode 2.2.5 does, and a
provider on a loopback address that follows a script. Every field is read at the end, each in a
session where it is known and in one where it is not, and some while the session still runs.

A request reserves 0.25 USD, and an answer that says its cost says 0.01. Where the order matters, the stand-in waits for
a file the test writes and the provider for an event, never for a clock; every wait has a limit, against hangs only."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import NamedTuple

import pytest

from tests.launcher import test_relay_stopped
from tests.launcher.standin_opencode import OTHER as SUBAGENT
from tests.launcher.test_call_checks import (
    CLOSED, GIT_BASH, LARGE, LIMIT_S, NOTHING_SPENT, SMALL, Call, needs_windows, read_json, until)
from tests.launcher.test_mcp_startup import connected, not_connected
from tests.launcher.test_plan import with_servers
from tests.launcher.test_plugin_versions import listed_plugin, policy_list
from tests.launcher.test_relay_stream import DONE, END, HEAD, HOLD, Script, Scripted, chunk, event, failure, whole
from tests.processes import process_gone
from toolframe.launcher import run

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

RESERVED, COST = 0.25, 0.01
USAGE = {'prompt_tokens': 100, 'completion_tokens': 20, 'cost': COST}


class Patient(Script):
    def take(self, conn, step) -> None:
        step.wait(LIMIT_S) if isinstance(step, threading.Event) else super().take(conn, step)


class Provider(Scripted):
    """Answers the n-th request with the n-th script; an Event in a script is waited for."""

    def __init__(self, *scripts: list) -> None:
        super().__init__(*scripts)
        self.RequestHandlerClass = Patient


def piece(delta: dict | None = None, finish: str | None = None, model: str = SMALL, **top) -> bytes:
    return chunk(event(delta, finish, model=model, provider='Anthropic', **top))


WORD = piece({'role': 'assistant', 'content': 'a word'})


def good(model: str = SMALL, usage: dict | None = USAGE, **top) -> list:
    """A streamed answer with a word, its end and its `usage`."""
    bill = {} if usage is None else {'usage': usage}
    return [HEAD, piece({'content': 'a word'}, model=model, **top), piece({}, 'stop', model=model, **top, **bill),
            chunk(DONE), END]


def refused(status: int, *headers: str) -> list:
    return [whole(b'{"error": {"code": %d, "message": "words of the provider"}}' % status, *headers, status=status)]


def inside(code: int) -> list:
    """A stream that began as a good answer's and holds nothing but an error."""
    return [HEAD, chunk(failure(code) + DONE), END]


class Ended(NamedTuple):
    code: int
    out: bytes
    err: str
    result: dict

    @property
    def start_losses(self) -> list[str]:
        """Every loss the launcher printed, as the result writes it."""
        return [line.removeprefix('launcher: ') for line in self.err.splitlines() if line.startswith('launcher: loss:')]


class Caller:
    """Calls the launcher in one scratch layout, before the provider of the test."""

    def __init__(self, call: Call, provider: Provider | None) -> None:
        self.call, self.provider = call, provider

    def start(self, scenario: str, **options) -> subprocess.Popen:
        self.call.scenario(scenario)
        return self.call.launch(**options)

    def end(self, child: subprocess.Popen) -> Ended:
        out, err = child.communicate(timeout=LIMIT_S)
        return Ended(child.returncode, out, err.decode('utf-8', errors='replace'), self.call.read())

    def run(self, scenario: str, **options) -> Ended:
        done = self.end(self.start(scenario, **options))
        assert done.result is not None, f'no result was written: {done.err}'
        return done

    def go(self, name: str) -> None:
        (self.call.scene / name).touch()

    def until(self, check, what: str):
        """What `check` returns once it is true; the test fails when the launcher ends before that."""
        def met():
            ended = self.call.children[-1].poll() is not None
            found = check()
            assert found or not ended, f'the launcher ended before {what}'
            return found
        return until(met, what)

    def reads(self, check, what: str) -> dict:
        """The first result read for which `check` holds."""
        return self.until(lambda: (found := self.call.read()) and check(found) and found, what)


@pytest.fixture
def calls(tmp_path):
    """`with calls(script, ...) as caller`, a provider of these scripts before it; also a provider made by the test."""
    @contextlib.contextmanager
    def made(*scripts: list, provider=None, upstream: str | None = None, **relay):
        with provider or Provider(*scripts or [good()]) as serving:
            call = Call(tmp_path, upstream or serving.url)
            if relay:
                call.write_policy(**relay)
            try:
                yield Caller(call, serving)
            finally:
                call.close()
    return made


def near(amount: float):
    return pytest.approx(amount, abs=1e-6)


def cost(amount: float, estimated: float = 0, complete: bool = True) -> dict:
    return {'amount': near(amount), 'currency': 'USD', 'estimated': near(estimated), 'complete': complete}


# ---- a good end, and every field it has


def test_a_session_that_ends_well_gives_every_field_it_knows_and_no_other(calls):
    cached = {**USAGE, 'prompt_tokens': 300, 'prompt_tokens_details': {'cached_tokens': 250}}
    with calls(good(), good(usage=cached)) as caller:
        done = caller.run("step(); ask(); text('first'); ask(); text('Done: ação\\n\\nsecond line')")
        spent = sum(item['usd'] for item in ledger_items_of(caller.call) if item['kind'] == 'settle')
    assert done.code == 0
    assert done.result == {
        'version': 1, 'started': True, 'exit_code': 0, 'stopped_by': 'finished', 'model': SMALL,
        'model_reported': SMALL, 'provider': 'Anthropic', 'cost': cost(2 * COST),
        'tokens': {'input': 400, 'output': 40, 'cached': 250}, 'losses': done.result['losses'],
        'last_message': 'Done: ação\n\nsecond line', 'confined': 'none'}
    assert spent == near(2 * COST)
    assert sorted(done.result['losses']) == sorted(done.start_losses) != []
    assert all(line.startswith('loss:') for line in done.result['losses'])


def ledger_items_of(call: Call) -> list[dict]:
    """What the relay's ledger holds; [] before its first line."""
    path = call.ledger / 'ledger.ndjson'
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []


def without_losses(call: Call) -> None:
    """A policy whose start goes without nothing: a list that names a plugin it has, and a ripgrep."""
    ripgrep = call.scene / 'rg.exe'
    ripgrep.write_bytes(b'ripgrep stand-in, never run\n')
    _, rows = listed_plugin(call)
    call.write_policy(fields={**policy_list(call, rows), 'ripgrep': str(ripgrep),
                              'ripgrep_sha256': hashlib.sha256(ripgrep.read_bytes()).hexdigest()})


def test_what_a_session_does_not_know_is_absent(calls):
    with calls() as caller:
        without_losses(caller.call)
        done = caller.run('raise SystemExit(7)')
    assert done.code == 7 and done.start_losses == []
    known = {'version': 1, 'started': False, 'exit_code': 7, 'cost': NOTHING_SPENT, 'confined': 'none'}
    assert done.result == {**known, **{name: done.result[name] for name in ('model',) if name in done.result}}


def test_an_answer_that_tells_no_tokens_gives_none(calls):
    with calls(good(usage={'cost': COST})) as caller:
        done = caller.run("ask(); text('done')")
    assert 'tokens' not in done.result and done.result['cost'] == cost(COST)


# ---- how it stopped


STOPS = {
    # name: (the provider's scripts, requests, --run-usd, stopped_by, started, usage_limit, cost, estimated)
    'a-ceiling': ([good()], 2, '0.255', 'spend_limit', True, False, COST, 0),
    'a-limit': ([refused(429)], 1, None, 'usage_limit', False, True, 0, 0),
    'a-limit-inside-a-stream': ([inside(429)], 1, None, 'usage_limit', False, True, 0, 0),
    'a-failure': ([refused(500)], 1, None, 'provider_error', False, False, RESERVED, RESERVED),
    'a-refusal': ([refused(403)], 1, None, 'provider_error', False, False, 0, 0),
    'a-failure-inside-a-stream': ([inside(502)], 1, None, 'provider_error', False, False, RESERVED, RESERVED),
    'a-cut-after-a-word': ([[HEAD, WORD]], 1, None, 'provider_error', True, False, RESERVED, RESERVED),
    'a-cut-after-reasoning': ([[HEAD, piece({'reasoning': 'well'})]], 1, None, 'provider_error', True, False,
                              RESERVED, RESERVED),
    'a-cut-before-any-word': ([[HEAD, chunk(b': waiting\n\n'), piece({'role': 'assistant'})]], 1, None,
                              'provider_error', False, False, RESERVED, RESERVED),
    'a-failure-then-a-ceiling': ([refused(500)], 2, '0.3', 'spend_limit', False, False, RESERVED, RESERVED),
    'a-failure-then-a-limit': ([refused(500), refused(429)], 2, None, 'usage_limit', False, True, RESERVED, RESERVED),
    'a-limit-then-a-failure': ([refused(429), refused(500)], 2, None, 'provider_error', False, True, RESERVED,
                               RESERVED),
    'a-failure-then-an-answer': ([refused(500), good()], 2, None, None, True, False, RESERVED + COST, RESERVED),
    'a-limit-then-an-answer': ([refused(429), good()], 2, None, None, True, False, COST, 0),
    'every-request-served': ([good()], 1, None, None, True, False, COST, 0),
}


@pytest.mark.parametrize('name', STOPS)
def test_a_session_that_ends_badly_says_what_the_last_request_not_served_met(calls, name):
    scripts, requests, usd, stopped_by, started, limited, amount, estimated = STOPS[name]
    with calls(*scripts) as caller:
        done = caller.run(f'for _ in range({requests}): ask()\nraise SystemExit(1)', run_usd=usd)
    found = done.result
    assert done.code == found['exit_code'] == 1
    assert found.get('stopped_by') == stopped_by and ('stopped_by' in found) is (stopped_by is not None)
    assert found['started'] is started
    assert ('usage_limit' in found) is limited
    assert found['cost'] == cost(amount, estimated)
    if stopped_by is not None:
        assert found['reason'].strip()
    if stopped_by == 'spend_limit':
        assert 'ceiling' in found['reason']
    assert 'last_message' not in found and found['confined'] == 'none'
    assert sorted(found['losses']) == sorted(done.start_losses)  # what a session goes without is said at a good end


def test_a_whole_answer_counts_as_a_streamed_one_does(calls):
    limit = whole(b'{"error": {"code": 429, "message": "words of the provider"}}')
    tool = {'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': 'call_1', 'type': 'function', 'function': {'name': 'read', 'arguments': '{}'}}]}
    body = {'id': 'gen-1', 'model': SMALL, 'provider': 'Anthropic', 'usage': USAGE,
            'choices': [{'index': 0, 'message': tool, 'finish_reason': 'tool_calls'}]}
    with calls([whole(json.dumps(body).encode())], [limit]) as caller:
        done = caller.run('ask(stream=False); ask(stream=False); raise SystemExit(1)')
    assert done.result['stopped_by'] == 'usage_limit' and done.result['usage_limit'] == {'reset_at': None}
    assert done.result['started'] is True and done.result['model'] == SMALL
    assert done.result['tokens'] == {'input': 100, 'output': 20} and done.result['cost'] == cost(COST)


def test_a_provider_that_cannot_be_reached_is_an_error_of_the_provider(calls):
    with calls(upstream=CLOSED) as caller:
        done = caller.run('ask(); raise SystemExit(1)')
    assert done.result['stopped_by'] == 'provider_error' and done.result['reason'].strip()
    assert done.result['started'] is False and done.result['cost'] == NOTHING_SPENT


@pytest.mark.parametrize('scripts, limited', [([refused(500), good()], False), ([refused(429), good()], False),
                                              ([good(), refused(429)], True)],
                         ids=['a-failure-before', 'a-limit-before', 'a-limit-at-the-end'])
def test_a_good_exit_is_a_good_end_whatever_a_request_met(calls, scripts, limited):
    with calls(*scripts) as caller:
        done = caller.run("ask(); ask(); text('done')")
    assert done.code == 0 and done.result['stopped_by'] == 'finished'
    assert 'reason' not in done.result and ('usage_limit' in done.result) is limited
    assert sorted(done.result['losses']) == sorted(done.start_losses)


SPOIL = "(Path(os.environ['XDG_CONFIG_HOME']) / 'opencode' / 'AGENTS.md').write_text('a rule the session wrote')\n"


def test_the_watch_s_stop_comes_before_any_other_reason(calls):
    with calls(refused(500)) as caller:
        done = caller.run(f"ask()\n{SPOIL}wait_for('never')")
    assert done.code == run.EXIT_STOPPED
    assert done.result['stopped_by'] == 'guard' and 'agents.md' in done.result['reason'].lower()
    assert f'launcher: stopped: {done.result["reason"]}' in done.err
    assert isinstance(done.result['exit_code'], int)
    assert done.result['cost'] == cost(RESERVED, RESERVED)


@pytest.mark.parametrize('canary, code', [
    ('', run.EXIT_REFUSED), (SPOIL.replace("os.environ['XDG_CONFIG_HOME'])", "os.environ['XDG_CONFIG_HOME']).parents[3]"
                                           " / 'xdg' / 'config'") + "wait_for('never')", run.EXIT_STOPPED)],
    ids=['it-fails', 'the-watch-stops-it'])
def test_a_start_that_ends_at_the_canary_never_opened_opencode(calls, canary, code):
    with calls() as caller:
        (caller.call.scene / 'canary.py').write_text(canary, encoding='utf-8')
        done = caller.run('ask()')
        assert caller.call.session() is None and caller.provider.requests == []
    assert done.code == code
    assert done.result['started'] is False and done.result['exit_code'] is None
    assert 'stopped_by' not in done.result and done.result['cost'] == NOTHING_SPENT
    assert ('canary' if code == run.EXIT_REFUSED else 'agents.md') in done.result['reason'].lower()


# ---- when a limit frees


def test_a_limit_says_when_it_frees_or_that_this_is_not_known(calls):
    ahead = (datetime.now(UTC) + timedelta(hours=5)).replace(microsecond=0)
    before = datetime.now(UTC)
    with calls(refused(429, 'Retry-After: 3600'), refused(429, f'Retry-After: {format_datetime(ahead, usegmt=True)}'),
               refused(429)) as caller:
        child = caller.start("for n in '123': wait_for('go-' + n); ask(); note('asked-' + n)\nraise SystemExit(1)")
        found = []
        for n in '123':
            caller.go(f'go-{n}')
            caller.until(lambda: (caller.call.scene / f'asked-{n}').exists(), 'the answer')
            count = len(found)
            found.append(caller.reads(lambda r: 'usage_limit' in r and r['usage_limit'] not in found[count - 1:count],
                                      f'the limit {n}')['usage_limit'])
        after = datetime.now(UTC)
        assert caller.end(child).result['usage_limit'] == found[-1] == {'reset_at': None}
    seconds, date = (datetime.fromisoformat(limit['reset_at']) for limit in found[:2])
    assert seconds.utcoffset() is not None and date.utcoffset() is not None
    hour, slack = timedelta(hours=1), timedelta(seconds=2)
    assert before + hour - slack <= seconds <= after + hour + slack
    assert abs(date - ahead) <= slack


# ---- the model and the company


@pytest.mark.parametrize('names, model', [
    ([SMALL, SMALL], SMALL), ([f'{SMALL}-20260115', f'{SMALL}:2026-01-15', f'{SMALL}@001'], SMALL),
    ([SMALL, f'{SMALL}-mini', 'maker/third'], f'{SMALL}-mini'), (['maker/third', SMALL], 'maker/third'),
    ([f'{SMALL}20260115'], f'{SMALL}20260115')],
    ids=['as-asked', 'dated', 'another-in-the-middle', 'another-first', 'a-longer-name'])
def test_the_model_is_the_one_asked_for_unless_an_answer_named_another(calls, names, model):
    with calls(*(good(name) for name in names)) as caller:
        done = caller.run(f"for _ in range({len(names)}): ask()\ntext('done')")
    assert (done.result['model'], done.result['model_reported']) == (model, names[-1])


@pytest.mark.parametrize('said, name', [('anthropic', 'Anthropic'), ('OTHER CLOUD', 'Other Cloud'),
                                        ('Third Cloud', 'Third Cloud')])
def test_the_company_is_named_as_the_policy_names_it(calls, said, name):
    answer = {'id': 'gen-1', 'model': SMALL, 'provider': said, 'usage': USAGE,
              'choices': [{'index': 0, 'message': {'content': 'a word'}, 'finish_reason': 'stop'}]}
    with calls([whole(json.dumps(answer).encode())]) as caller:
        done = caller.run("ask(stream=False); text('done')")
    assert done.result['provider'] == name


def test_the_run_s_own_model_and_effort_reach_the_provider_and_another_model_does_not(calls):
    with calls(good(LARGE)) as caller:
        done = caller.run("ask(); note('other', ask('maker/small')); text('done')", model=LARGE, effort='medium')
        assert read_json(caller.call.scene / 'other') == 400
        (body,) = [json.loads(body) for body in caller.provider.requests]
    assert body['model'] == LARGE and body['reasoning'] == {'effort': 'medium'}
    assert done.result['model'] == LARGE and done.result['stopped_by'] == 'finished'


# ---- what it cost


def test_a_stopped_answer_is_corrected_from_the_provider_s_record_and_said_to_be_an_estimate(calls):
    left = test_relay_stopped.streamed({'id': 'gen-1', 'model': SMALL, **test_relay_stopped.WORD}, gid='gen-1')
    found = test_relay_stopped.record(is_byok=False, total_cost=0.1, native_tokens_prompt=100,
                                      native_tokens_completion=10)
    with calls(provider=test_relay_stopped.Provider(left, records=[found], held=True)) as caller:
        child = caller.start("leave(); wait_for('go'); text('done')")
        caller.until(lambda: ledger_ends(caller.call, 1), 'the settlement')
        before = caller.reads(lambda r: r['cost']['amount'], 'the cost')
        assert before['cost'] == cost(RESERVED, RESERVED)
        caller.provider.release.set()
        caller.until(lambda: ledger_ends(caller.call, 2), 'the correction')
        caller.go('go')
        done = caller.end(child)
    assert done.result['cost'] == cost(0.1, 0.1, complete=False)
    assert done.result['started'] is True


def ledger_ends(call: Call, settlements: int) -> bool:
    return sum(item['kind'] == 'settle' for item in ledger_items_of(call)) >= settlements


# ---- while the session runs


def test_the_result_follows_the_session(calls):
    held = threading.Event()
    with calls([held, *good()], refused(429, 'Retry-After: 5'), good()) as caller:
        child = caller.start("for n in '123': wait_for('go-' + n); ask()\nwait_for('go-4'); text('done')")
        caller.until(caller.call.session, 'the start of the session')
        first = caller.call.read()
        assert first == {**first, 'version': 1, 'started': False, 'exit_code': None, 'cost': NOTHING_SPENT}
        caller.go('go-1')
        sent = caller.reads(lambda r: r['cost']['amount'], 'the request')
        assert sent['cost'] == cost(RESERVED, RESERVED) and sent['started'] is False
        held.set()
        settled = caller.reads(lambda r: 'tokens' in r, 'the answer')
        assert settled['cost'] == cost(COST) and settled['started'] is True
        caller.go('go-2')
        limited = caller.reads(lambda r: 'usage_limit' in r, 'the limit')
        assert limited['usage_limit']['reset_at']
        caller.go('go-3')
        again = caller.reads(lambda r: 'usage_limit' not in r and r['tokens']['input'] == 200, 'the next answer')
        for running in (first, sent, settled, limited, again):
            assert running['exit_code'] is None and 'stopped_by' not in running and running['confined'] == 'none'
        caller.go('go-4')
        done = caller.end(child)
    assert done.result['stopped_by'] == 'finished' and done.result['exit_code'] == 0


def test_a_reader_never_sees_half_a_result(calls):
    seen, wrong, over = set(), [], threading.Event()
    with calls(*[good(usage={**USAGE, 'prompt_tokens': n}) for n in range(1, 41)]) as caller:
        def read() -> None:
            while not over.is_set():
                try:
                    data = caller.call.result.read_bytes()
                except (FileNotFoundError, PermissionError):  # not there yet, or being replaced at this moment
                    continue
                try:
                    seen.add(json.loads(data)['cost']['amount'])
                except ValueError:
                    wrong.append(data)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        done = caller.run("for _ in range(40): ask()\ntext('long ' * 20_000)")
        over.set()
        reader.join(LIMIT_S)
    assert wrong == [] and len(seen) > 2
    assert done.result['tokens']['input'] == sum(range(1, 41)) and done.result['cost'] == cost(40 * COST)


@needs_windows
def test_a_change_is_written_once_a_reader_lets_go_of_the_file(calls):
    """Windows replaces no file that another program has open. Each round holds the file while an answer settles, lets
    go a moment later, and looks for that answer before anything else happens. One round is enough; there are more for a
    machine that stops this process for longer than the launcher tries."""
    pause = threading.Event()  # never set: a pause in which the launcher meets the held file
    with calls(good()) as caller:
        child = caller.start("n = 1\nwhile True:\n wait_for(f'go-{n}')\n if (FOLDER / 'enough').exists(): break\n"
                             " ask(); note(f'asked-{n}'); n += 1\ntext('done')")
        caller.until(caller.call.session, 'the start of the session')
        written, n = False, 0
        while not written and n < 5:
            n += 1
            with open(caller.call.result, 'rb') as held:
                caller.go(f'go-{n}')
                caller.until(lambda: ledger_ends(caller.call, n), 'the settlement')
                pause.wait(0.5)
                assert json.loads(held.read())['cost'] != cost(n * COST)
            written = reads_within(caller, lambda r: r.get('tokens', {}).get('input') == 100 * n)
            caller.until(lambda: (caller.call.scene / f'asked-{n}').exists(), 'the answer')
        caller.go('enough')
        caller.go(f'go-{n + 1}')
        done = caller.end(child)
    assert written, 'no change reached the file after the reader let go of it'
    assert done.code == 0 and done.result['cost'] == cost(n * COST)


def reads_within(caller: Caller, check, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (found := caller.call.read()) and check(found):
            return True
        time.sleep(0.02)
    return False


@needs_windows
def test_a_result_that_cannot_be_replaced_ends_no_request_and_no_session(calls):
    with calls(good()) as caller:
        child = caller.start("wait_for('go'); note('codes', [ask(), ask()]); text('done')")
        caller.until(caller.call.session, 'the start of the session')
        with open(caller.call.result, 'rb') as held:
            caller.go('go')
            out, err = child.communicate(timeout=LIMIT_S)
            assert json.loads(held.read())['exit_code'] is None
        assert read_json(caller.call.scene / 'codes') == [200, 200]
        assert child.returncode == 0, err.decode(errors='replace')
        assert json.loads(out)['part']['text'] == 'done'
        assert caller.call.read()['version'] == 1


def test_a_killed_launcher_leaves_what_it_last_wrote(calls):
    with calls(good(), [HEAD, WORD, HOLD]) as caller:
        child = caller.start('ask(); ask()')
        caller.until(lambda: len(caller.provider.requests) == 2, 'the second request')
        caller.reads(lambda r: r['cost']['amount'] > RESERVED, 'the second reservation')
        child.kill()
        child.wait(LIMIT_S)
        found = caller.call.read()
    assert found['exit_code'] is None and 'stopped_by' not in found
    assert found['started'] is True and found['cost'] == cost(COST + RESERVED, RESERVED)


# ---- whether the session stayed confined


def test_only_a_real_session_that_ended_unchanged_was_confined(calls):
    """One layout, one session after another. The last one changes a rule and ends by itself at once, so a look after
    the end is what sees it."""
    with calls() as caller:
        call = caller.call
        call.write_real_policy()

        def ends(scenario: str) -> Ended:
            call.result.unlink(missing_ok=True)
            return caller.run(scenario)

        child = caller.start("wait_for('go'); ask(); text('done')")
        caller.until(call.session, 'the start of the session')
        assert call.read()['confined'] == 'none'
        caller.go('go')
        done = caller.end(child)
        assert done.code == 0 and done.result['stopped_by'] == 'finished', done.err
        assert done.result['confined'] == 'tools'
        assert ends('raise SystemExit(3)').result == {**call.read(), 'exit_code': 3, 'confined': 'tools'}
        assert ends(f"{SPOIL}wait_for('never')").result['confined'] == 'none'
        assert ends(f"{SPOIL}text('done')").result['confined'] == 'none'


def test_a_real_session_killed_with_its_launcher_is_not_called_confined(calls):
    with calls([HEAD, WORD, HOLD]) as caller:
        caller.call.write_real_policy()
        child = caller.start('ask()')
        caller.reads(lambda r: r['cost']['amount'], 'the request')
        child.kill()
        child.wait(LIMIT_S)
        assert caller.call.read()['confined'] == 'none'


@pytest.mark.parametrize('inside', [False, True], ids=['beside-the-working-folder', 'inside-it'])
def test_a_feedback_file_outside_the_working_folder_is_left_out_of_the_session(calls, inside):
    with calls() as caller:
        call = caller.call
        file = call.tmp / 'daily' / ('work' if inside else 'beside') / 'targets.toml'
        file.parent.mkdir(parents=True)
        file.write_text('', encoding='utf-8')
        call.write_real_policy(fields={'feedback_targets_file': str(file)})
        done = caller.run("text('done')")
        assert done.code == 0, done.err
        assert ('FEEDBACK_TARGETS_FILE' in call.session()['env']) is inside


# ---- a model's own output limit


@pytest.mark.parametrize('called', [True, False], ids=['a-call', 'a-plain-run'])
def test_a_model_s_own_output_limit_is_in_the_body_and_in_the_reservation(calls, called):
    price = {'input_usd_per_mtok': 0.0, 'output_usd_per_mtok': 250.0}
    with calls(good(LARGE, usage={'cost': COST})) as caller:
        call = caller.call
        call.write_policy(model=LARGE, prices={
            LARGE: {**price, 'max_output_tokens': 3000}, SMALL: {**price, 'max_output_tokens': 400},
            'maker/plain': price})
        if called:
            limits = [3000, 3000, 50]
            done = caller.run("ask(); ask(max_tokens=9000); ask(max_tokens=50); text('done')")
        else:
            limits = [3000, 400, 1000]
            call.caller = call.work
            call.scenario("for name in ('maker/large', 'maker/small', 'maker/plain'): ask(name)")
            child = call.launch('--', 'run', 'x', task=None, workdir=None, result=None)
            done = caller.end(child)
        assert done.code == 0, done.err
        assert [json.loads(body)['max_tokens'] for body in caller.provider.requests] == limits
        reserved = [item['usd'] for item in ledger_items_of(call) if item['kind'] == 'reserve']
    assert reserved == [near(limit * 250 / 1e6) for limit in limits]


# ---- what was refused, and what the session went without


def deny(rule: str) -> str:
    """A line the bridge writes for a call it denied."""
    return json.dumps({
        'time': '2027-01-02T10:00:00.000Z', 'source': 'runner', 'command': 'pre', 'native_session_id': 'ses_1',
        'root_session_id': 'ses_1', 'root_lookup': 'not-needed', 'call_id': 'call_1', 'tool': 'shell', 'type': 'shell',
        'entries': [], 'decision': 'deny', 'losses': [], 'refusals': [rule], 'test_options': {}}) + '\n'


def test_the_calls_denied_in_this_session_are_listed_and_an_earlier_one_s_are_not(calls):
    passed = deny('passed').replace('"deny"', '"none"')
    with calls() as caller:
        log = caller.call.home / 'data' / 'bridge-log.jsonl'
        log.parent.mkdir(parents=True)
        log.write_text(deny('from-before') * 3, encoding='utf-8')
        lines = passed + deny('first-rule') + 'not a line of the bridge\n' + deny('second-rule')
        done = caller.run(f'with open({str(log)!r}, "a", encoding="utf-8") as out: out.write({lines!r})\n'
                          "step(); failed_tool('read', 'Permission denied: external_directory')\n"
                          "failed_tool('read', 'File not found: notes.txt'); text('done')")
    said = done.result['refused']
    assert len(said) == 3 and all(isinstance(text, str) and text.strip() for text in said), said
    assert [text for text in said if 'external_directory' in text], said
    assert not [text for text in said if 'from-before' in text or 'File not found' in text], said


def test_a_server_that_did_not_connect_is_a_loss_of_the_end(calls):
    with calls() as caller:
        without_losses(caller.call)
        with_servers(caller.call, alpha=['one', 'one-b'])
        text = caller.call.policy.read_text(encoding='utf-8')
        caller.call.policy.write_text('mcp_servers = { one = ["*"], one-b = ["*"] }\n' + text, encoding='utf-8')
        lines = connected('one-b') + not_connected('one')
        done = caller.run("log = Path(os.environ['XDG_DATA_HOME']) / 'opencode' / 'log' / 'opencode.log'\n"
                          "log.parent.mkdir(parents=True, exist_ok=True)\n"
                          f"log.write_text({lines!r}, encoding='utf-8')\n"
                          "text('done')")
    assert done.code == 0 and len(done.start_losses) == 1
    assert done.result['losses'] == done.start_losses and 'server one ' in done.result['losses'][0]


@pytest.mark.parametrize('scenario, usd, code', [
    ("ask(); ask(); text('done')", '0.255', 0), ('ask()', None, 0), ("text('of another', OTHER_FIRST)", None, 0)],
    ids=['a-ceiling', 'no-text', 'text-of-a-subagent-only'])
def test_a_good_end_says_a_request_a_ceiling_refused_and_that_no_text_came(calls, scenario, usd, code):
    scenario = scenario.replace("text('of another', OTHER_FIRST)", "step(); text('of another', OTHER)")
    with calls(good()) as caller:
        without_losses(caller.call)
        done = caller.run(scenario, run_usd=usd)
    assert done.code == code and done.result['stopped_by'] == 'finished' and 'reason' not in done.result
    assert done.start_losses == [] and len(done.result['losses']) == 1 and done.result['losses'][0].strip()


def test_the_last_message_is_the_main_agent_s_whole_last_text(calls):
    last = 'The end.\n\n```python\nx = "ação"\n```\n' + 'z' * 200_000
    with calls() as caller:
        caller.call.scene.joinpath('last.txt').write_text(last, encoding='utf-8', newline='')
        done = caller.run("step(); text('first'); text('of the subagent', OTHER)\n"
                          "text((FOLDER / 'last.txt').read_bytes().decode('utf-8'))\n"
                          "text('of the subagent, later', OTHER); failed_tool('read', 'File not found')")
    assert done.result['last_message'] == last
    assert SUBAGENT.encode() in done.out


# ---- opencode's output


ODD = (b'{"type":"text"}\n'
       b'  not an event \xe7\xff\x00 \x1b[31m\r\n' b'\n\r\n' b'["a list"]\n'
       b'{"type":"text","part":7}\n'
       + b'x' * 300_000 + b'\n' + 'ação \U0001f600'.encode() + b'\nno line end')


def test_the_output_is_passed_on_byte_for_byte(calls):
    with calls() as caller:
        given = base64.b64encode(ODD).decode()
        done = caller.run(f"import base64\nraw(base64.b64decode({given!r})); raise SystemExit(5)")
    assert done.out == ODD
    assert done.code == done.result['exit_code'] == 5


def test_a_line_is_passed_on_while_the_session_still_runs(calls):
    with calls() as caller:
        child = caller.start("raw(b'one\\n'); wait_for('go-1'); raw(b'two\\n'); wait_for('go-2'); raw(b'three')")
        lines = []
        for n in (1, 2):
            reader = threading.Thread(target=lambda: lines.append(child.stdout.readline()), daemon=True)
            reader.start()
            reader.join(LIMIT_S)
            assert len(lines) == n and child.poll() is None, lines
            caller.go(f'go-{n}')
        assert caller.end(child).out == b'three'
    assert lines == [b'one\n', b'two\n']


@pytest.mark.parametrize('task', [True, False], ids=['a-call', 'a-plain-run'])
def test_without_a_result_opencode_writes_to_the_launcher_s_own_output(calls, tmp_path, task):
    words, options = [], {'result': None}
    with calls() as caller:
        if not task:
            words, options = ['--', 'run', 'x'], {'result': None, 'task': None, 'workdir': None}
            caller.call.caller = caller.call.work
        caller.call.scenario("raw(b'straight on\\n')")
        out = tmp_path / 'out.txt'
        with open(out, 'wb') as handle:
            child = caller.call.launch(*words, stdout=handle, **options)
            child.communicate(timeout=LIMIT_S)
            got = caller.call.session()['stdout']
            assert got == {'file': True, 'id': os.fstat(handle.fileno()).st_ino}
    assert child.returncode == 0 and out.read_bytes() == b'straight on\n'


@pytest.mark.parametrize('code', [0, 6])
def test_a_program_left_with_the_output_open_is_ended_and_does_not_keep_the_launcher(calls, code):
    """The program left behind waits for two minutes, and the limit of the test's wait is shorter."""
    with calls() as caller:
        done = caller.run(f"step(); left_running('left'); ask(); text('done'); raise SystemExit({code})")
        assert process_gone(read_json(caller.call.scene / 'left')), 'the program left behind still runs'
    assert done.code == done.result['exit_code'] == code
    assert done.result['last_message'] == 'done' and done.result.get('stopped_by') == (None if code else 'finished')
    assert done.out.endswith(b'\n') and len(done.out.splitlines()) == 2
