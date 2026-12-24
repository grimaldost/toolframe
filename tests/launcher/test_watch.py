"""The 2 s watch: a change to any watched file, a planted `.pyc`, a project configuration name appearing, or the
system configuration folder appearing, is found."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from tests.processes import HANG_GUARD_S
from toolframe.launcher import watch as watch_module
from toolframe.launcher.watch import Watch, project_candidates


def layout(tmp_path: Path) -> tuple[list[Path], list[Path]]:
    config = tmp_path / 'home' / 'xdg' / 'config' / 'opencode'
    config.mkdir(parents=True)
    (config / 'opencode.json').write_text('{}', encoding='utf-8')
    (config / 'AGENTS.md').write_text('', encoding='utf-8')
    plugin = tmp_path / 'plugins' / 'demo' / 'hooks'
    plugin.mkdir(parents=True)
    (plugin / 'gate.py').write_text('x', encoding='utf-8')
    work = tmp_path / 'work'
    work.mkdir()
    return [config, tmp_path / 'plugins', tmp_path / 'programdata' / 'opencode'], project_candidates(work)


def assert_event_set(watch: Watch) -> None:
    assert watch.changed.wait(HANG_GUARD_S), f'the running watch set no event within the {HANG_GUARD_S:g} s hang guard'


class FakeClock:
    """Stands in for the watch module's `time`: the clock moves only when a fake wait or a fake look moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class FakeStop:
    """Stands in for the watch's stop event: each wait records its timeout and moves the clock past it, and the
    wait after the last of `waits` ends the loop."""

    def __init__(self, clock: FakeClock, waits: int) -> None:
        self.clock = clock
        self.waits = waits
        self.timeouts: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.timeouts.append(timeout)
        self.clock.now += timeout
        return len(self.timeouts) > self.waits

    def set(self) -> None:
        pass


def test_nothing_changed_is_no_difference(tmp_path):
    folders, names = layout(tmp_path)
    assert Watch(folders, names).check() is None


def test_a_write_to_the_configuration_is_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    (folders[0] / 'opencode.json').write_text('{"plugins": []}', encoding='utf-8')
    assert 'opencode.json' in watch.check()


def test_a_write_to_the_global_rules_file_is_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    (folders[0] / 'AGENTS.md').write_text('new rule', encoding='utf-8')
    assert 'agents.md' in watch.check()


def test_a_planted_pyc_under_a_plugin_root_is_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    planted = tmp_path / 'plugins' / 'demo' / 'hooks' / '__pycache__' / 'gate.cpython-314.pyc'
    planted.parent.mkdir()
    planted.write_bytes(b'x')
    assert 'appeared' in watch.check()


def test_a_project_configuration_appearing_above_the_working_folder_is_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    (tmp_path / 'opencode.json').write_text('{}', encoding='utf-8')
    assert 'opencode.json' in watch.check()


def test_the_system_configuration_folder_appearing_is_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    (tmp_path / 'programdata' / 'opencode').mkdir(parents=True)
    assert 'appeared' in watch.check()


