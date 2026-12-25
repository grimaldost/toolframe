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


# The whole replay the committed-list tests read runs with the wave the committed list's header declares, so it
# replays exactly the entries a list written with `--wave` holds; a header with no wave runs it without the cap.


def test_the_wave_a_written_list_declares_is_read_from_its_header():
    from toolframe.bridge.parity import engine

    for wave in (1, 2):
        assert conftest.declared_wave(engine.list_text([], wave)) == wave
    assert conftest.declared_wave(engine.list_text([])) is None


def test_the_whole_replay_passes_the_declared_wave_and_no_cap_without_one(tmp_path):
    from toolframe.bridge.parity import engine

    capped = tmp_path / 'capped.toml'
    capped.write_text(engine.list_text([], 1), encoding='utf-8')
    plain = tmp_path / 'plain.toml'
    plain.write_text(engine.list_text([]), encoding='utf-8')
    assert conftest.replay_arguments(capped) == ['--wave', '1']
    assert conftest.replay_arguments(plain) == []
