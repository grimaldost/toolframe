"""Each driver against the craft-collection tree under test, with no adapter: the driver runs the test module whole,
every core test of it still passes with the seam patched, and the seam records at least one call of the script the
corpus names. Each corpus runs in its own process, so one module's imports never reach another's."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from toolframe.bridge.parity import drivers

REPO = Path(__file__).resolve().parents[2]
PROBE = """
import json, sys, tempfile
from pathlib import Path
from toolframe.bridge.parity import drivers

class Recorder:
    def __init__(self):
        self.calls, self.python = [], sys.executable

    def starting(self, env):
        return None

    def twins_for(self, env, side='opencode'):
        # each side's own state folders, as the engine makes them: the direct process writes in no folder a test reads
        found = dict(env)
        for name in drivers.STATE_ENV:
            if env.get(name):
                found[name] = tempfile.mkdtemp(prefix=side)
        return found

    def replay_call(self, corpus, key, data, env, code, stdout, stderr, cwd=None, left=None):
        self.calls.append({'code': code, 'bytes': len(data or b'')})

corpus = next(c for c in drivers.CORPORA if c.name == sys.argv[1])
craft = Path(sys.argv[2])
module = drivers.import_from((craft / corpus.path).parent, Path(corpus.module).stem)
recorder = Recorder()
failed = drivers.DRIVERS[corpus.kind](recorder, corpus, module)
print(json.dumps({'failed': failed, 'calls': len(recorder.calls)}))
"""
DRIVEN = [corpus.name for corpus in drivers.CORPORA if corpus.kind in drivers.DRIVERS]


@pytest.mark.parametrize('name', DRIVEN)
def test_each_driver_keeps_its_module_green_and_records_calls(name, tmp_path):
    craft = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not craft:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the drivers run the test modules of that tree')
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path))
    done = subprocess.run([sys.executable, '-B', '-c', PROBE, name, craft], cwd=tmp_path, capture_output=True,
                          text=True, encoding='utf-8', env={**env, 'PYTHONPATH': str(REPO)}, timeout=900,
                          check=False)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-3000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result['failed'] == [], result['failed']
    assert result['calls'] > 0
