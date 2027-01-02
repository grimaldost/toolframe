"""The relay's values `setup` writes: the provider, the model, its price, the output cap and the ceilings `pins.toml`
names, in the policy and not yet confirmed. The record beside the policy holds the same text with those values not
filled in, so the first start shows each of them as added and goes no further without the typed word. Without the
pinned values, or with a policy already there, setup does what it did before."""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import tomllib
from pathlib import Path

import pytest

from tests.launcher.test_setup import Owner
from toolframe.launcher import pins as pins_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import run, setup
from toolframe.launcher.policy import Refused

PINNED = {'upstream': 'https://openrouter.ai/api', 'model': 'anthropic/claude-opus-5.6', 'providers': ['anthropic'],
          'input_usd_per_mtok': 5.0, 'output_usd_per_mtok': 20.0, 'max_output_tokens': 32000, 'run_usd': 8, 'day_usd': 10, 'month_usd': 25}
OTHER = {'upstream': 'https://provider.example.invalid/v9', 'model': 'example/other-model:fast',
         'input_usd_per_mtok': 0.75, 'output_usd_per_mtok': 3.5, 'max_output_tokens': 12345, 'run_usd': 2.5,
         'day_usd': 7, 'month_usd': 41}
FILL_IN = 'FILL-IN'


class Terminal(io.StringIO):
    """A stand-in for the console: it says it is a terminal and holds the line the person types."""

    def isatty(self) -> bool:
        return True


@pytest.fixture
def owner(tmp_path):
    found = Owner(tmp_path)
    found.pins['relay'] = dict(PINNED)
    return found


def policy_file(owner: Owner) -> Path:
    return owner.base / 'policy' / 'policy.toml'


def key_file(owner: Owner) -> Path:
    return owner.base / 'secrets' / 'provider-key.txt'


def files(path: Path) -> list[bytes | None]:
    """The bytes of the policy, its hash record and its recorded copy; None for one that is not there."""
    return [p.read_bytes() if p.exists() else None
            for p in (path, policy_mod.hash_record(path), policy_mod.recorded_copy(path))]


def filled(owner: Owner, pins: dict) -> dict:
    """The [relay] table a policy written with `pins` holds."""
    return {'upstream': pins['upstream'], 'key_file': setup.posix(key_file(owner)), 'model': pins['model'],
            'max_output_tokens': pins['max_output_tokens'], 'run_usd': pins['run_usd'], 'day_usd': pins['day_usd'],
            'month_usd': pins['month_usd'], **({'providers': pins['providers']} if 'providers' in pins else {}),
            'prices': {pins['model']: {'input_usd_per_mtok': pins['input_usd_per_mtok'],
                                       'output_usd_per_mtok': pins['output_usd_per_mtok']}}}


def unfilled(owner: Owner) -> dict:
    """The [relay] table of a text whose relay values are not filled in."""
    return {'upstream': FILL_IN, 'key_file': setup.posix(key_file(owner)), 'model': FILL_IN, 'run_usd': 1,
            'day_usd': 3, 'month_usd': 30,
            'prices': {FILL_IN: {'input_usd_per_mtok': -1, 'output_usd_per_mtok': -1}}}


def without_key_file(table: dict) -> dict:
    """`table` as it parses when its `[relay]` line and its key file are left out: the prices under their own table."""
    found = {key: value for key, value in table.items() if key not in ('key_file', 'prices')}
    return {**found, 'relay': {'prices': table['prices']}}


def listed(printed: str) -> list[str]:
    """The items of the numbered list setup ends with."""
    return [line.strip() for line in printed[printed.index('left to you'):].splitlines()[1:] if line.strip()]


def run_setup(owner: Owner) -> tuple[setup.Result, str]:
    out = io.StringIO()
    found = setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python,
                      opencode_bin=owner.opencode, out=out, source=str(owner.source), ripgrep_cache=owner.ripgrep_cache)
    return found, out.getvalue()


# ---- the pinned values


def test_the_package_pins_the_relay_s_provider_model_price_cap_and_ceilings():
    assert pins_mod.load().get('relay') == PINNED


def test_a_pins_file_without_a_relay_table_has_none_and_one_with_it_has_its_values(tmp_path):
    path = tmp_path / 'pins.toml'
    head = ('source = "https://forge.invalid/p.git"\ncommit = "0"\npython = "3.14.3"\nopencode = "2.2.5"\n'
            'ripgrep_version = "15.1.0"\nripgrep_sha256 = "0"\n\n[plugins]\nalpha = "1.2.3"\n')
    path.write_text(head, encoding='utf-8')
    found = pins_mod.load(path)
    assert found.get('relay', 'no such key') is None
    path.write_text(head + '\n[relay]\n' + ''.join(
        f'{key} = {value!r}\n'.replace("'", '"') for key, value in OTHER.items()), encoding='utf-8')
    assert pins_mod.load(path) == {**found, 'relay': OTHER}


