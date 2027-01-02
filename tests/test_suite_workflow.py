"""The workflow that runs the suite on GitHub: it reads the plugins the committed list was recorded on, and its parts
hold every test of the suite."""

from __future__ import annotations

import collections
import json
import re
import subprocess
import sys
from pathlib import Path

from tools.suite_part import PARTS, REPLAY, REPLAYS

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / '.github' / 'workflows' / 'ci.yml'


def test_the_workflow_clones_craft_collection_at_the_commit_the_parity_records_name():
    pinned = re.findall(r'(?m)^  CRAFT_COLLECTION_SHA: ([0-9a-f]{40})$', WORKFLOW.read_text(encoding='utf-8'))
    records = sorted((REPO / 'toolframe' / 'bridge' / 'allowed' / 'parity').glob('*.json'))
    recorded = {json.loads(path.read_text(encoding='utf-8'))['craft_collection_sha'] for path in records}
    assert recorded == set(pinned)


def test_every_action_of_the_workflow_is_pinned_to_a_commit():
    uses = re.findall(r'(?m)^\s*(?:- )?uses: (\S+)', WORKFLOW.read_text(encoding='utf-8'))
    assert uses and all(re.fullmatch(r'[\w./-]+@[0-9a-f]{40}', each) for each in uses), uses


def test_windows_runs_every_part_once_and_no_job_names_a_part_that_does_not_exist():
    jobs = re.findall(r'\{part: ([\w-]+), os: ([\w-]+), python: ', WORKFLOW.read_text(encoding='utf-8'))
    assert sorted(part for part, system in jobs if system == 'windows-latest') == sorted(PARTS)
    assert {part for part, _ in jobs} <= set(PARTS)


# Collects the whole suite, then each part, in one process: pytest runs no test.
COLLECT = """
import json, sys
import pytest
from tools.suite_part import PARTS


class Names:
    def pytest_collection_finish(self, session):
        self.found = [item.nodeid for item in session.items]


def names(arguments):
    plugin = Names()
    code = pytest.main([*arguments, '--collect-only', '-qq'], plugins=[plugin])
    assert code == 0, (arguments, code)
    return plugin.found


once = {arguments: names(arguments) for arguments in [('tests',), *dict.fromkeys(PARTS.values())]}
found = {'whole': once['tests',], **{part: once[arguments] for part, arguments in PARTS.items()}}
open(sys.argv[1], 'w', encoding='utf-8').write(json.dumps(found))
"""


def test_the_parts_hold_every_test_of_the_suite_and_only_the_replay_s_are_in_more_than_one(tmp_path):
    out = tmp_path / 'names.json'
    done = subprocess.run([sys.executable, '-B', '-c', COLLECT, str(out)], cwd=REPO, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', check=False)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    found = json.loads(out.read_text(encoding='utf-8'))
    # A second collection in one process doubles the backslashes of some names, so runs of them count as one; the names
    # are counted, not only compared, so two that become equal still count as two.
    count = {part: collections.Counter(re.sub(r'\\+', '/', name) for name in names) for part, names in found.items()}
    whole = count.pop('whole')
    replay = collections.Counter({name: n for name, n in whole.items() if name.startswith(f'{REPLAY}::')})
    assert replay
    for part in REPLAYS:
        assert count.pop(part) == replay, part
    assert sum(count.values(), replay) == whole
