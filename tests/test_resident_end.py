"""The end of a resident that outlived its session: first through its own shutdown (the stop file beside its trace),
then, for one that ignores the stop file, by its recorded process id, but only after checking that the process is the
session's resident: a process id the session's trace or start lines name, an image that is the resident's
interpreter, and a process created while the session ran.

The stand-in resident here has no watch and reads no stop file; it lives until its stdin closes, which is how each
test ends it when the code under test did not.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from probes import paths
from tests.test_resident import build, craft  # noqa: F401 - `craft` is a fixture

IGNORES_STOP = 'import os, sys\nprint(os.getpid(), flush=True)\nsys.stdin.read()\n'


class StandInResident:
    def __init__(self) -> None:
        self.launched_at = time.time()
        self.proc = subprocess.Popen([sys.executable, '-c', IGNORES_STOP], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
        # The interpreter may run the code in a child of the process it started (a venv's launcher): the process
        # that answers is the one whose id it prints.
        self.pid = int(self.proc.stdout.readline())

    def close(self) -> None:
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        self.proc.wait(timeout=60)


def session_home(tmp_path: Path, trace_pids: list[int], start_lines: list[dict] = ()) -> Path:
    home = tmp_path / 'home'
    folder = home / 'resident'
    folder.mkdir(parents=True)
    (folder / 'trace.jsonl').write_text(
        ''.join(json.dumps({'tool_use_id': f'c{i}', 'pid': pid}) + '\n' for i, pid in enumerate(trace_pids)),
        encoding='utf-8')
    if start_lines:
        (folder / paths.RESIDENT_START).write_text(''.join(json.dumps(x) + '\n' for x in start_lines),
                                                   encoding='utf-8')
    return home


def facts_for(stand_in: StandInResident, **extra) -> dict:
    return {'resident_trace': 'resident/trace.jsonl', 'resident_pid': None, 'resident_port': None,
            'resident_python': sys.executable, 'launched_at': stand_in.launched_at, 'ended_at': time.time(), **extra}


def test_a_resident_that_ignores_its_stop_file_is_ended_by_its_recorded_process_id(tmp_path):
    stand_in = StandInResident()
    try:
        home = session_home(tmp_path, [stand_in.pid])
        settled = paths.settle_resident(home, facts_for(stand_in), allowance_s=0.3, stop_wait_s=0.3)
        assert settled['outlived'] == 1 and settled['ended'] == 'terminated'
        assert stand_in.proc.wait(timeout=60) is not None
        assert not paths.alive(stand_in.pid)
        assert not (home / 'resident' / paths.RESIDENT_STOP).exists()
    finally:
        stand_in.close()


def test_a_process_the_session_s_files_do_not_name_is_never_ended(tmp_path):
    stand_in = StandInResident()
    try:
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2, recorded=set(),
                                   python=sys.executable)
        assert ended['outlived'] is True and ended['ended'].startswith('refused')
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_process_whose_image_is_not_the_resident_s_interpreter_is_never_ended(tmp_path):
    stand_in = StandInResident()
    try:
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2,
                                   recorded={stand_in.pid}, python='C:/Users/me/venv/Scripts/other.exe',
                                   window=(stand_in.launched_at, time.time()))
        assert ended['ended'].startswith('refused') and 'image' in ended['ended']
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_process_created_outside_the_session_is_never_ended(tmp_path):
    stand_in = StandInResident()
    try:
        later = time.time() + 3600
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2,
                                   recorded={stand_in.pid}, python=sys.executable, window=(later, later + 10))
        assert ended['ended'].startswith('refused') and 'created' in ended['ended']
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_process_whose_id_the_resident_recorded_as_its_own_exit_is_never_ended(tmp_path):
    """The resident exited and wrote its exit line; a process that later holds the same id (the stand-in here: named
    in the trace, of the resident's interpreter, created inside the span) is not the resident."""
    stand_in = StandInResident()
    try:
        exit_line = {'event': 'exit', 'pid': stand_in.pid, 'at': datetime.now(timezone.utc).isoformat()}
        home = session_home(tmp_path, [stand_in.pid], [exit_line])
        settled = paths.settle_resident(home, facts_for(stand_in), allowance_s=0.3, stop_wait_s=0.3)
        assert settled['outlived'] == 1
        assert settled['ended'] == 'refused: the resident recorded its own exit'
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_process_created_after_the_session_ended_is_never_ended_even_within_the_slack(tmp_path):
    """A resident is never created after its session ends, so the creation check has no slack at the window's end."""
    began = time.time()
    ended_at = time.time()
    time.sleep(0.5)
    stand_in = StandInResident()
    try:
        assert stand_in.launched_at - ended_at < paths._CREATED_SLACK_S
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2,
                                   recorded={stand_in.pid}, python=sys.executable, window=(began, ended_at))
        assert ended['ended'].startswith('refused') and 'created' in ended['ended']
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_resident_probe_plugin_s_launch_names_the_interpreter_its_resident_runs(tmp_path, craft):
    from types import SimpleNamespace

    from probes import plugins

    for name in ('cc-frame-res', 'oc-bridge-res'):
        arm, layout = build(tmp_path / name, name, craft)
        session = SimpleNamespace(test_home=tmp_path / name / 'home', env={})
        facts = arm.resident_facts_before(session, layout)
        assert facts['resident_python'] == layout.venv_python.as_posix()
        assert json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))['python'] == facts['resident_python']
        assert plugins.TRACE_ENV in session.env


