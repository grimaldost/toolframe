"""The problem itself: 20 recorded tasks replayed through the relay with the prices, the
output cap and the ceilings of the policy `setup` writes. None of their requests is refused, and the ledger holds
what they really cost; under a run ceiling of 1 the same replay refuses some.

`paid_tasks.json` holds each task's requests as [body bytes, prompt tokens, completion tokens, router's fee, provider's
bill]. They come from real tasks, every number multiplied by one factor, so what they say of each other is real and the
amounts are not. The provider is a loopback stub that answers with them, as for a person's own provider key."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.launcher.test_relay_cost import Provider, send
from tests.launcher.test_setup import Owner
from toolframe.launcher import pins as pins_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import relay as relay_mod

TASKS = json.loads(Path(__file__).with_name('paid_tasks.json').read_text(encoding='utf-8'))
# How much larger than the recorded body a forwarded one may be.
SLACK = 32


def real_cost(task: list) -> float:
    return sum(fee + bill for _, _, _, fee, bill in task)


def written(tmp_path: Path) -> policy_mod.Policy:
    """The policy `setup` writes with the package's own pinned relay values, read from the file, with the model those
    tasks ran on and its prices put in as the owner would."""
    owner = Owner(tmp_path / 'owner')
    owner.pins['relay'] = pins_mod.load().get('relay')
    found = owner.setup()
    text = found.policy.read_text(encoding='utf-8').replace('FILL-IN', 'the-model')
    text = text.replace('input_usd_per_mtok = -1', 'input_usd_per_mtok = 5.0')
    found.policy.write_text(text.replace('output_usd_per_mtok = -1', 'output_usd_per_mtok = 20.0'), encoding='utf-8')
    return policy_mod.load(found.policy, owner.environ)


def request_body(model: str, cap: int, size: int) -> dict:
    """A request whose JSON is `size` bytes; it already names the output cap, so the relay adds nothing to it."""
    body = {'model': model, 'messages': [{'role': 'user', 'content': ''}], 'max_tokens': cap}
    body['messages'][0]['content'] = 'x' * (size - len(json.dumps(body)))
    return body


def answer(prompt: int, completion: int, fee: float, bill: float) -> bytes:
    return json.dumps({'choices': [], 'usage': {
        'prompt_tokens': prompt, 'completion_tokens': completion, 'total_tokens': prompt + completion, 'cost': fee,
        'is_byok': True, 'cost_details': {'upstream_inference_cost': bill}}}).encode()


@dataclass
class Replay:
    ledger: Path
    # (task, request, status, the relay's answer) of each request that was not served
    refused: list[tuple[int, int, int, str]] = field(default_factory=list)
    run_totals: list[float] = field(default_factory=list)


def replay(pol: policy_mod.Policy, tmp: Path, *, tasks: list = TASKS, run_usd: float | None = None) -> Replay:
    """Each of `tasks` in turn, a run of its own, all on the policy's one ledger. A refused request is noted and its
    task goes on with the next one."""
    found = Replay(pol.state_dir / relay_mod.LEDGER)
    table = pol.relay
    with Provider(b'') as provider:
        for number, task in enumerate(tasks, 1):
            one = relay_mod.Relay(
                upstream=provider.url, key='scratch-provider-key-not-real', prices=table.prices,
                ceilings={'run': table.run_usd if run_usd is None else run_usd, 'day': table.day_usd,
                          'month': table.month_usd},
                max_output_tokens=table.max_output_tokens, state=pol.state_dir, run=tmp / 'runs' / str(number),
                run_id=f'task-{number}').start()
            try:
                for index, (size, prompt, completion, fee, bill) in enumerate(task, 1):
                    provider.answer = answer(prompt, completion, fee, bill)
                    provider.sizes.clear()
                    status, text = send(one, request_body(table.model, table.max_output_tokens, size))
                    if status != 200:
                        found.refused.append((number, index, status, text.decode()))
                        continue
                    (received,) = provider.sizes
                    assert size <= received <= size + SLACK, (number, index, size, received)
                found.run_totals.append(one.run_total)
            finally:
                one.stop()
    return found


def test_the_recorded_tasks_count_three_times_their_cost_at_the_full_price():
    assert len(TASKS) == 20 and all(task and all(len(request) == 5 for request in task) for task in TASKS)
    # With every prompt token at the full input price, those read from the provider's cache included.
    at_price = sum(prompt * 5 / 1e6 + completion * 20 / 1e6 for task in TASKS for _, prompt, completion, _, _ in task)
    assert at_price > 3 * sum(map(real_cost, TASKS))


def test_the_paid_tasks_fit_in_what_setup_writes_and_count_what_they_really_cost(tmp_path):
    pol = written(tmp_path)
    found = replay(pol, tmp_path)
    assert found.refused == []
    assert found.run_totals == [pytest.approx(real_cost(task)) for task in TASKS]
    # Summed over the days of the ledger: across midnight UTC the replay falls on two, and the sum is the same. The
    # whole of it is under the day's ceiling, so on one day it fits as well.
    days = relay_mod.spend_by_day(found.ledger)
    total = sum(usd for usd, _ in days.values())
    assert total == pytest.approx(sum(map(real_cost, TASKS)))
    assert sum(waiting for _, waiting in days.values()) == 0
    assert total <= pol.relay.day_usd


def test_the_same_tasks_under_one_dollar_a_run_are_refused(tmp_path):
    # The control: the replay can fail. The first five tasks are enough for it.
    found = replay(written(tmp_path), tmp_path, tasks=TASKS[:5], run_usd=1.0)
    assert found.refused
    for number, index, status, text in found.refused:
        assert status == 402 and 'the run spend ceiling' in text, (number, index, status, text)
