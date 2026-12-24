"""The launcher's README: its loss table names exactly the loss ids of harness-kit's opencode contract, read from the
pinned reference `TOOLFRAME_KIT_REFERENCE` (never from the plugins under test), each with a status; its owner guide
marks every step as an owner act or a launcher act; it carries no internal spec label."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

import pytest

README = Path(__file__).resolve().parents[2] / 'toolframe' / 'launcher' / 'README.md'
STATUSES = ('carried', 'changed', 'not carried')


def contract_ids() -> list[str]:
    root = os.environ.get('TOOLFRAME_KIT_REFERENCE')
    if not root:
        pytest.skip('TOOLFRAME_KIT_REFERENCE is unset: the contract is read from the pinned reference')
    path = Path(root) / 'harness-kit' / 'src' / 'harness_kit' / 'contracts' / 'opencode.toml'
    return [loss['id'] for loss in tomllib.loads(path.read_text(encoding='utf-8'))['loss']]


def readme_rows() -> dict[str, str]:
    text = README.read_text(encoding='utf-8')
    rows = re.findall(r'^\| `([a-z0-9-]+)` \| ([a-z ]+) \|', text, re.MULTILINE)
    return dict(rows)


def test_the_loss_table_names_exactly_the_contract_s_ids():
    ids = contract_ids()
    assert len(ids) == 15
    assert sorted(readme_rows()) == sorted(ids)


def test_every_loss_has_a_status():
    rows = readme_rows()
    assert rows and all(status in STATUSES for status in rows.values()), rows


def test_every_step_of_the_owner_guide_says_who_acts():
    text = README.read_text(encoding='utf-8')
    guide = text.split('## Owner setup for the `real` profile', 1)[1].split('\n## ', 1)[0]
    steps = re.findall(r'^\d+\. (.*)$', guide, re.MULTILINE)
    assert len(steps) >= 9
    assert all(step.startswith(('Owner act:', 'Launcher act:')) for step in steps), steps
    assert 'separate-user wave' in guide.split('\n1. ', 1)[0]
    assert 'credential = "none"' in guide.split('\n1. ', 1)[0]


def test_the_readme_carries_no_internal_label():
    text = README.read_text(encoding='utf-8')
    # The labels are built from parts so this file carries none of them itself.
    section_sign = chr(0xA7)
    prefixes = ['F' + 'M-', 'S' + 'V-', 'R' + 'R-', 'A' + 'DR-', 'O' + '-']
    assert section_sign not in text
    assert not re.search(r'\b(?:K|D|R|M|I)\d+\b', text)
    assert not any(re.search(r'\b' + re.escape(prefix) + r'\w', text) for prefix in prefixes)
    assert ('harness ' + 'portability') not in text.lower()


def owner_guide() -> str:
    text = README.read_text(encoding='utf-8')
    return text[text.index('## Owner setup for the `real` profile'):].split('\n## ', 1)[0]


@pytest.mark.parametrize('phrase', [
    'where the provider key is kept',
    'where the launcher finds the opencode binary',
    'update the launcher and plugin copies',
    'reads none of the repositories or notes kept there',
    'every `gh` call fails, reads of public repositories included',
])
def test_the_owner_guide_says_what_the_spec_lists(phrase):
    assert phrase in ' '.join(owner_guide().split())


# The owner guide keeps every step and fact of the guide it replaced, worded for the toolframe command.
@pytest.mark.parametrize('phrase', [
    # the step that records the policy's hash, and again after every change
    'Launcher act: `toolframe record-policy --policy',
    "records the policy's hash",
    'again after every change to the policy',
    # the daily real policy, and whether it carries git_system_config
    '`profile = "real"`',
    'no `git_system_config`',
    # the relay table and where the key is kept
    'the `[relay]` table',
    '`run_usd`, `day_usd` and `month_usd`',
    '(`[relay].key_file`',
    # where the binary is found
    '`opencode_bin`',
    # cloning by HTTPS, and updating the clones
    'by HTTPS URL',
    '`git pull` from a normal terminal',
    'run `toolframe setup` again',
    # installing outside the forbidden roots
    'The command lands outside the roots, the forbidden roots and `~/.claude`',
    # gh in the none credential mode
    'In `none` every `gh` call fails',
])
def test_the_owner_guide_keeps_the_earlier_guide_s_steps(phrase):
    assert phrase in ' '.join(owner_guide().split())


@pytest.mark.parametrize('phrase', [
    # a credential inside a value is not caught by the name pattern
    'with a credential in it',
    # the planted-program fence: the top folder within one poll, and names outside the list
    'before the watch\'s next look',
    'a program outside that list',
    # the first-part rule of session_env can admit a generic tool home
    '`CARGO_HOME`',
])
def test_the_readme_states_the_re_check_s_limits(phrase):
    assert phrase in ' '.join(README.read_text(encoding='utf-8').split())


@pytest.mark.parametrize('phrase', [
    # what opencode looks for, and the policy's two fields
    'looks for `rg.exe` on PATH, then in `<cache>/opencode/bin/rg.exe`',
    '`ripgrep_sha256`',
    # setup copies, never downloads, and lists it as left when none is found
    'from opencode\'s own cache (`~/.cache/opencode/bin/rg.exe`, only read), else from PATH by absolute entries',
    'downloads nothing',
    # the start's checks and the one line without it
    'A start refuses a copy whose SHA-256 is not the recorded one',
    'ahead of the system folders',
    'removes an `rg` left in the home\'s own cache',
    "opencode's grep and glob will not work",
    # the planted-below case, as measured with ripgrep working
    'Measured with 2.2.5 and the policy\'s ripgrep on the session\'s PATH',
    'ran none of the plants',
])
def test_the_readme_states_how_the_launcher_gives_opencode_s_search_its_ripgrep(phrase):
    assert phrase in ' '.join(README.read_text(encoding='utf-8').split())


def test_the_readme_no_longer_says_a_home_with_ripgrep_was_not_measured():
    text = ' '.join(README.read_text(encoding='utf-8').split())
    assert 'a home with ripgrep on PATH was not measured' not in text


@pytest.mark.parametrize('phrase', [
    # the home's writes and removals: one check from the home to the file, a hard link replaced
    'one check of each part of the path from the home to the file',
    'a hard link left at its name is replaced',
    # setup's ripgrep: a pinned cache copy, a real executable from PATH whose version says ripgrep
    'only when its SHA-256 is the one `pins.toml` pins',
    'measured on the file opencode extracted, not published by ripgrep',
    'not a `.cmd`, a `.bat` or a shortcut',
    "the first line of the copy's `--version` must start with `ripgrep `",
    # status judges the copy as a start does
    "`toolframe status` judges the copy by the start's own check",
    # what a hand-edited policy loses
    "A hand-edited policy that names another copy loses what setup's dedicated folder gives",
    # writes in the home by other programs
    'a link the session leaves deeper in the home is not looked for there',
])
def test_the_readme_states_the_home_writes_and_the_ripgrep_copy_s_checks(phrase):
    assert phrase in ' '.join(README.read_text(encoding='utf-8').split())
