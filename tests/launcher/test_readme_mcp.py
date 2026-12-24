"""The launcher README's section on MCP servers says what a denied tool and an allowed tool do, as measured: a tool
outside a server's list is not offered and a call to it answers that no such tool is available; a call to an
allowed tool is not judged by the guard, so a tool that runs commands is the same as running a script."""

from __future__ import annotations

from pathlib import Path

README = Path(__file__).resolve().parents[2] / 'toolframe' / 'launcher' / 'README.md'


def text() -> str:
    return ' '.join(README.read_text(encoding='utf-8').split())


def test_a_denied_tool_is_described_as_not_offered():
    found = text()
    assert 'Blocked by configuration policy' not in found
    assert 'No tool named' in found and 'is currently available' in found


def test_an_allowed_tool_is_described_as_unjudged_and_a_command_running_tool_as_a_script():
    found = text()
    assert 'not judged by the guard' in found
    assert 'the same as running a script' in found
