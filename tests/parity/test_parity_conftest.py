"""The parity tests' replay command: a run reuses no cached record unless the test asks for the cache, so a warm
cache in the shared records folder never stands in for a fresh replay."""

from __future__ import annotations

from pathlib import Path

from tests.parity import conftest


def test_the_replay_command_passes_no_cache_by_default():
    command = conftest.parity_command(Path('c'), Path('a'), Path('o'), '--entry', 'x')
    assert '--no-cache' in command
    assert command[-2:] == ['--entry', 'x'] or '--entry' in command


def test_a_cache_test_opts_in_to_the_cache():
    assert '--no-cache' not in conftest.parity_command(Path('c'), Path('a'), Path('o'), cache=True)
