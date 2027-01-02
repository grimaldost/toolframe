"""A launched `real` session inherits only the variables of a closed list: what the owner exported for other programs,
a key or not, never reaches opencode, nor the commands it runs."""

from __future__ import annotations

import pytest

from tests.launcher.test_plan import Scratch

PLANTED = 'planted-value-of-the-owner'
NAMES = ('OTHER_SERVICE_API_KEY', 'DATABASE_URL', 'PLAIN_NAME', 'AWS_PROFILE', 'PYTHONPATH', 'NODE_OPTIONS')


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def test_a_variable_the_owner_exported_never_reaches_a_real_session(s):
    s.environ.update(dict.fromkeys(NAMES, PLANTED))
    found = Scratch.plan(s, s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    assert not {name.upper() for name in found.env} & set(NAMES)
    assert not [name for name, value in found.env.items() if PLANTED in value]
