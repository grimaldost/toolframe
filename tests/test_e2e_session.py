"""The end-to-end session's offline parts: its steps, the installation copy and the stub-log readers."""

from __future__ import annotations

from probes import e2e_session, record


def test_the_steps_are_the_capabilities_the_first_wave_marks_tested():
    assert e2e_session.STEPS == ('uv-rule', 'series-gate', 'owner-acts-shell', 'owner-acts-file', 'skills-listed',
                                 'skill-loaded', 'anchor-command', 'output-style', 'variables')
    assert all(e2e_session.CAPABILITIES[step].strip() for step in e2e_session.STEPS)


def test_every_step_s_probe_id_and_its_mutation_s_are_record_shapes():
    for step in (*e2e_session.STEPS, e2e_session.REAL_STEP):
        assert record.E2E_PROBE.search(f'w1-e2e-{step}')
    assert e2e_session.MUTATION in record.MUTATIONS


def test_the_installation_copy_holds_the_packages_and_no_bytecode(tmp_path):
    install = e2e_session.install_copy(tmp_path / 'install')
    assert (install / 'toolframe' / 'launcher' / 'run.py').is_file()
    assert (install / 'probes' / 'paths' / 'typed.py').is_file()
    assert e2e_session.pycaches([install]) == []
    assert not list(install.rglob('*.pyc'))


def test_a_left_pycache_is_found(tmp_path):
    (tmp_path / 'a' / '__pycache__').mkdir(parents=True)
    assert e2e_session.pycaches([tmp_path]) == [(tmp_path / 'a' / '__pycache__').as_posix()]


def test_the_code_mode_is_read_from_the_offered_tools():
    def log(*names):
        return [{'body': {'messages': [{'role': 'user', 'content': '[toolframe-conv:main] go'}],
                          'tools': [{'type': 'function', 'function': {'name': n}} for n in names]}}]

    assert e2e_session.code_mode(log('shell', 'execute')) == 'on'
    assert e2e_session.code_mode(log('shell', 'read')) == 'off'


def test_the_system_and_user_texts_are_read_from_a_chat_request():
    body = {'messages': [{'role': 'system', 'content': 'style here'}, {'role': 'user', 'content': 'ARGUMENTS: x'}]}
    assert e2e_session.system_text(body) == 'style here'
    assert e2e_session.user_text(body) == 'ARGUMENTS: x'
