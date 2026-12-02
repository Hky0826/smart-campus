"""Unit tests for CSV formula-injection neutralization and compliance export helpers."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = REPO_ROOT / "cloud" / "dashboard" / "backend"
CLOUD_DIR = REPO_ROOT / "cloud"
for p in (str(BACKEND_DIR), str(CLOUD_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.routers.infrastructure import _csv_cell  # noqa: E402


def test_csv_cell_neutralizes_spreadsheet_formulas() -> None:
    assert _csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert _csv_cell("+1+1") == "'+1+1"
    assert _csv_cell("-2+3") == "'-2+3"
    assert _csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert _csv_cell("\t=1+1") == "'\t=1+1"
    assert _csv_cell("normal@example.edu") == "normal@example.edu"
    assert _csv_cell(None) == ""
    assert _csv_cell(42) == "42"
