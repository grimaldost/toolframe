"""The workflow that runs the suite on GitHub reads the plugins the committed list was recorded on."""

from __future__ import annotations

import json
import re
from pathlib import Path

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
