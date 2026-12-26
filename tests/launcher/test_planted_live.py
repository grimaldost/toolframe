"""End to end: opencode started through the launcher's command line in a repository holding planted `git`, `uv`,
`rg` and `bash` that only write a marker when run. No marker may appear, and opencode's `grep` and `glob` work.

The launcher runs with `NoDefaultCurrentDirectoryInExePath` removed from its environment, as on a Windows account
that never set it, from the repository's folder, with a Python plugin (so the synced check runs uv) among its plugin
roots, and with a policy naming a copy of ripgrep and its SHA-256, as `toolframe setup` writes it. The stub model
asks the session to run git, uv, rg and bash through its shell tool, to search with its `grep` and `glob` tools,
which run ripgrep, and then to point `grep` and `glob` at the `tools` subfolder.

opencode's own runtime starts `git` (its repository discovery) and `rg` (its grep and glob tools) by bare name and
looks for them in the folder it starts them in before PATH, whatever the variable says. So planted at the
repository's top, where opencode starts them, the programs refuse the start before opencode exists; planted one
folder down, the session runs, and the git, uv, rg and bash it runs are the ones on PATH.

The searches pointed at `tools` are the launcher README's case "A program planted below the working folder": a
search that names the folder holding a planted `rg.exe`. Each one has a positive control: `tools` also holds a text
file the same search must find, so a search that failed, or ran nothing, cannot pass as "no planted program ran".

This test starts opencode: it needs the opencode copy named by `TOOLFRAME_OPENCODE_BIN`, a ripgrep `rg.exe` (named
by `TOOLFRAME_RIPGREP_BIN`, else found on an absolute PATH entry), the .NET Framework's C# compiler for the planted
executables, Git Bash and uv.
"""

from __future__ import annotations

import hashlib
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
TARGET = 'planted-search-target'
SEARCH_FAILED = 'ripgrep execution failed'


def ripgrep_source() -> Path | None:
    """The ripgrep this test copies into its scratch installation: `TOOLFRAME_RIPGREP_BIN`, else `rg.exe` on an
    absolute PATH entry."""
    named = os.environ.get('TOOLFRAME_RIPGREP_BIN')
    if named:
        return Path(named) if Path(named).is_file() else None
    found = shutil.which('rg', path=os.environ.get('PATH'))
    return Path(found) if found and os.path.isabs(found) else None


RIPGREP = ripgrep_source()
pytestmark = [
    pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it'),
    pytest.mark.skipif(not OPENCODE or not Path(OPENCODE).is_file(), reason='TOOLFRAME_OPENCODE_BIN names no file'),
    pytest.mark.skipif(RIPGREP is None, reason='no ripgrep: TOOLFRAME_RIPGREP_BIN names no file and no rg.exe is on '
                                               'an absolute PATH entry'),
]


def scripted_steps(stub_model) -> list[dict]:
    return [
        stub_model.shell_step('opencode', 'shell', 'git status --short; uv --version; rg --version; bash -c "echo x"'),
        {'tool': 'grep', 'args': {'pattern': TARGET}},
        {'tool': 'glob', 'args': {'pattern': '*.txt'}},
        # The folder holding the plants, each search with its control file there.
        {'tool': 'grep', 'args': {'pattern': TARGET, 'path': 'tools'}},
        {'tool': 'glob', 'args': {'pattern': '*.txt', 'path': 'tools'}},
        {'text': 'done'},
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
    # The launcher's installation keeps its own copy of ripgrep, outside the test roots.
    rg = tmp_path / 'installation' / 'ripgrep' / 'rg.exe'
    rg.parent.mkdir(parents=True)
    shutil.copyfile(RIPGREP, rg)
    digest = hashlib.sha256(rg.read_bytes()).hexdigest()
    work = repo(s.work / 'r', s.environ)
    (work / 'notes.txt').write_text(f'{TARGET} at the top\n', encoding='utf-8')
    (work / 'tools').mkdir()
    (work / 'tools' / 'notes-below.txt').write_text(f'{TARGET} in tools\n', encoding='utf-8')
    planted = work if place == 'top' else work / 'tools'
    plant(planted, marker_exe)

    steps = scripted_steps(stub_model)
    log = tmp_path / 'stub.jsonl'
    stub = stub_model.StubServer(log, {'main': steps}).start()
    try:
        policy = s.test_policy(opencode_bin=OPENCODE, ripgrep=str(rg), ripgrep_sha256=digest)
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
    results = [stub_model.tool_result(entries, f'call_tf_main_{i}') for i in range(len(steps) - 1)]
    print(f'place: {place}')
    print(f'planted markers: {markers}')
    print(f'launcher exit: {done.returncode}')
    print(f'launcher stderr: {done.stderr.strip()[-2000:]}')
    print(f'model requests: {len(stub_model.model_requests(entries))}')
    for i, result in enumerate(results):
        print(f'step {i} result: {result[0][:600] if result else None!r}')
    assert markers == [], markers
    if place == 'top':
        assert done.returncode == 3, done.stderr
        assert 'a program the session starts by name' in done.stderr
        assert stub_model.model_requests(entries) == []
        return
    assert done.returncode == 0, done.stderr
    assert 'grep and glob will not work' not in done.stderr
    assert all(result is not None for result in results), 'the session did not run every scripted call'
    assert 'uv ' in results[0][0] and '\nx' in results[0][0]
    texts = [result[0] for result in results[1:]]
    for text in texts:
        assert SEARCH_FAILED not in text, text
    grep_top, glob_top, grep_tools, glob_tools = texts
    # grep finds the known file's text, glob its name.
    assert 'notes.txt' in grep_top and TARGET in grep_top, grep_top
    assert 'notes.txt' in glob_top, glob_top
    # The searches pointed at the planted folder ran there: each found the control file, and no plant ran.
    assert 'notes-below.txt' in grep_tools and TARGET in grep_tools, grep_tools
    assert 'notes-below.txt' in glob_tools, glob_tools
