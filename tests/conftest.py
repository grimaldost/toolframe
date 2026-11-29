"""Fixtures shared by the suite."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def records_root(tmp_path: Path) -> Path:
    root = tmp_path / 'records'
    (root / 'pr01').mkdir(parents=True)
    return root
