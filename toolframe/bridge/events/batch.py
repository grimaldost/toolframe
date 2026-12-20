"""`batch`: the PostToolBatch event. The adapter does not run PostToolBatch entries yet: the plan writes them as losses, so this
command answers with no entries and says so in its log line.
"""

from __future__ import annotations

from pathlib import Path

from . import shared

EVENT = 'PostToolBatch'
NOTE = f'no {EVENT} entry runs: the plan writes every {EVENT} entry as a loss until the adapter carries the event'


def run(options: dict, envelope: dict, data: Path) -> dict:
    return shared.not_carried('batch', NOTE, options, envelope, data)
