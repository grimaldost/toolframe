"""End to end: the first request a launched session sends to the model carries the text of the repository's rules
files, for a session at the repository's top and for one in a subfolder.

This test starts opencode: it needs the opencode copy named by `TOOLFRAME_OPENCODE_BIN` and Git Bash. The model is a
stub on a loopback address that answers one line; what is read is the first request that offered it tools.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher.helpers import repo
from tests.launcher.test_plan import GIT_BASH, Scratch

INSTALLATION = Path(__file__).resolve().parents[2]
OPENCODE = os.environ.get('TOOLFRAME_OPENCODE_BIN')
pytestmark = [
    pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it'),
    pytest.mark.skipif(not OPENCODE or not Path(OPENCODE).is_file(), reason='TOOLFRAME_OPENCODE_BIN names no file'),
]

TOP, BESIDE, BELOW, ABOVE = 'rule-text-top', 'rule-text-beside', 'rule-text-below', 'rule-text-above'


@pytest.mark.parametrize('place', ['top', 'below'])
def test_the_first_request_carries_the_repository_s_rules(tmp_path, place):
    from probes import stub_model

    s = Scratch(tmp_path)
    top = repo(s.work / 'project', s.environ)
    (top / 'src').mkdir()
    # The folder above the project, the project's top (its CLAUDE.md stands behind the AGENTS.md) and a subfolder.
    for path, text in ((s.work / 'AGENTS.md', ABOVE), (top / 'AGENTS.md', TOP), (top / 'CLAUDE.md', BESIDE),
                       (top / 'src' / 'CLAUDE.md', BELOW)):
        path.write_text(f'Always answer with the words {text}.\n', encoding='utf-8')
    log = tmp_path / 'stub.jsonl'
    stub = stub_model.StubServer(log, {'main': [{'text': 'done'}]}).start()
    try:
        policy = s.test_policy(opencode_bin=OPENCODE)
        policy.write_text(policy.read_text(encoding='utf-8').replace('http://127.0.0.1:9', stub.url), encoding='utf-8')
        env = {**s.environ, 'PYTHONPATH': str(INSTALLATION), 'PYTHONDONTWRITEBYTECODE': '1'}
        done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.launcher', 'run', '--policy', str(policy),
                               '--home', str(s.home), '--', 'run', '--standalone', '--auto', '--format', 'json',
                               f'{stub_model.token("main")} Say done.'],
                              cwd=str(top if place == 'top' else top / 'src'), env=env, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=900, stdin=subprocess.DEVNULL, check=False)
    finally:
        stub.stop()
    requests = [entry['body'] for entry in stub_model.model_requests(stub_model.read_log(log))
                if entry['body'].get('tools') and stub_model.conversation_of(entry['body']) == 'main']
    print(f'place: {place}')
    print(f'launcher exit: {done.returncode}')
    print(f'launcher stderr: {done.stderr.strip()[-2000:]}')
    print(f'model requests with tools: {len(requests)}')
    assert done.returncode == 0, done.stderr
    assert requests, 'the session sent the model no request with tools'
    first = json.dumps(requests[0])
    print('rules in the first request:', [text for text in (TOP, BESIDE, BELOW, ABOVE) if text in first])
    assert TOP in first, 'the first request does not carry the text of the AGENTS.md at the top'
    assert BESIDE not in first, 'the CLAUDE.md beside an AGENTS.md went in too'
    assert ABOVE not in first, 'the rules of the folder above the project went in'
    if place == 'top':
        assert BELOW not in first
    else:
        assert BELOW in first, 'the first request does not carry the text of the session folder\'s CLAUDE.md'
        assert first.index(BELOW) < first.index(TOP), 'the session folder\'s rules do not come first'
