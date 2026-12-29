"""7.0.2 PATCH 契约：from_dict 对敏感配置键近似拼写给出非破坏提示。"""
import logging
from pathlib import Path

from mindforge.core.types import MemoryConfig


def test_near_miss_encrypted_warns_with_effective_default(caplog):
    with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
        cfg = MemoryConfig.from_dict({"encryptd": False})
    assert cfg.encrypted is True
    assert "looks like 'encrypted'" in caplog.text
    assert "encrypted=True" in caplog.text


def test_near_miss_key_file_warns_and_keeps_ignored_fallback(caplog):
    with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
        cfg = MemoryConfig.from_dict({"db_path": "/tmp/mf702/x.db", "key_fil": "/tmp/other.key"})
    assert cfg.key_file == str(Path("/tmp/mf702") / ".key")
    assert cfg.key_file_explicit is False
    assert "looks like 'key_file'" in caplog.text


def test_unrelated_unknown_key_has_no_near_miss_hint(caplog):
    with caplog.at_level(logging.WARNING, logger="mindforge.core.types"):
        cfg = MemoryConfig.from_dict({"future_knob_9x": 1})
    assert cfg.encrypted is True
    assert "ignoring 1 unknown/removed config key(s)" in caplog.text
    assert "looks like" not in caplog.text
