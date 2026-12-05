"""The case-3 rows, columns and forms a refusal record may carry: rows 1 to 8 with the six columns of the
spawn-failure table of the venv exec and `uv run` forms, rows 9 to 13 with the four columns of the resident form."""

from __future__ import annotations

import pytest

from probes import record
from tests.helpers import HEAD, refusal_record


def case_three(root, **changes) -> dict:
    data = refusal_record(root, probe_id='p8-table-claude-x-Bash-main-case3-row9', case=3, row=9,
                          column='cc-frame-res', control=False, outcome='setting',
                          reason='failed; blocking because onFailure is "block"', exit_code=None,
                          resolved_pip_path='n/a', form='resident')
    data.update(changes)
    return data


def errors(root, data) -> list[str]:
    return record.validate(data, records_root=root, pinned_head=HEAD)


@pytest.mark.parametrize('row', [9, 10, 11, 12, 13])
@pytest.mark.parametrize('column', ['cc-frame-res', 'cc-bridge-res', 'oc-frame-res', 'oc-bridge-res'])
def test_rows_nine_to_thirteen_pair_with_the_resident_columns(records_root, row, column):
    assert errors(records_root, case_three(records_root, row=row, column=column)) == []


@pytest.mark.parametrize('column', record.COLUMNS)
def test_a_resident_row_with_a_column_of_the_first_table_is_refused(records_root, column):
    found = errors(records_root, case_three(records_root, row=10, column=column, form='venv-exec'))
    assert any(e.startswith('column:') for e in found), found


@pytest.mark.parametrize('column', record.RESIDENT_COLUMNS)
def test_a_first_table_row_with_a_resident_column_is_refused(records_root, column):
    found = errors(records_root, case_three(records_root, row=5, column=column))
    assert any(e.startswith('column:') for e in found), found


@pytest.mark.parametrize('row', [0, 14, -1, True, '9'])
def test_a_row_outside_one_to_thirteen_is_refused(records_root, row):
    found = errors(records_root, case_three(records_root, row=row))
    assert any(e.startswith('row:') for e in found), found


def test_rows_one_to_eight_keep_validating_with_the_six_columns(records_root):
    data = case_three(records_root, row=5, column='cc-frame-venv', form='venv-exec')
    assert errors(records_root, data) == []
    baseline = case_three(records_root, row=1, column='baseline', outcome='launch', exit_code=65)
    baseline.pop('form')
    baseline.pop('reason')
    assert errors(records_root, baseline) == []


@pytest.mark.parametrize('form', ['venv-exec', 'uv-run', 'resident'])
def test_each_form_of_the_tables_is_accepted(records_root, form):
    assert errors(records_root, case_three(records_root, form=form)) == []


@pytest.mark.parametrize('form', ['shell-git-bash', 'exec', '', None, 3])
def test_any_other_form_on_a_case_three_record_is_refused(records_root, form):
    found = errors(records_root, case_three(records_root, form=form))
    assert any(e.startswith('form:') for e in found), found


def test_the_column_sets_are_the_two_tables_in_order():
    assert record.COLUMNS == ('cc-frame-venv', 'cc-bridge-venv', 'cc-uv-run', 'oc-frame', 'oc-bridge', 'baseline')
    assert record.RESIDENT_COLUMNS == ('cc-frame-res', 'cc-bridge-res', 'oc-frame-res', 'oc-bridge-res')
    assert record.FORMS == ('venv-exec', 'uv-run', 'resident')
