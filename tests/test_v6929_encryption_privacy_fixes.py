# -*- coding: utf-8 -*-
"""v6.9.29 修复验证：

1. reset_password_with_recovery_key 故障安全状态机：
   - 跨进程排他锁（<key_file>.lock）与真实锁占用互斥；
   - 派生数据 / v2 sealed 向量前置 fail-closed（写 tmp 与 rekey 之前拒绝）；
   - copy2 / os.replace 失败回滚成功清理 tmp、回滚失败保留 tmp 且不产生死局；
   - rekey 后 os.replace 成功但 escrow 更新失败：不回滚库，如实报错；
2. privacy.py B-9 数字边界正则（中文紧贴不漏检、长数字串不误报、scan 不改库）；
3. privacy.py B-7 TOTP 内存退化路径告警（明文库 / encrypt 异常均告警且不泄露 secret）。
"""

import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from mindforge.core import encryption as enc_mod
from mindforge.core.encryption import (
    EncryptionEngine,
    EncryptedBlob,
    SecurityError,
    _set_global_engine,
    create_key_escrow,
    init_engine,
    recover_key_from_escrow,
    reset_password_with_recovery_key,
)
from mindforge.core.filelock import exclusive_file_lock as real_exclusive_file_lock
from mindforge.core.mindforge import MindForge
from mindforge.core.storage import StorageEngine
from mindforge.core.types import MemoryConfig, PrivacyLevel
from mindforge.modules.privacy import PrivacyEngine

OLD_PW = "OldPassword-2026!"
NEW_PW = "NewPassword-2027!"


@pytest.fixture
def reset_env(tmp_path):
    """构建干净的加密库 + key_file + escrow 环境，返回路径与测试句柄。"""
    db = tmp_path / "memory.db"
    key_file = tmp_path / ".key"
    escrow = tmp_path / "vault.mfescrow"
    tmp_key = Path(str(key_file) + ".rekey-tmp")

    engine = init_engine(OLD_PW, str(key_file))
    rk = create_key_escrow(engine, str(key_file), str(escrow))
    st = StorageEngine(db_path=str(db), encryption=engine, encrypted=True)
    content = "活跃机密内容 Alpha-101"
    mid = st.add_memory(content, category="work").id
    st.close()
    _set_global_engine(None)

    yield {
        "db": str(db),
        "key_file": str(key_file),
        "escrow": str(escrow),
        "tmp_key": tmp_key,
        "rk": rk,
        "mid": mid,
        "content": content,
        "old_engine": engine,
    }
    _set_global_engine(None)


def _reset(env):
    return reset_password_with_recovery_key(
        env["db"], env["key_file"], env["escrow"], env["rk"], NEW_PW
    )


def _open_text_with_password(env, password: str) -> str:
    eng = init_engine(password, env["key_file"])
    st = StorageEngine(db_path=env["db"], encryption=eng, encrypted=True)
    try:
        entry = st.get_memory(env["mid"])
        assert entry is not None
        text = entry.content if entry.content else st._plaintext_for_index(entry)
        return text
    finally:
        st.close()
        _set_global_engine(None)


