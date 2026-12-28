"""7.0 主线早期契约：MemoryConfig 弃用第 2 步（政策 §2.2）。

第 2 步只要求「显式传入非默认值时发 DeprecationWarning」，字段与默认值在
7.0.0 前保留；第 3 步（删除 + kw_only + 未知键宽容忽略）在 7.0.0 才允许。
"""
import warnings
from dataclasses import asdict

import pytest

from mindforge.core.types import (
    DEPRECATED_MEMORY_CONFIG_FIELDS,
    Importance,
    MemoryConfig,
    MemoryLayer,
    PrivacyLevel,
)

NON_DEFAULT_SAMPLES = {
    "auto_consolidate": False,
    "consolidate_interval_hours": 12,
    "forget_curve_enabled": False,
    "vector_dim": 512,
    "max_short_term_items": 7,
    "sensory_buffer_size": 3,
    "sensory_retention_seconds": 60,
    "webhooks": ["https://example.invalid/hook"],
    "webhook_secret": "s3cr3t",
    "event_bus_enabled": False,
}


def _deprecations(func, *args, **kwargs):
    with warnings.catch_warnings(record=True) as wlist:
        warnings.simplefilter("always")
        result = func(*args, **kwargs)
    return result, [w for w in wlist if issubclass(w.category, DeprecationWarning)]


class TestMemoryConfigDeprecationStep2:
    def test_all_ten_fields_covered_and_defaults_documented(self):
        assert set(DEPRECATED_MEMORY_CONFIG_FIELDS) == set(NON_DEFAULT_SAMPLES)
        assert len(DEPRECATED_MEMORY_CONFIG_FIELDS) == 10
        # 字段定义在 7.0.0 前不得提前删除
        from dataclasses import fields
        field_names = {f.name for f in fields(MemoryConfig)}
        assert set(DEPRECATED_MEMORY_CONFIG_FIELDS) <= field_names

    def test_each_nondefault_explicit_value_warns(self):
        for name, val in NON_DEFAULT_SAMPLES.items():
            cfg, deps = _deprecations(MemoryConfig, **{name: val})
            assert len(deps) == 1, f"{name} 未产生唯一 DeprecationWarning"
            assert name in str(deps[0].message)
            assert getattr(cfg, name) == val, f"{name} 在 7.0.0 前行为不应改变"

    def test_default_instantiation_is_silent(self):
        _, deps = _deprecations(MemoryConfig, db_path="/tmp/x/y.db")
        assert not deps
        _, deps2 = _deprecations(MemoryConfig)
        assert not deps2

    def test_explicit_default_value_does_not_warn(self):
        cfg, deps = _deprecations(MemoryConfig, auto_consolidate=True,
                                 vector_dim=384, webhooks=None)
        assert not deps
        assert cfg.auto_consolidate is True and cfg.vector_dim == 384

    def test_positional_and_key_file_anchor_behaviour_preserved(self):
        # db_path, key_file, encrypted, default_privacy, default_importance,
        # default_layer, auto_consolidate（第 7 个位置参数）
        cfg, deps = _deprecations(
            MemoryConfig, "/tmp/z/m.db", None, False,
            PrivacyLevel.PUBLIC, Importance.HIGH, MemoryLayer.LONG_TERM, False)
        assert cfg.default_layer == MemoryLayer.LONG_TERM
        assert cfg.auto_consolidate is False
        assert cfg.key_file == "/tmp/z/.key"
        assert cfg.key_file_explicit is False
        assert len(deps) == 1

    def test_duplicate_unexpected_and_excess_positional_raise_typeerror(self):
        with pytest.raises(TypeError):
            MemoryConfig({"db_path": "x"}, db_path="y")
        with pytest.raises(TypeError):
            MemoryConfig(unknown_knob=1)
        with pytest.raises(TypeError):
            MemoryConfig(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
                         17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30)

    def test_asdict_and_repr_still_work(self):
        cfg = MemoryConfig()
        d = asdict(cfg)
        assert d["auto_consolidate"] is True
        assert "MemoryConfig(" in repr(cfg)
