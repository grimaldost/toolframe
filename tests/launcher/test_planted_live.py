"""End to end: opencode started through the launcher's command line in a repository holding planted `git`, `uv`,
`rg` and `bash` that only write a marker when run. No marker may appear.

The launcher runs with `NoDefaultCurrentDirectoryInExePath` removed from its environment, as on a Windows account
that never set it, from the repository's folder, with a Python plugin (so the synced check runs uv) among its plugin
roots. The stub model asks the session to run git, uv, rg and bash through its shell tool, to search with its `grep`
and `glob` tools, which run ripgrep, and then to search the `tools` subfolder with `grep`.

opencode's own runtime starts `git` (its repository discovery) and `rg` (its grep and glob tools) by bare name and
looks for them in the folder it starts them in before PATH, whatever the variable says. So planted at the
repository's top, where opencode starts them, the programs refuse the start before opencode exists; planted one
folder down, the session runs, and the git, uv, rg and bash it runs are the ones on PATH.

The last search points `grep` at the planted folder: the launcher README's written loss ("A program planted below
the working folder"), the case where opencode would look for `rg` in the folder a search names. Measured with
opencode 2.2.5 in this test home, whose PATH holds no ripgrep, it ran no planted program and answered "ripgrep
execution failed", as the searches from the top do. The test holds that outcome, so a later opencode that starts the
planted `rg` there turns it red, and the README's line then becomes a measured loss.

This test starts opencode: it needs the opencode copy named by `TOOLFRAME_OPENCODE_BIN`, the .NET Framework's C#
compiler for the planted executables, Git Bash and uv.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher.helpers import repo
from tests.launcher.planted import plant, ran
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_session_additions import python_plugin

INSTALLATION = Path(__file__).resolve().parents[2]
VARIABLE = 'NoDefaultCurrentDirectoryInExePath'
OPENCODE = os.environ.get('TOOLFRAME_OPENCODE_BIN')
pytestmark = [
    pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it'),
    pytest.mark.skipif(not OPENCODE or not Path(OPENCODE).is_file(), reason='TOOLFRAME_OPENCODE_BIN names no file'),
]


@pytest.mark.parametrize('place', ['top', 'below'])
def test_a_launched_session_never_runs_a_program_planted_in_its_repository(tmp_path, marker_exe, place):
    from probes import stub_model

    uv = shutil.which('uv', path=os.environ.get('PATH'))
    if uv is None or not os.path.isabs(uv):
        pytest.skip('uv is not on an absolute PATH entry')
    s = Scratch(tmp_path)
    root = python_plugin(s.roots[0])
    synced = subprocess.run([uv, 'sync', '--no-dev', '--project', str(root)],
                            env={**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}, capture_output=True, text=True,
                            timeout=300, stdin=subprocess.DEVNULL, check=False)
    assert synced.returncode == 0, synced.stderr
    work = repo(s.work / 'r', s.environ)
    (work / 'notes.txt').write_text('planted-search-target\n', encoding='utf-8')
    planted = work if place == 'top' else work / 'tools'
    plant(planted, marker_exe)

    steps = [
        stub_model.shell_step('opencode', 'shell', 'git status --short; uv --version; rg --version; bash -c "echo x"'),
        {'tool': 'grep', 'args': {'pattern': 'planted-search-target'}},
        {'tool': 'glob', 'args': {'pattern': '*.txt'}},
        # The written loss: a search pointed at the subfolder that holds the plants.
        {'tool': 'grep', 'args': {'pattern': 'planted-search-target', 'path': 'tools'}},
        {'text': 'done'},
    ]
    log = tmp_path / 'stub.jsonl'
    stub = stub_model.StubServer(log, {'main': steps}).start()
    try:
        policy = s.test_policy(opencode_bin=OPENCODE)
        text = policy.read_text(encoding='utf-8').replace('http://127.0.0.1:9', stub.url)
        policy.write_text(text, encoding='utf-8')
        env = {k: v for k, v in s.environ.items() if k.upper() != VARIABLE.upper()}
        env.update(PYTHONPATH=str(INSTALLATION), PYTHONDONTWRITEBYTECODE='1')
        prompt = f'{stub_model.token("main")} Run the scripted tool calls.'
        done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.launcher', 'run', '--policy', str(policy),
                               '--home', str(s.home), '--', 'run', '--standalone', '--auto', '--format', 'json',
                               prompt], cwd=str(work), env=env, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=900, stdin=subprocess.DEVNULL, check=False)
    finally:
        stub.stop()
    markers = ran(work)
    entries = stub_model.read_log(log)
    results = [stub_model.tool_result(entries, f'call_tf_main_{i}') for i in range(4)]
    print(f'place: {place}')
    print(f'planted markers: {markers}')
    print(f'launcher exit: {done.returncode}')
    print(f'launcher stderr: {done.stderr.strip()[-2000:]}')
    print(f'model requests: {len(stub_model.model_requests(entries))}')
    for i, result in enumerate(results):
        print(f'step {i} result: {result[0][:600] if result else None!r}')
    # Below, this includes the search pointed at the planted folder (the written loss, measured).
    assert markers == [], markers
    if place == 'top':
        assert done.returncode == 3, done.stderr
        assert 'a program the session starts by name' in done.stderr
        assert stub_model.model_requests(entries) == []
    else:
        assert done.returncode == 0, done.stderr
        assert all(result is not None for result in results), 'the session did not run every scripted call'
        assert 'uv ' in results[0][0] and '\nx' in results[0][0]
        # The test homes' PATH holds no ripgrep, so the first grep and glob, which name no path, may fail to find
        # one; they search from the top, where nothing is planted.
        for result in results[1:3]:
            assert 'notes.txt' in result[0] or 'ripgrep execution failed' in result[0], result[0]