def test_the_running_watch_sets_its_event_on_its_first_look_after_a_change(tmp_path, monkeypatch):
    # The change lands after the baseline and before the watch starts, so its first look must find it.
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.2)
    looks = []
    look = watch.check

    def counted():
        found = look()
        looks.append(found)
        return found

    monkeypatch.setattr(watch, 'check', counted)
    (tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py').write_text('changed', encoding='utf-8')
    watch.start()
    try:
        assert_event_set(watch)
        assert len(looks) == 1, looks
        assert 'gate.py' in looks[0]
        assert 'gate.py' in watch.change
    finally:
        watch.stop()


def test_the_running_watch_sets_its_event_on_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.2).start()
    try:
        assert not watch.changed.is_set()
        (tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py').write_text('changed', encoding='utf-8')
        assert_event_set(watch)
        assert 'gate.py' in watch.change
    finally:
        watch.stop()


def test_the_watch_polls_every_two_seconds_by_default(tmp_path):
    folders, names = layout(tmp_path)
    assert watch_module.POLL_S == 2.0
    assert Watch(folders, names).poll_s == 2.0


def test_a_slow_snapshot_does_not_stretch_the_poll_period(tmp_path, monkeypatch):
    # Each look starts one period after the previous one started: the time a look takes is not added to the wait.
    # The loop runs on a fake clock, so what is checked is the wait the watch asks for, not how the machine kept it.
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.4)
    clock = FakeClock()
    stop = FakeStop(clock, waits=4)
    starts = []

    def slow():
        starts.append(clock.now)
        clock.now += 0.3

    monkeypatch.setattr(watch_module, 'time', clock)
    monkeypatch.setattr(watch, 'check', slow)
    monkeypatch.setattr(watch, '_stop', stop)
    watch._loop()
    assert stop.timeouts == pytest.approx([0.4, 0.1, 0.1, 0.1, 0.1])
    assert [b - a for a, b in itertools.pairwise(starts)] == pytest.approx([0.4, 0.4, 0.4])


def test_a_snapshot_hashes_every_file_as_one_by_one_would(tmp_path):
    folders, names = layout(tmp_path)
    for i in range(40):
        (tmp_path / 'plugins' / 'demo' / f'f{i}.txt').write_text(str(i), encoding='utf-8')
    state = watch_module.snapshot(folders, names)
    for i in range(40):
        path = tmp_path / 'plugins' / 'demo' / f'f{i}.txt'
        assert state[watch_module.tree.norm(path)] == watch_module._digest(path)


def test_an_error_raised_while_hashing_stops_the_watch(tmp_path, monkeypatch):
    # A hashing thread's error other than OSError comes back through the pool and stops the session.
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.1)

    def broken(path):
        raise RuntimeError('scratch hashing failure')

    monkeypatch.setattr(watch_module, '_digest', broken)
    watch.start()
    try:
        assert_event_set(watch)
        assert 'RuntimeError' in watch.change and 'scratch hashing failure' in watch.change
    finally:
        watch.stop()


def test_an_error_in_the_watch_loop_is_recorded_as_the_change_and_stops_the_session(tmp_path, monkeypatch):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.1)

    def broken():
        raise PermissionError('scratch failure')

    monkeypatch.setattr(watch, 'check', broken)
    watch.start()
    try:
        assert_event_set(watch)
        assert 'PermissionError' in watch.change and 'scratch failure' in watch.change
    finally:
        watch.stop()


def flaky_digest(monkeypatch, target: Path, unreadable_reads: int) -> list[int]:
    """Make the watch read `target` as unreadable `unreadable_reads` times from now on, then as it is; returns the
    count of reads of `target`, as a one-item list."""
    real = watch_module._digest
    reads = [0]

    def digest(path):
        if Path(path) == target:
            reads[0] += 1
            if reads[0] <= unreadable_reads:
                return 'unreadable'
        return real(path)

    monkeypatch.setattr(watch_module, '_digest', digest)
    return reads


def test_a_file_unreadable_during_one_read_is_read_again_and_is_no_change(tmp_path, monkeypatch):
    # A scanner or a backup can hold a watched file for a moment: one unreadable read does not end the session.
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    target = tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py'
    reads = flaky_digest(monkeypatch, target, unreadable_reads=1)
    assert watch.check() is None
    assert reads[0] == 2, f'the file was read {reads[0]} times'


def test_a_file_still_unreadable_when_read_again_is_a_change(tmp_path, monkeypatch):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    target = tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py'
    flaky_digest(monkeypatch, target, unreadable_reads=2)
    found = watch.check()
    assert found is not None and found.endswith('gate.py changed'), found


def test_a_changed_file_is_still_a_change_when_another_file_reads_unreadable_once(tmp_path, monkeypatch):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names)
    flaky_digest(monkeypatch, tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py', unreadable_reads=1)
    (folders[0] / 'opencode.json').write_text('{"changed": true}', encoding='utf-8')
    found = watch.check()
    assert found is not None and found.endswith('opencode.json changed'), found
