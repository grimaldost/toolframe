"""The canary's refusal when the plugins' content cannot be registered, such as an agent name two plugins share: the
adapter writes that reason among the losses of its `content` line, not as a setup failure, and the refusal quotes it.
The losses that only say what a plugin goes without are never given as the reason."""

from __future__ import annotations

from tests.launcher.test_canary_refusal import run_canary, setup_failed

CONFLICT = ('the agent name reviewer is declared by both plugin alpha and plugin alpha-copy, so the content cannot be '
            'registered')
# Losses the adapter writes for content it registers all the same, longer together than the reason a refusal quotes.
WRITTEN = [f"the agent reviewer-{n}'s effort high is not delivered" for n in range(8)]


def content_line(losses: list[str]) -> dict:
    """The adapter's `content` line, with the fields it writes."""
    return {'time': '2026-12-28T00:00:00.000Z', 'source': 'plugin', 'command': 'content', 'native_session_id': None,
            'root_session_id': None, 'root_lookup': None, 'call_id': None, 'tool': None, 'type': None, 'entries': [],
            'decision': None, 'losses': losses, 'refusals': [], 'test_options': {},
            'content': {'skills': 2, 'commands': 2, 'agents': 1, 'mcp_servers': 0, 'output_styles': 0,
                        'started': '2026-12-28T00:00:00.000Z', 'ms': 500}}


RUNNER_LINE = {'time': '2026-12-28T00:00:00.000000+00:00', 'source': 'runner', 'command': 'content', 'content': [],
               'error': None}


def test_a_name_two_plugins_share_is_the_reason_the_refusal_gives(tmp_path):
    result, folder = run_canary(tmp_path, {'log': [RUNNER_LINE, content_line([*WRITTEN, CONFLICT])]})
    reason = result['reason']
    assert result['ok'] is False
    assert CONFLICT in reason, reason
    assert 'logged no reason' not in reason, reason
    assert str(folder) in reason, reason


def test_losses_of_registered_content_are_not_given_as_the_reason(tmp_path):
    result, _ = run_canary(tmp_path, {'log': [RUNNER_LINE, content_line(WRITTEN)]})
    assert 'the plugin logged no reason' in result['reason'], result['reason']
    assert 'effort high' not in result['reason'], result['reason']


def test_a_setup_failure_is_still_the_reason_beside_losses_of_registered_content(tmp_path):
    result, _ = run_canary(tmp_path, {'log': [content_line(WRITTEN), setup_failed('the plan exited 1')]})
    assert 'the plan exited 1' in result['reason'], result['reason']
    assert 'effort high' not in result['reason'], result['reason']
