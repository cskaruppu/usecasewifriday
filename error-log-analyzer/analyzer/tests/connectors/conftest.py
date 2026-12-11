"""Shared helpers for connector tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from error_log_analyzer.models import LogQuery

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)
T1 = T0 + timedelta(hours=1)
SECRET = "s3cr3t-T0KEN-value"


def make_query(**kw) -> LogQuery:
    kw.setdefault("start", T0)
    kw.setdefault("end", T1)
    return LogQuery(**kw)


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES
