"""A broken plugin fails the parity replay. Each broken plugin is a session copy of the bridge folder with one change
to its plugin; the committed plugin is never edited, so the committed records keep their adapter digest.

- `execute.after` never starts the runner's `post` for a shell call, so the series guard's record of a created pull
  request is never written on the opencode side;
- `execute.before` returns instead of throwing after the runner answers deny, so the runner's deny is never enforced;
- the root lookup is skipped, so a child session's call is judged under the child's own id instead of its root's.

Each copy is replayed for the series guard's two entries alone (`--entry`); the same replay of an unbroken copy is
the control, which must pass. For the copy without `post`, the pre entry's record also shows that the plugin still
loads: its `execute.before` ran and the runner answered each call, so only `post` is missing."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from tests.parity.conftest import BRIDGE, run_parity

pytestmark = pytest.mark.committed_list

# The call, however it is wrapped, up to the semicolon that ends its statement.
POST_CALL = r'await\s+runRunner\(\s*"post"\s*,[^;]*\)(?=\s*;)'
DENY_THROW = 'if (answer.decision === "deny" && reasons !== null) {'
NO_SESSION = 'if (typeof sessionID !== "string" || !sessionID) return failed("the event names no session");'
# Each break: the plugin module, the pattern of the code to break, which must match once, and what replaces it.
BREAKS = {
    'post': ('events/post.js', POST_CALL, 'null /* post is not started for a shell call */'),
    'no-throw': ('events/pre.js', re.escape(DENY_THROW), DENY_THROW + ' return;'),
    'no-root-lookup': ('lib/roots.js', re.escape(NO_SESSION),
                       NO_SESSION + ' return { id: sessionID, lookup: "not-needed" };'),
}
SERIES = ('--entry', 'session-workflow/series_guard-pre', '--entry', 'session-workflow/series_guard-post')
NAMES = ['session-workflow--series_guard-post.json', 'session-workflow--series_guard-pre.json']


def bridge_copy(folder: Path, *, broken: str | None) -> Path:
    copy = folder / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    if broken:
        module, pattern, new = BREAKS[broken]
        plugin = copy / 'opencode' / module
        text = plugin.read_text(encoding='utf-8')
        changed, found = re.subn(pattern, lambda _: new, text)
        assert found == 1, f'the plugin no longer has the code this test breaks ({broken}): {found} matches'
        assert changed != text, f'the break leaves the plugin as it was ({broken})'
        plugin.write_text(changed, encoding='utf-8')
    return copy


def test_an_unbroken_copy_of_the_bridge_passes_the_series_guard_s_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken=None), tmp_path / 'out', *SERIES)
    assert result['code'] == 0, (result['stdout'][-3000:], result['stderr'][-3000:])
    assert sorted(result['records']) == NAMES
    assert all(record['verdict'] == 'pass' for record in result['records'].values())


def test_a_plugin_whose_execute_after_does_not_start_post_fails_the_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken='post'), tmp_path / 'out', *SERIES)
    assert result['code'] != 0, result['stdout'][-3000:]
    assert sorted(result['records']) == NAMES
    post = result['records']['session-workflow--series_guard-post.json']
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert post['verdict'] == 'fail' and pre['verdict'] == 'fail'
    # The records hold calls to replay. This count alone does not show the plugin loaded: a setup that fails still
    # counts every call, each as missing.
    assert pre['counts']['calls'] > 0, ('no call was replayed', pre['problems'][:5])
    # A plugin that did not load, did not log a call, or whose `execute.before` misbehaves, shows here: each call it
    # missed is a `no log line` problem.
    unloaded = [problem for problem in pre['problems']
                if any(sign in problem for sign in ('no log line', 'did not throw', 'threw'))]
    assert not unloaded, unloaded[:5]
    assert any('no log line' in problem for problem in post['problems']), post['problems']
    assert any('not listed' in problem for problem in pre['problems']), pre['problems']


def test_a_plugin_whose_execute_before_does_not_throw_on_a_deny_fails_the_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken='no-throw'), tmp_path / 'out', *SERIES)
    assert result['code'] != 0, result['stdout'][-3000:]
    assert sorted(result['records']) == NAMES
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert pre['verdict'] == 'fail'
    assert any('did not throw' in problem for problem in pre['problems']), pre['problems']


def test_a_plugin_that_judges_a_child_s_call_under_the_child_s_own_id_fails_the_replay(craft, tmp_path):
    result = run_parity(craft, bridge_copy(tmp_path, broken='no-root-lookup'), tmp_path / 'out', *SERIES)
    assert result['code'] != 0, result['stdout'][-3000:]
    assert sorted(result['records']) == NAMES
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert pre['verdict'] == 'fail'
    assert any('not listed' in problem for problem in pre['problems']), pre['problems']
