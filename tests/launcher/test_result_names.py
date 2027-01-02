"""The result names the company that answered as the policy does, whatever way the answer writes it."""

from __future__ import annotations

import json

import pytest

from toolframe.launcher import stream
from toolframe.launcher.result import Result


def answer(provider: str) -> stream.Said:
    said = stream.Said()
    said.model, said.provider, said.generated = 'a-maker/a-model', provider, True
    return said


@pytest.mark.parametrize(('named', 'answered', 'written'), [
    ('some-host', 'Some Host', 'some-host'),
    ('some-host/fp8', 'Some Host', 'some-host/fp8'),
    ('somehost', 'Some Host', 'somehost'),
    ('s-ai', 'S.AI', 's-ai'),
    ('some-host', 'Another Host', 'Another Host'),
    ('some-host', 'Some Host Two', 'Some Host Two'),
])
def test_the_company_is_named_as_the_policy_names_it(tmp_path, named, answered, written):
    found = Result(tmp_path / 'result.json')
    found.wanted, found.providers = 'a-maker/a-model', (named,)
    found.answered(answer(answered))
    assert json.loads(found.path.read_text(encoding='utf-8'))['provider'] == written
