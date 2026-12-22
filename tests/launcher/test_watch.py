"""The 2 s watch: a change to any watched file, a planted `.pyc`, a project configuration name appearing, or the
system configuration folder appearing, is found."""

from __future__ import annotations

import time
from pathlib import Path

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


def test_the_running_watch_sets_its_event_on_a_change(tmp_path):
    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.2).start()
    try:
        assert not watch.changed.is_set()
        (tmp_path / 'plugins' / 'demo' / 'hooks' / 'gate.py').write_text('changed', encoding='utf-8')
        assert watch.changed.wait(60), 'a hang guard: the watch never saw the change'
        assert 'gate.py' in watch.change
    finally:
        watch.stop()


def test_the_watch_polls_every_two_seconds_by_default(tmp_path):
    from toolframe.launcher import watch as watch_module

    folders, names = layout(tmp_path)
    assert watch_module.POLL_S == 2.0
    assert Watch(folders, names).poll_s == 2.0


def test_a_slow_snapshot_does_not_stretch_the_poll_period(tmp_path, monkeypatch):
    # Each look starts one period after the previous one started: the time a look takes is not added to the wait.
    # A fake clock: each look takes 0.3 of it, and each wait advances it by what the loop asked for.
    from toolframe.launcher import watch as watch_module

    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.4)
    clock = {'now': 100.0}
    starts, waits = [], []

    def slow():
        starts.append(clock['now'])
        clock['now'] += 0.3
        return None

    def wait(seconds):
        waits.append(round(seconds, 6))
        clock['now'] += seconds
        return len(waits) > 4

    monkeypatch.setattr(watch_module.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(watch, 'check', slow)
    monkeypatch.setattr(watch._stop, 'wait', wait)
    watch._loop()
    assert waits[0] == 0.4 and waits[1:] == [0.1, 0.1, 0.1, 0.1], waits
    assert [round(b - a, 6) for a, b in zip(starts, starts[1:])] == [0.4, 0.4, 0.4]


def test_a_snapshot_hashes_every_file_as_one_by_one_would(tmp_path):
    from toolframe.launcher import watch as watch_module

    folders, names = layout(tmp_path)
    for i in range(40):
        (tmp_path / 'plugins' / 'demo' / f'f{i}.txt').write_text(str(i), encoding='utf-8')
    state = watch_module.snapshot(folders, names)
    for i in range(40):
        path = tmp_path / 'plugins' / 'demo' / f'f{i}.txt'
        assert state[watch_module.tree.norm(path)] == watch_module._digest(path)


def test_an_error_raised_while_hashing_stops_the_watch(tmp_path, monkeypatch):
    # A hashing thread's error other than OSError comes back through the pool and stops the session.
    from toolframe.launcher import watch as watch_module

    folders, names = layout(tmp_path)
    watch = Watch(folders, names, poll_s=0.1)

    def broken(path):
        raise RuntimeError('scratch hashing failure')

    monkeypatch.setattr(watch_module, '_digest', broken)
    watch.start()
    try:
        assert watch.changed.wait(60)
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
        assert watch.changed.wait(60)
        assert 'PermissionError' in watch.change and 'scratch failure' in watch.change
    finally:
        watch.stop()