# ---- an arm whose launch facts name neither the interpreter nor the session's span: the runner's own span decides

BARE_FACTS = {'resident_trace': 'resident/trace.jsonl', 'resident_pid': None, 'resident_port': None}


def test_a_process_started_before_the_session_the_runner_measured_is_never_ended_when_the_facts_give_no_span(
        tmp_path):
    stand_in = StandInResident()
    try:
        time.sleep(paths._CREATED_SLACK_S + 0.6)
        began = time.time()
        home = session_home(tmp_path, [stand_in.pid])
        settled = paths.settle_resident(home, dict(BARE_FACTS), allowance_s=0.3, stop_wait_s=0.3,
                                        span=(began, time.time()))
        assert settled['outlived'] == 1
        assert settled['ended'].startswith('refused') and 'created' in settled['ended']
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_resident_created_in_the_session_the_runner_measured_is_ended_when_the_facts_give_no_span(tmp_path):
    began = time.time()
    stand_in = StandInResident()
    try:
        home = session_home(tmp_path, [stand_in.pid])
        settled = paths.settle_resident(home, dict(BARE_FACTS), allowance_s=0.3, stop_wait_s=0.3,
                                        span=(began, time.time()))
        assert settled['ended'] == 'terminated'
        assert stand_in.proc.wait(timeout=60) is not None
    finally:
        stand_in.close()


def test_a_process_is_never_ended_when_neither_an_interpreter_nor_a_span_ties_it_to_the_session(tmp_path):
    stand_in = StandInResident()
    try:
        home = session_home(tmp_path, [stand_in.pid])
        settled = paths.settle_resident(home, dict(BARE_FACTS), allowance_s=0.3, stop_wait_s=0.3)
        assert settled['ended'].startswith('refused')
        assert paths.alive(stand_in.pid)
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2,
                                   recorded={stand_in.pid}, python=None, window=None)
        assert ended['ended'].startswith('refused')
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_a_process_of_the_resident_s_interpreter_is_never_ended_when_no_span_ties_it_to_the_session(tmp_path):
    """The facts name the interpreter but no span, and the caller gives none: the interpreter may be shared with
    other processes of the machine, so it alone does not tie a process to the session."""
    stand_in = StandInResident()
    try:
        home = session_home(tmp_path, [stand_in.pid])
        facts = dict(BARE_FACTS, resident_python=sys.executable)
        settled = paths.settle_resident(home, facts, allowance_s=0.3, stop_wait_s=0.3)
        assert settled['outlived'] == 1
        assert settled['ended'].startswith('refused') and 'span' in settled['ended']
        assert paths.alive(stand_in.pid)
        ended = paths.end_resident(tmp_path, stand_in.pid, allowance_s=0.2, stop_wait_s=0.2,
                                   recorded={stand_in.pid}, python=sys.executable, window=None)
        assert ended['ended'].startswith('refused') and 'span' in ended['ended']
        assert paths.alive(stand_in.pid)
    finally:
        stand_in.close()


def test_an_arm_that_names_its_interpreter_and_no_span_is_ended_through_the_span_its_caller_measured(tmp_path):
    """Every caller hands the span it measured around the launch, so an arm whose facts name the interpreter and no
    span keeps the end by its verified process id."""
    began = time.time()
    stand_in = StandInResident()
    try:
        home = session_home(tmp_path, [stand_in.pid])
        facts = dict(BARE_FACTS, resident_python=sys.executable)
        settled = paths.settle_resident(home, facts, allowance_s=0.3, stop_wait_s=0.3, span=(began, time.time()))
        assert settled['ended'] == 'terminated'
        assert stand_in.proc.wait(timeout=60) is not None
    finally:
        stand_in.close()


