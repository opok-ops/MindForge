"""时间参数非有限浮点（NaN / ±Inf）核心契约测试（防 SQLite NULL 静默损坏）。"""
import math

import pytest

from mindforge import MindForge
from mindforge.core.mindforge import _coerce_time


BAD_TIMES = [float("nan"), float("inf"), float("-inf")]


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(db_path=str(tmp_path / "finite.db"), encrypted=False)
    try:
        yield m
    finally:
        m.close()


def test_coerce_time_rejects_non_finite():
    for bad in BAD_TIMES:
        with pytest.raises(ValueError, match="有限"):
            _coerce_time(bad, "valid_from")
    # 正常值与 None/空串 0.0 语义保持不变
    assert _coerce_time(None, "valid_from") == 0.0
    assert _coerce_time("", "valid_from") == 0.0
    assert _coerce_time(0, "valid_from") == 0.0
    assert _coerce_time("2027-01-01T00:00:00Z", "valid_from") > 0


def test_add_expires_and_valid_window_reject_non_finite_without_writing(mf):
    before = len(mf.list(limit=100))
    for field in ("expires_at", "valid_from", "valid_to"):
        for bad in BAD_TIMES:
            with pytest.raises(ValueError, match="有限"):
                mf.add(f"bad-{field}", **{field: bad})
    assert len(mf.list(limit=100)) == before


def test_update_preserves_existing_window_on_non_finite(mf):
    e = mf.add("事实A", valid_from=100.0, valid_to=200.0)
    for field in ("valid_from", "valid_to"):
        for bad in BAD_TIMES:
            with pytest.raises(ValueError, match="有限"):
                mf.update(e.id, **{field: bad})
            got = mf.get(e.id)
            assert got.valid_from == 100.0 and got.valid_to == 200.0


def test_supersede_rejects_non_finite_valid_from(mf):
    e = mf.add("旧事实", valid_from=50.0)
    for bad in BAD_TIMES:
        with pytest.raises(ValueError, match="有限"):
            mf.supersede(e.id, "新事实", valid_from=bad)
    got = mf.get(e.id)
    assert got is not None and got.valid_from == 50.0


def test_valid_at_rejects_non_finite_timestamp_and_normal_query_unaffected(mf):
    e = mf.add("有效事实", valid_from=10.0, valid_to=100.0)
    for bad in BAD_TIMES:
        with pytest.raises(ValueError, match="有限"):
            mf.valid_at(timestamp=bad)
        # 存储层直接调用同样拦截
        with pytest.raises(ValueError, match="有限"):
            mf._storage.valid_at(timestamp=bad)
    hits = mf.valid_at(timestamp=50.0)
    assert any(h.id == e.id for h in hits)
    assert math.isfinite(mf.get(e.id).valid_from)