# ---- the policy


@pytest.mark.parametrize('pins', [PINNED, OTHER], ids=['the-package-s', 'others'])
def test_the_policy_holds_the_pinned_values_and_nothing_to_fill_in(owner, pins):
    owner.pins['relay'] = dict(pins)
    assert owner.setup().policy_written
    assert owner.policy()['relay'] == filled(owner, pins)
    text = policy_file(owner).read_text(encoding='utf-8')
    assert FILL_IN not in text and '_per_mtok = -1' not in text


def test_the_policy_loads_before_and_after_the_key_file_exists(owner):
    owner.setup()
    assert not key_file(owner).exists()
    for _ in range(2):
        found = policy_mod.load(policy_file(owner), owner.environ).relay
        assert found == policy_mod.Relay(
            upstream='https://openrouter.ai/api', run_usd=8.0, day_usd=10.0, month_usd=25.0, endpoint=None,
            key_file=key_file(owner), model='anthropic/claude-opus-5.6', max_output_tokens=32000,
            prices={'anthropic/claude-opus-5.6': (5.0, 20.0)}, providers=('anthropic',))
        key_file(owner).write_text('scratch-provider-key-not-real\n', encoding='utf-8')


# ---- the record, and the change the owner is shown


def test_the_record_holds_the_same_text_with_the_relay_s_values_not_filled_in(owner):
    owner.setup()
    path = policy_file(owner)
    recorded = policy_mod.recorded_copy(path).read_bytes()
    assert policy_mod.recorded_hash(path) == hashlib.sha256(recorded).hexdigest()
    before, now = tomllib.loads(recorded.decode('utf-8')), owner.policy()
    assert before.pop('relay') == unfilled(owner)
    now.pop('relay')
    assert before == now
    assert policy_mod.changed(policy_mod.load(path, owner.environ))


def sides(diff: str) -> tuple[list[str], list[str]]:
    """The lines a unified diff takes out and the lines it adds, without their mark."""
    body = diff.splitlines()[2:]
    return [line[1:] for line in body if line.startswith('-')], [line[1:] for line in body if line.startswith('+')]


@pytest.mark.parametrize('pins', [PINNED, OTHER], ids=['the-package-s', 'others'])
def test_the_owner_is_shown_every_value_as_added_and_nothing_outside_the_relay_s_tables(owner, pins):
    owner.pins['relay'] = dict(pins)
    owner.setup()
    path = policy_file(owner)
    diff = policy_mod.change(path, path.read_bytes())
    # The change is against the recorded copy, not the whole file shown for want of one.
    assert diff.splitlines()[0] == '--- policy.toml (as recorded)', diff
    removed, added = sides(diff)
    # Read as TOML, the added lines are the pinned values, whole, and the removed ones what was not filled in.
    assert tomllib.loads('\n'.join(added)) == without_key_file(filled(owner, pins)), diff
    assert tomllib.loads('\n'.join(removed)) == without_key_file(unfilled(owner)), diff
    for name in ('upstream', 'model', 'max_output_tokens', 'run_usd', 'day_usd', 'month_usd', 'input_usd_per_mtok',
                 'output_usd_per_mtok'):
        assert len([line for line in added if line.startswith(f'{name} = ')]) == 1, (name, diff)
    assert len([line for line in added if line.startswith('providers = ')]) == ('providers' in pins), diff
    # Comments included: up to the [relay] table the two texts are the same.
    texts = [data.decode('utf-8') for data in (policy_mod.recorded_copy(path).read_bytes(), path.read_bytes())]
    heads = [text.split('\n[relay]\n')[0] for text in texts]
    assert heads[0] == heads[1] and all('\n[relay]\n' in text for text in texts)


# ---- no start goes on without the typed word


def test_the_record_check_asks_and_a_refusal_records_nothing(owner):
    owner.setup()
    path = policy_file(owner)
    before, asked = files(path), []

    def refuses(diff: str) -> None:
        asked.append(diff)
        raise Refused('not confirmed')

    with pytest.raises(Refused, match='not confirmed'):
        run.check_policy_record(policy_mod.load(path, owner.environ), refuses)
    assert asked == [policy_mod.change(path, path.read_bytes())]
    assert files(path) == before


def test_without_a_terminal_the_record_check_refuses_and_records_nothing(owner, monkeypatch):
    owner.setup()
    path = policy_file(owner)
    before = files(path)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('record\n'))
    with pytest.raises(Refused, match='no terminal'):
        run.check_policy_record(policy_mod.load(path, owner.environ))
    assert files(path) == before