def test_a_resident_probe_plugin_s_launch_reports_the_span_that_ends_its_outliving_resident(tmp_path, craft,
                                                                                          monkeypatch):
    """A probe plugin's own launch (the harness replaced by a stand-in that starts a resident ignoring its stop file
    and names it in the trace) reports the interpreter and the session's span in its facts, so the facts alone, with
    no span from the caller, still end the resident by its verified process id."""
    from types import SimpleNamespace

    from probes import homes

    stand_ins = []

    def run_process(argv, **kwargs):
        stand_in = StandInResident()
        stand_ins.append(stand_in)
        trace = Path(kwargs['env'][plugins.TRACE_ENV])
        trace.write_text(json.dumps({'tool_use_id': 'c0', 'pid': stand_in.pid}) + '\n', encoding='utf-8')
        return 0, 0.1

    from probes import plugins

    monkeypatch.setattr(homes, 'run_process', run_process)
    for name in ('cc-frame-res', 'oc-bridge-res'):
        arm, layout = build(tmp_path / name, name, craft)
        folder = tmp_path / name / 'session'
        home, evidence = folder / 'probe-home', folder / 'evidence'
        home.mkdir(parents=True)
        evidence.mkdir()
        (home / plugins.SPEC).write_text(json.dumps({'kind': 'rule-alone', 'layout': str(layout.root),
                                                      'plugin_dirs': []}), encoding='utf-8')
        session = SimpleNamespace(test_home=folder / 'home', env={}, binary=Path('C:/Users/me/harness.exe'),
                                  argv_tail=[], workdir=folder, evidence=evidence)
        try:
            launch = arm.launch(session, home)
            facts = launch.facts
            assert facts['resident_python'] and facts['launched_at'] <= facts['ended_at']
            settled = paths.settle_resident(session.test_home, facts, allowance_s=0.3, stop_wait_s=0.3)
            assert settled['ended'] == 'terminated', name
            assert stand_ins[-1].proc.wait(timeout=60) is not None
        finally:
            for stand_in in stand_ins:
                stand_in.close()


def test_a_probe_plugin_s_launch_facts_get_the_same_end_decision_whatever_span_the_runner_measured(tmp_path):
    """A probe plugin's launch reports `resident_python`, `launched_at` and `ended_at`: those decide, as before, and
    the runner's own span (here one that would leave the process out) changes nothing."""
    later = time.time() + 3600
    decisions = []
    for span in (None, (later, later + 10)):
        stand_in = StandInResident()
        try:
            home = session_home(tmp_path / str(len(decisions)), [stand_in.pid])
            settled = paths.settle_resident(home, facts_for(stand_in), allowance_s=0.3, stop_wait_s=0.3, span=span)
            decisions.append((settled['outlived'], settled['ended']))
        finally:
            stand_in.close()
    assert decisions == [(1, 'terminated'), (1, 'terminated')]


def test_a_resident_that_exits_in_its_allowance_is_not_outlived_and_its_signed_exit_time_is_kept(tmp_path):
    proc = subprocess.Popen([sys.executable, '-c', 'import os; print(os.getpid(), flush=True)'],
                            stdout=subprocess.PIPE, text=True)
    pid = int(proc.stdout.readline())
    proc.wait(timeout=60)
    exit_at = datetime.now(timezone.utc)
    time.sleep(0.3)
    ended_at = time.time()
    home = session_home(tmp_path, [pid], [{'event': 'exit', 'pid': pid, 'at': exit_at.isoformat()}])
    settled = paths.settle_resident(home, {'resident_trace': 'resident/trace.jsonl', 'resident_pid': pid,
                                           'resident_port': 24001, 'ended_at': ended_at}, allowance_s=1)
    assert settled['outlived'] == 0 and settled['ended'] == 'exited'
    assert settled['gone_within_s'] == 0.0
    assert settled['gone_signed_s'] < -0.2
    assert settled['exit_at'] == exit_at.isoformat()


# ---- an interpreter reached through a folder link


def folder_link(link: Path, target: Path) -> None:
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_venv_whose_home_goes_through_a_folder_link_has_its_base_interpreter_s_image(tmp_path):
    """uv's managed Python is a folder link: a venv made from it names the link in `home` and has no `executable`,
    while the system reports the image under the folder the link leads to."""
    base = tmp_path / 'python-3.14.3'
    base.mkdir()
    (base / 'python.exe').write_bytes(b'')
    folder_link(tmp_path / 'python-3.14', base)
    scripts = tmp_path / 'venv' / 'Scripts'
    scripts.mkdir(parents=True)
    (scripts / 'python.exe').write_bytes(b'')
    (tmp_path / 'venv' / 'pyvenv.cfg').write_text(f'home = {tmp_path / "python-3.14"}\n', encoding='utf-8')
    images = paths.interpreter_images(scripts / 'python.exe')
    assert paths._norm(os.path.realpath(base / 'python.exe')) in images, images
    assert paths._norm(tmp_path / 'python-3.14' / 'python.exe') in images, images
