"""A broken plugin fails the parity replay: a session copy of the bridge folder whose `execute.after` never starts
the runner's `post` for a shell call, so the series guard's record of a created pull request is never written on the
opencode side. The committed plugin is never edited, so the committed records keep their adapter digest.

The copy is replayed for the series guard's two entries alone (`--entry`), the entries whose state `post` writes; the
same replay of an unbroken copy is the control, which must pass."""

from __future__ import annotations

import shutil
from pathlib import Path

from tests.parity.conftest import BRIDGE, run_parity

POST_CALL = 'await runRunner("post", envelope(event, root), budgetMs("PostToolUse", profile));'
SERIES = ('--entry', 'session-workflow/series_guard-pre', '--entry', 'session-workflow/series_guard-post')
NAMES = ['session-workflow--series_guard-post.json', 'session-workflow--series_guard-pre.json']


def bridge_copy(folder: Path, *, broken: bool) -> Path:
    copy = folder / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    if broken:
        plugin = copy / 'opencode' / 'index.js'
        text = plugin.read_text(encoding='utf-8')
        assert text.count(POST_CALL) == 1, 'the plugin no longer starts post where this test breaks it'
        plugin.write_text(text.replace(POST_CALL, '// post is not started for a shell call'), encoding='utf-8')
    return copy


def test_an_unbroken_copy_of_the_bridge_passes_the_series_guard_s_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken=False), tmp_path / 'out', *SERIES)
    assert result['code'] == 0, (result['stdout'][-3000:], result['stderr'][-3000:])
    assert sorted(result['records']) == NAMES
    assert all(record['verdict'] == 'pass' for record in result['records'].values())


def test_a_plugin_whose_execute_after_does_not_start_post_fails_the_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken=True), tmp_path / 'out', *SERIES)
    assert result['code'] != 0, result['stdout'][-3000:]
    assert sorted(result['records']) == NAMES
    post = result['records']['session-workflow--series_guard-post.json']
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert post['verdict'] == 'fail' and pre['verdict'] == 'fail'
    assert any('no log line' in problem for problem in post['problems']), post['problems']
    assert any('not listed' in problem for problem in pre['problems']), pre['problems']