@pytest.mark.parametrize('typed', ['\n', 'yes\n', ''], ids=['enter', 'another-word', 'nothing'])
def test_another_answer_at_the_terminal_refuses_and_records_nothing(owner, monkeypatch, typed):
    owner.setup()
    path = policy_file(owner)
    before = files(path)
    monkeypatch.setattr(sys, 'stdin', Terminal(typed))
    with pytest.raises(Refused, match='not confirmed'):
        run.check_policy_record(policy_mod.load(path, owner.environ))
    assert files(path) == before


def test_the_typed_word_records_the_policy_as_written_and_is_asked_once(owner, monkeypatch, capsys):
    owner.setup()
    path = policy_file(owner)
    written = path.read_bytes()
    pol = policy_mod.load(path, owner.environ)
    monkeypatch.setattr(sys, 'stdin', Terminal('record\n'))
    run.check_policy_record(pol)
    shown = capsys.readouterr().err
    for line in ('+run_usd = 8', '+day_usd = 10', '+month_usd = 25', '+max_output_tokens = 32000'):
        assert line in shown, shown
    assert files(path) == [written, (hashlib.sha256(written).hexdigest() + '\n').encode(), written]
    monkeypatch.setattr(sys, 'stdin', io.StringIO(''))
    run.check_policy_record(pol)


@pytest.mark.skipif(not run.GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')
def test_a_start_with_the_key_in_place_refuses_before_it_renders_or_opens_the_ledger(owner, monkeypatch):
    owner.setup()
    key_file(owner).write_text('scratch-provider-key-not-real\n', encoding='utf-8')
    path = policy_file(owner)
    before = files(path)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('record\n'))
    with pytest.raises(Refused, match='differs from its recorded hash.*no terminal'):
        run.plan(path, owner.base / 'home', owner.base / 'daily', [], owner.environ)
    assert files(path) == before
    assert list((owner.base / 'home').iterdir()) == []
    assert not (path.parent / 'policy.relay-state').exists()


# ---- what is left to the owner


def test_only_the_key_and_a_look_at_the_values_are_left_to_the_owner(owner):
    found, printed = run_setup(owner)
    assert len(found.left) == 2, found.left
    (key,) = [item for item in found.left if setup.posix(key_file(owner)) in item.replace('\\', '/')]
    (look,) = [item for item in found.left if item != key]
    assert 'key' in key and 'credit limit' in key
    assert 'check' in look.lower() and setup.posix(policy_file(owner)) in look.replace('\\', '/')
    for item in found.left:
        assert FILL_IN not in item and not re.search(r'\bfill\b', item, re.IGNORECASE), item
        assert not item.startswith(('the provider:', 'the model:', 'the price:')), item
    items = listed(printed)
    assert len(items) == 2 and all(any(item in line for line in items) for item in found.left), printed


# ---- without the pinned values, and with a policy already there


@pytest.mark.parametrize('pins', ['absent', None], ids=['absent', 'none'])
def test_without_pinned_values_the_policy_is_recorded_as_written_with_the_relay_to_fill_in(owner, pins):
    del owner.pins['relay']
    if pins is None:
        owner.pins['relay'] = None
    found, printed = run_setup(owner)
    path = policy_file(owner)
    assert owner.policy()['relay'] == unfilled(owner)
    written = path.read_bytes()
    assert files(path) == [written, (hashlib.sha256(written).hexdigest() + '\n').encode(), written]
    with pytest.raises(Refused, match='relay'):
        policy_mod.load(path, owner.environ)
    starts = ['the provider:', 'the model:', 'the price:', 'the key:']
    assert [item[:len(start)] for item, start in zip(found.left, starts, strict=True)] == starts
    assert len(listed(printed)) == 4


@pytest.mark.parametrize('recorded', [True, False], ids=['recorded', 'not-recorded'])
def test_an_existing_policy_and_its_record_are_left_byte_for_byte(owner, recorded):
    path = policy_file(owner)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'# the owner\'s own policy\r\nprofile = "real"\n[relay]\nrun_usd = 1\n')
    if recorded:
        policy_mod.hash_record(path).write_bytes(b'0' * 64 + b'\n')
        policy_mod.recorded_copy(path).write_bytes(b'an older text\n')
    before, stamp = files(path), os.stat(path).st_mtime_ns
    found, printed = run_setup(owner)
    assert files(path) == before and os.stat(path).st_mtime_ns == stamp
    assert not found.policy_written and 'left as it is' in printed


def test_setup_run_again_before_the_first_start_leaves_the_values_unconfirmed(owner):
    owner.setup()
    path = policy_file(owner)
    before = files(path)
    owner.setup()
    assert files(path) == before
    assert policy_mod.changed(policy_mod.load(path, owner.environ))
