"""Run one part of the suite: `python -m tools.suite_part <part> [pytest arguments]`.

The parts are the ones the workflow runs side by side (docs/suite.md). `tests/test_suite_workflow.py` checks that
together they hold every test of the suite, and `tests/parity/test_replay_parts.py` that the replay's parts hold every
call of a whole replay.

Exits with pytest's exit code.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REPLAY = 'tests/parity/test_parity_run.py'
PART_VARIABLE = 'TOOLFRAME_REPLAY_PART'
LISTED, OTHERS = ('-m', 'committed_list'), ('-m', 'not committed_list')
GUARD = tuple(sorted(path.relative_to(REPO).as_posix() for path in (REPO / 'tests' / 'bridge').glob('test_guard_*.py')))
PARTS: dict[str, tuple[str, ...]] = {
    'guard': (*GUARD, *OTHERS),
    'bridge': ('tests/bridge', *(f'--ignore={path}' for path in GUARD), *OTHERS),
    'launcher': ('tests/launcher', *OTHERS),
    'parity': ('tests/parity', *OTHERS),
    'probes': ('tests', '--ignore=tests/bridge', '--ignore=tests/launcher', '--ignore=tests/parity', *OTHERS),
    'replay-partial': ('tests', f'--ignore={REPLAY}', *LISTED),
}
# The whole replay, in the parts its `--part` takes: each runs the same tests on its own share of the calls.
REPLAYS = {'replay-rest': 'rest', 'replay-uv-1': 'uv-1/3', 'replay-uv-2': 'uv-2/3', 'replay-uv-3': 'uv-3/3'}
PARTS.update(dict.fromkeys(REPLAYS, (REPLAY, *LISTED)))


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in PARTS:
        print(f'usage: suite_part.py <part> [pytest arguments]; the parts: {", ".join(PARTS)}', file=sys.stderr)
        return 2
    import pytest

    part, *more = argv
    if part in REPLAYS:
        os.environ[PART_VARIABLE] = REPLAYS[part]
    os.chdir(REPO)
    return pytest.main([*PARTS[part], *more])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