def _raw_first_blob(env) -> EncryptedBlob:
    conn = sqlite3.connect(env["db"])
    try:
        row = conn.execute(
            "SELECT ciphertext, nonce, salt FROM memories "
            "WHERE ciphertext IS NOT NULL LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return EncryptedBlob(ciphertext=row[0], nonce=row[1], salt=row[2])


# ---------------------------------------------------------------------------
# 1. 锁与派生/sealed 前置 fail-closed
# ---------------------------------------------------------------------------

def test_reset_holds_key_file_lock_and_succeeds(reset_env, monkeypatch):
    env = reset_env
    seen_paths = []

    def spy_lock(path, timeout=60.0):
        seen_paths.append(Path(path))
        return real_exclusive_file_lock(path, timeout=timeout)

    monkeypatch.setattr("mindforge.core.filelock.exclusive_file_lock", spy_lock)
    res = _reset(env)
    assert res["success"] is True
    assert res["escrow_updated"] is True
    assert set(res.keys()) == {
        "success", "rekeyed_count", "key_file", "escrow_path", "escrow_updated"
    }
    assert Path(str(env["key_file"]) + ".lock") in seen_paths
    assert not env["tmp_key"].exists()
    assert _open_text_with_password(env, NEW_PW) == env["content"]


def test_reset_mutex_blocks_when_lock_held_and_short_timeout(reset_env, monkeypatch):
    env = reset_env
    lock_path = Path(str(env["key_file"]) + ".lock")
    key_before = Path(env["key_file"]).read_bytes()

    def short_lock(path, timeout=60.0):
        return real_exclusive_file_lock(path, timeout=0.2)

    with real_exclusive_file_lock(lock_path):
        monkeypatch.setattr("mindforge.core.filelock.exclusive_file_lock", short_lock)
        with pytest.raises(TimeoutError):
            _reset(env)

    assert Path(env["key_file"]).read_bytes() == key_before
    assert not env["tmp_key"].exists()
    assert _open_text_with_password(env, OLD_PW) == env["content"]


def test_encrypt_derived_meta_blocks_before_tmp_or_rekey(reset_env, monkeypatch):
    env = reset_env
    conn = sqlite3.connect(env["db"])
    try:
        conn.execute(
            "INSERT OR REPLACE INTO mindforge_meta (key, value) "
            "VALUES ('encrypt_derived', '1')"
        )
        conn.commit()
    finally:
        conn.close()

    key_before = Path(env["key_file"]).read_bytes()
    escrow_before = Path(env["escrow"]).read_bytes()

    write_calls = []
    rekey_calls = []
    monkeypatch.setattr(
        enc_mod, "_write_key_file",
        lambda *a, **kw: write_calls.append((a, kw)),
    )
    monkeypatch.setattr(
        StorageEngine, "rekey_memories",
        lambda self, *a, **kw: rekey_calls.append((a, kw)),
    )

    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert "派生" in msg and "encrypt_derived" in msg
    assert "重置被拒绝" in msg
    assert write_calls == []
    assert rekey_calls == []
    assert not env["tmp_key"].exists()
    assert Path(env["key_file"]).read_bytes() == key_before
    assert Path(env["escrow"]).read_bytes() == escrow_before
    assert _open_text_with_password(env, OLD_PW) == env["content"]


def test_sealed_embeddings_present_blocks_before_tmp_or_rekey(reset_env, monkeypatch):
    env = reset_env
    key_before = Path(env["key_file"]).read_bytes()
    escrow_before = Path(env["escrow"]).read_bytes()

    monkeypatch.setattr(StorageEngine, "_count_sealed_embeddings", lambda self: 2)
    monkeypatch.setattr(
        enc_mod, "_write_key_file",
        lambda *a, **kw: pytest.fail("_write_key_file must not run"),
    )
    monkeypatch.setattr(
        StorageEngine, "rekey_memories",
        lambda self, *a, **kw: pytest.fail("rekey_memories must not run"),
    )

    with pytest.raises(SecurityError) as exc_info:
        _reset(env)
    assert "派生" in str(exc_info.value) and "重置被拒绝" in str(exc_info.value)
    assert not env["tmp_key"].exists()
    assert Path(env["key_file"]).read_bytes() == key_before
    assert Path(env["escrow"]).read_bytes() == escrow_before
    assert _open_text_with_password(env, OLD_PW) == env["content"]


def test_derived_state_check_exception_fails_closed(reset_env, monkeypatch):
    env = reset_env

    def boom(self):
        raise RuntimeError("sqlite lock contention")

    monkeypatch.setattr(StorageEngine, "_get_encrypt_derived_meta", boom)
    monkeypatch.setattr(
        StorageEngine, "rekey_memories",
        lambda self, *a, **kw: pytest.fail("rekey_memories must not run"),
    )

    with pytest.raises(SecurityError) as exc_info:
        _reset(env)
    assert "无法确认" in str(exc_info.value)
    assert not env["tmp_key"].exists()
    assert _open_text_with_password(env, OLD_PW) == env["content"]


# ---------------------------------------------------------------------------
# 2. rekey 后 copy2 / replace / escrow 失败状态机
# ---------------------------------------------------------------------------

def test_copy2_failure_rollback_success_cleans_tmp_and_old_pw_works(reset_env, monkeypatch):
    env = reset_env
    key_before = Path(env["key_file"]).read_bytes()

    def fail_copy2(src, dst):
        raise OSError("simulated backup disk failure")

    monkeypatch.setattr(shutil, "copy2", fail_copy2)
    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert "已回滚到原密钥" in msg
    assert "回滚失败" not in msg
    assert not env["tmp_key"].exists()
    assert Path(env["key_file"]).read_bytes() == key_before
    assert _open_text_with_password(env, OLD_PW) == env["content"]
    # 旧 DEK 仍能解开库内密文（确认库确实回滚到了旧 DEK）
    blob = _raw_first_blob(env)
    assert env["old_engine"].decrypt(blob)


def test_copy2_failure_rollback_failure_keeps_tmp_and_new_pw_rescues(reset_env, monkeypatch):
    env = reset_env
    key_before = Path(env["key_file"]).read_bytes()
    real_rekey = StorageEngine.rekey_memories
    calls = {"n": 0}

    def rekey_fail_on_rollback(self, old_engine, new_engine):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_rekey(self, old_engine, new_engine)
        raise RuntimeError("simulated reverse rekey failure")

    def fail_copy2(src, dst):
        raise OSError("simulated backup disk failure")

    monkeypatch.setattr(StorageEngine, "rekey_memories", rekey_fail_on_rollback)
    monkeypatch.setattr(shutil, "copy2", fail_copy2)

    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert "数据库密钥回滚失败" in msg
    assert str(env["tmp_key"]) in msg
    assert "请勿删除该文件" in msg and "新口令配合恢复" in msg
    # 铁律：tmp 必须保留，正式 key 文件未被替换
    assert env["tmp_key"].is_file()
    assert Path(env["key_file"]).read_bytes() == key_before
    # 库当前已是新 DEK（反向回滚失败），旧 DEK 解不开库内密文
    with pytest.raises(SecurityError):
        env["old_engine"].decrypt(_raw_first_blob(env))

    # 救援路径：init_with_password(新口令) 触发 _maybe_recover_rekey 提升 tmp 并打开库
    _set_global_engine(None)
    mf = MindForge(config=MemoryConfig(
        db_path=env["db"], key_file=env["key_file"], encrypted=True
    ))
    try:
        mf.init_with_password(NEW_PW)
        assert not env["tmp_key"].exists()
        got = mf.get(env["mid"])
        assert got is not None
        assert got.content == env["content"]
    finally:
        mf.close()
        _set_global_engine(None)


def test_os_replace_failure_and_rollback_failure_keeps_tmp(reset_env, monkeypatch):
    env = reset_env
    real_replace = os.replace
    real_rekey = StorageEngine.rekey_memories
    calls = {"n": 0}
    key_target = os.path.normcase(str(Path(env["key_file"]).resolve()))
    key_before = Path(env["key_file"]).read_bytes()

    def flaky_replace(src, dst):
        if os.path.normcase(str(Path(dst).resolve())) == key_target:
            raise OSError("simulated atomic replace failure")
        return real_replace(src, dst)

    def rekey_fail_on_rollback(self, old_engine, new_engine):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_rekey(self, old_engine, new_engine)
        raise RuntimeError("simulated reverse rekey failure")

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(StorageEngine, "rekey_memories", rekey_fail_on_rollback)

    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert "数据库密钥回滚失败" in msg
    assert str(env["tmp_key"]) in msg
    assert "新口令" in msg and "恢复" in msg
    assert env["tmp_key"].is_file()
    assert Path(env["key_file"]).read_bytes() == key_before


def test_initial_rekey_exception_keeps_tmp_with_recovery_guidance(reset_env, monkeypatch):
    env = reset_env

    def boom(self, old_engine, new_engine):
        raise RuntimeError("simulated commit-time failure")

    monkeypatch.setattr(StorageEngine, "rekey_memories", boom)
    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert env["tmp_key"].is_file()
    assert str(env["tmp_key"]) in msg
    assert "请勿删除该文件" in msg and "新口令" in msg


def test_escrow_failure_after_replace_switches_db_and_key_file(reset_env, monkeypatch):
    env = reset_env
    escrow_before = Path(env["escrow"]).read_bytes()

    def fail_escrow(*a, **kw):
        raise SecurityError("simulated escrow write failure")

    monkeypatch.setattr(enc_mod, "create_key_escrow", fail_escrow)
    with pytest.raises(SecurityError) as exc_info:
        _reset(env)

    msg = str(exc_info.value)
    assert "数据库与密钥文件已切换到新口令" in msg
    assert "恢复托管文件更新失败" in msg
    assert "key-recovery create" in msg
    assert "数据库未切换密钥" not in msg
    assert "已回滚" not in msg
    assert "未做任何修改" not in msg

    # tmp 已被 move 走，不残留；库与 key 文件已是新口令可登录解密
    assert not env["tmp_key"].exists()
    assert Path(env["key_file"] + ".bak").exists()
    with pytest.raises(SecurityError):
        init_engine(OLD_PW, env["key_file"])
    _set_global_engine(None)
    assert _open_text_with_password(env, NEW_PW) == env["content"]

    # escrow 未被半更新：仍恢复旧 DEK
    assert recover_key_from_escrow(env["escrow"], env["rk"]) == env["old_engine"]._key
    assert Path(env["escrow"]).read_bytes() == escrow_before


# ---------------------------------------------------------------------------
# 3. privacy.py B-9 正则边界与 scan 纯函数语义
# ---------------------------------------------------------------------------

@pytest.fixture
def plain_storage(tmp_path):
    st = StorageEngine(db_path=str(tmp_path / "plain.db"), encrypted=False)
    yield st
    st.close()


def test_scan_digit_boundaries_and_chinese_adjacency(plain_storage):
    pe = PrivacyEngine(plain_storage)

    # 紧贴中文手机号必须命中（\b 会漏检，因为汉字属于 \w）
    r1 = pe.scan("电话13812345678")
    assert "phone" in r1.detected_types

    # 18 位订单/证件数字串内嵌不得误报 11 位手机号
    r2 = pe.scan("订单202612250012345678")
    assert "phone" not in r2.detected_types

    # 20 位连续数字不得内嵌误报 16-19 位银行卡，也不得误报手机号
    r3 = pe.scan("长度20位12345678901234567890")
    assert "bank_card" not in r3.detected_types
    assert "phone" not in r3.detected_types

    # 独立 11 位手机号正常命中
    r4 = pe.scan("联系手机号 13900001111 即可")
    assert "phone" in r4.detected_types

    # 独立银行卡正常命中（不加 Luhn，长度边界匹配）
    r5 = pe.scan("卡号622202123456789012")
    assert "bank_card" in r5.detected_types


def test_scan_does_not_write_db_or_change_entry_privacy(plain_storage):
    text = "电话13812345678 卡号622202123456789012"
    entry = plain_storage.add_memory(text, privacy=PrivacyLevel.PUBLIC)
    pe = PrivacyEngine(plain_storage)

    def snapshot():
        conn = plain_storage._get_conn()
        cnt = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        row = conn.execute(
            "SELECT privacy FROM memories WHERE id = ?", (entry.id,)
        ).fetchone()
        return cnt, row

    before = snapshot()
    res = pe.scan(text)
    after = snapshot()

    assert res.is_sensitive is True
    assert res.suggested_privacy != PrivacyLevel.PUBLIC  # 只是建议
    assert before == after
    fetched = plain_storage.get_memory(entry.id)
    assert fetched is not None
    assert fetched.privacy == entry.privacy == PrivacyLevel.PUBLIC


# ---------------------------------------------------------------------------
# 4. privacy.py B-7 TOTP 内存退化路径告警且不泄露 secret
# ---------------------------------------------------------------------------

def test_totp_plaintext_db_warns_and_memory_verify_works(plain_storage, caplog):
    pe = PrivacyEngine(plain_storage)
    with caplog.at_level(logging.WARNING):
        secret = pe.register_totp_secret("alice")

    assert secret is not None
    warns = [
        r.getMessage() for r in caplog.records
        if r.levelno == logging.WARNING and "TOTP secret 未持久化" in r.getMessage()
    ]
    assert warns, "明文库注册 TOTP 必须打出未持久化 warning"
    assert any("重启" in w and "内存" in w for w in warns)
    assert secret not in caplog.text

    # 未写入 totp_secrets 持久化表
    row = plain_storage._get_conn().execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='totp_secrets'"
    ).fetchone()
    if row[0]:
        cnt = plain_storage._get_conn().execute("SELECT COUNT(*) FROM totp_secrets").fetchone()[0]
        assert cnt == 0

    code = PrivacyEngine._totp_value(secret, time.time())
    assert pe.verify_totp_code("alice", code) is True


def test_totp_encrypt_failure_warns_and_falls_back_without_leaking(tmp_path, caplog, monkeypatch):
    db = str(tmp_path / "enc.db")
    eng = EncryptionEngine(key=os.urandom(32))
    st = StorageEngine(db_path=db, encryption=eng, encrypted=True)
    try:
        pe = PrivacyEngine(st)

        def broken_encrypt(plaintext):
            raise RuntimeError("simulated encrypt engine failure")

        monkeypatch.setattr(st.encryption, "encrypt", broken_encrypt)
        with caplog.at_level(logging.WARNING):
            secret = pe.register_totp_secret("bob")

        assert secret is not None
        warns = [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.WARNING and "TOTP secret 未持久化" in r.getMessage()
        ]
        assert warns, "encrypt 异常退化内存时必须打 warning"
        assert any("encrypt" in w and "重启" in w for w in warns)
        assert secret not in caplog.text

        # 退化后内存态仍能正常验证 TOTP 码
        code = PrivacyEngine._totp_value(secret, time.time())
        assert pe.verify_totp_code("bob", code) is True
    finally:
        st.close()
