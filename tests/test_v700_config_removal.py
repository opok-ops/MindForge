"""7.0.0 契约：MemoryConfig 弃用政策 §2.2 第 3 步（字段移除 + kw_only + 旧配置宽容恢复）。"""
import json
import logging
import zipfile
from dataclasses import asdict, fields
from pathlib import Path

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.types import (
    REMOVED_MEMORY_CONFIG_FIELDS,
    MemoryConfig,
    MemoryLayer,
    PrivacyLevel,
)

LEGACY_VALUES = {
    "auto_consolidate": False,
    "consolidate_interval_hours": 12,
    "forget_curve_enabled": False,
    "vector_dim": 512,
    "max_short_term_items": 7,
    "sensory_buffer_size": 3,
    "sensory_retention_seconds": 60,
    "webhooks": [{"url": "https://example.invalid/hook"}],
    "webhook_secret": "s3cr3t",
    "event_bus_enabled": False,
}


class TestMemoryConfigRemovalStep3:
    def test_all_ten_fields_removed(self):
        assert len(REMOVED_MEMORY_CONFIG_FIELDS) == 10
        field_names = {f.name for f in fields(MemoryConfig)}
        assert not (field_names & set(REMOVED_MEMORY_CONFIG_FIELDS))
        cfg = MemoryConfig()
        for name in REMOVED_MEMORY_CONFIG_FIELDS:
            assert not hasattr(cfg, name)
        assert not (set(asdict(cfg)) & set(REMOVED_MEMORY_CONFIG_FIELDS))

    def test_kw_only_positional_arguments_rejected(self):
        with pytest.raises(TypeError):
            MemoryConfig("/tmp/x/m.db")
        with pytest.raises(TypeError):
            MemoryConfig("/tmp/x/m.db", None, False)

    def test_direct_removed_kwargs_raise_typeerror(self):
        for name, val in LEGACY_VALUES.items():
            with pytest.raises(TypeError):
                MemoryConfig(**{name: val})
        with pytest.raises(TypeError):
            MemoryConfig(unknown_knob=1)

    def test_kw_only_valid_construction_and_key_anchor_preserved(self, tmp_path):
        db_file = tmp_path / "z" / "m.db"
        cfg = MemoryConfig(
            db_path=str(db_file), encrypted=False,
            default_privacy=PrivacyLevel.PUBLIC,
            default_layer=MemoryLayer.LONG_TERM,
        )
        assert Path(cfg.key_file) == db_file.parent / ".key"
        assert cfg.key_file_explicit is False
        assert cfg.default_layer == MemoryLayer.LONG_TERM

    def test_from_dict_ignores_removed_and_unknown_with_warning(self, caplog):
        payload = {
            "db_path": "/tmp/cfg/a.db", "encrypted": False,
            **LEGACY_VALUES, "future_knob_9x": 123,
        }
        with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
            cfg = MemoryConfig.from_dict(payload)
        assert cfg.db_path == "/tmp/cfg/a.db"
        assert cfg.encrypted is False
        assert "auto_consolidate" in caplog.text
        assert "future_knob_9x" in caplog.text
        assert "removed in 7.0.0" in caplog.text

    def test_from_dict_empty_and_clean_inputs(self, caplog):
        with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
            assert MemoryConfig.from_dict(None) == MemoryConfig()
            assert MemoryConfig.from_dict({}) == MemoryConfig()
            assert MemoryConfig.from_dict({"encrypted": False}).encrypted is False
        assert caplog.text == ""

    def test_mindforge_kwargs_legacy_6_9_config_recovers(self, tmp_path, caplog):
        db = tmp_path / "legacy.db"
        kwargs = {
            "db_path": str(db), "encrypted": False, "auto_load_plugins": False,
            **LEGACY_VALUES,
        }
        with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
            mf = MindForge(**kwargs)
        try:
            assert mf.config.db_path == str(db)
            mf.add("6.9 legacy config compatibility check", category="fact")
        finally:
            mf.close()
        assert "auto_consolidate" in caplog.text
        assert db.exists()

    def test_from_config_legacy_json_recovers(self, tmp_path):
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({
            "db_path": str(tmp_path / "from_cfg.db"), "encrypted": False,
            "default_layer": "short_term", **LEGACY_VALUES,
        }), encoding="utf-8")
        mf = MindForge.from_config(str(cfg_path))
        try:
            assert mf.config.encrypted is False
            assert mf.config.default_layer == MemoryLayer.SHORT_TERM
        finally:
            mf.close()

    def test_backup_zip_with_legacy_config_json_restores(self, tmp_path):
        src_db = tmp_path / "src.db"
        mf = MindForge(db_path=str(src_db), encrypted=False, auto_load_plugins=False)
        try:
            mf.add("legacy backup payload", category="fact")
            zip_path = tmp_path / "legacy_backup.zip"
            mf.backup(str(zip_path), include_key=False)
        finally:
            mf.close()

        # 在 ZIP 内把 config.json 改写为 6.9.x 风格（含全部 10 个已删字段）
        with zipfile.ZipFile(zip_path, "r") as zin:
            items = {n: zin.read(n) for n in zin.namelist()}
        cfg = json.loads(items["config.json"])
        cfg.update(LEGACY_VALUES)
        items["config.json"] = json.dumps(cfg).encode("utf-8")
        with zipfile.ZipFile(zip_path, "w") as zout:
            for name, data in items.items():
                zout.writestr(name, data)

        dst_db = tmp_path / "restored.db"
        info = MindForge.restore_backup(str(zip_path), str(dst_db))
        assert info["memory_count"] >= 1
        assert dst_db.exists()
        restored = MindForge(db_path=str(dst_db), encrypted=False, auto_load_plugins=False)
        try:
            hits = restored.search("legacy backup payload")
            assert hits
        finally:
            restored.close()
