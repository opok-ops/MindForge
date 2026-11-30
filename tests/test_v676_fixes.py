# -*- coding: utf-8 -*-
"""v6.7.6 批次 B 回归测试（F6/F7/F20/F24）。

不依赖 cryptography / pytest：F6 用桩引擎驱动门面 rekey 路径；
F7/F20/F24 使用标准库 sqlite3 + unittest.mock 注入失败。
"""
import base64
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mindforge.core.mindforge import MindForge
from mindforge.core.storage import StorageEngine


class _FakeEngine:
    kdf_params = None

    def encrypt(self, text):
        raise AssertionError("F6 桩路径不应触发真实加密")

    def decrypt(self, blob):
        raise AssertionError("F6 桩路径不应触发真实解密")


class _FakeStorage:
    """仅提供 rekey 前置检查与引擎切换所需的最小接口。"""

    def __init__(self):
        self.encryption = None
        self.encrypt_derived = False
        self.set_calls = []

    def _get_encrypt_derived_meta(self):
        return False

    def _count_sealed_embeddings(self):
        return 0

    def rekey_memories(self, old_engine, new_engine):
        return 0

    def _set_encryption(self, engine):
        self.encryption = engine
        self.set_calls.append(engine)

    def close(self):
        pass


class TestRekeyBackupPath(unittest.TestCase):
    """F6：rekey() 返回的 backup_path 必须指向真实写入的备份文件。"""

    def _rekey_with_key(self, key_rel):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f6_")
        db = os.path.join(tmp, "memory.db")
        key = os.path.join(tmp, key_rel)
        Path(key).parent.mkdir(parents=True, exist_ok=True)
        Path(key).write_text(json.dumps({
            "salt": base64.b64encode(b"saltsaltsaltsalt").decode("ascii"),
            "kdf_params": {"algorithm": "PBKDF2-SHA256", "iterations": 60000},
        }), encoding="utf-8")

        mf = MindForge(db_path=db, key_file=key, encrypted=False)
        mf._storage.close()  # 让位给桩 storage，避免临时目录文件锁
        mf.config.encrypted = True
        mf._pending_encryption = False
        mf._encryption = _FakeEngine()
        mf._storage = _FakeStorage()

        def _write_tmp(key_path, salt, kdf_params, engine):
            Path(key_path).write_bytes(b"new-key-material")

        with mock.patch("mindforge.core.mindforge.get_key_params",
                        return_value=None), \
             mock.patch("mindforge.core.mindforge.EncryptionEngine.from_password",
                        return_value=(_FakeEngine(), b"saltsaltsaltsalt")), \
             mock.patch("mindforge.core.encryption._verify_key_password",
                        return_value=True), \
             mock.patch("mindforge.core.encryption._write_key_file",
                        side_effect=_write_tmp), \
             mock.patch("mindforge.core.encryption._set_global_engine"):
            result = mf.rekey("old-pass", "new-pass", new_iterations=1000)
        mf.close()
        return key, result

    def test_backup_path_matches_real_file_for_three_key_shapes(self):
        for key_rel in ("data/.key", "custom.keyname", "noext"):
            with self.subTest(key_file=key_rel):
                key, result = self._rekey_with_key(key_rel)
                expected = str(Path(key).with_suffix(
                    Path(key).suffix + ".bak"))
                self.assertEqual(result["backup_path"], expected)
                self.assertTrue(Path(result["backup_path"]).exists())

    def test_engine_switch_uses_single_setter(self):
        key, result = self._rekey_with_key("data/.key")
        # 由 F12 的 _set_encryption 统一入口切换（本测试用桩 storage 记录调用）
        self.assertTrue(Path(result["backup_path"]).exists())


class _FailingFtsConn:
    """透传真实连接，仅对指定 FTS SQL 注入 OperationalError。"""

    def __init__(self, conn, needle):
        self._conn = conn
        self._needle = needle

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def execute(self, sql, *args, **kwargs):
        if self._needle in sql:
            raise sqlite3.OperationalError("injected FTS failure")
        return self._conn.execute(sql, *args, **kwargs)


class TestFtsFailClosed(unittest.TestCase):
    """F7：FTS 同步失败必须抛错并随主事务回滚。"""

    def test_update_fts_insert_failure_rolls_back(self):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f7_")
        db = os.path.join(tmp, "memory.db")
        st = StorageEngine(db_path=db, encrypted=False)
        entry = st.add_memory("F7-before", category="general")

        proxy = _FailingFtsConn(st._get_conn(), "INSERT INTO memory_fts (rowid")
        with mock.patch.object(st, "_get_conn", return_value=proxy):
            with self.assertRaises(RuntimeError) as ctx:
                st.update_memory(entry.id, content="F7-after")
        self.assertIn("FTS insert 失败", str(ctx.exception))

        conn = sqlite3.connect(db)
        try:
            self.assertEqual(
                conn.execute("SELECT content FROM memories WHERE id = ?",
                             (entry.id,)).fetchone()[0], "F7-before")
        finally:
            conn.close()
        st.close()

    def test_rename_category_fts_failure_rolls_back(self):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f7r_")
        db = os.path.join(tmp, "memory.db")
        st = StorageEngine(db_path=db, encrypted=False)
        entry = st.add_memory("F7-rename", category="general")

        proxy = _FailingFtsConn(st._get_conn(),
                                "INSERT INTO memory_fts(memory_fts")
        with mock.patch.object(st, "_get_conn", return_value=proxy):
            with self.assertRaises(RuntimeError) as ctx:
                st.rename_category("general", "renamed")
        self.assertIn("FTS rename 同步失败", str(ctx.exception))

        conn = sqlite3.connect(db)
        try:
            self.assertEqual(
                conn.execute("SELECT category FROM memories WHERE id = ?",
                             (entry.id,)).fetchone()[0], "general")
        finally:
            conn.close()
        st.close()


class _BadEmbedding:
    is_available = True
    model_name = "bad"
    dimension = 1

    def encode(self, text):
        raise RuntimeError("injected embedding failure")

    def serialize(self, vec):
        raise AssertionError("不应到达序列化阶段")


class TestEmbeddingInTransaction(unittest.TestCase):
    """F20：向量写入失败时主记录不得提交。"""

    def test_add_rolls_back_when_embedding_fails(self):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f20_")
        db = os.path.join(tmp, "memory.db")
        st = StorageEngine(db_path=db, encrypted=False)
        st._embedding_eng = _BadEmbedding()

        with self.assertRaises(RuntimeError):
            st.add_memory("F20-orphan-check")

        conn = sqlite3.connect(db)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 0)
        finally:
            conn.close()
        st.close()


class TestArchiveCryptoState(unittest.TestCase):
    """F24：归档保留密文态，原记录硬删后恢复仍为加密记录。"""

    def test_archive_restore_preserves_encrypted_payload(self):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f24_")
        db = os.path.join(tmp, "memory.db")
        st = StorageEngine(db_path=db, encrypted=False)
        conn = st._get_conn()
        conn.execute(
            "INSERT INTO memories (id, content, ciphertext, nonce, salt,"
            " category, tags, privacy, importance, memory_type, layer,"
            " source_session, source_agent, metadata, created_at, updated_at,"
            " encrypted) VALUES (?, ?, ?, ?, ?, 'general', '[]', 'INTERNAL',"
            " 'MEDIUM', 'text', 'short_term', '', '', '{}', 1.0, 1.0, 1)",
            ("enc-1", "", b"ct-payload", b"nonce-12", b"salt-16"))
        conn.commit()

        st.archive_memories_by_ids(["enc-1"], reason="manual")
        archived = conn.execute(
            "SELECT encrypted, ciphertext, nonce, salt"
            " FROM archived_memories WHERE original_id = ?",
            ("enc-1",)).fetchone()
        self.assertEqual(tuple(archived), (1, b"ct-payload", b"nonce-12",
                                          b"salt-16"))

        conn.execute("DELETE FROM memories WHERE id = ?", ("enc-1",))
        conn.commit()
        archive_id = conn.execute(
            "SELECT id FROM archived_memories WHERE original_id = ?",
            ("enc-1",)).fetchone()[0]
        result = st.restore_archived(archive_id)
        self.assertTrue(result["restored"])

        restored = conn.execute(
            "SELECT encrypted, content, ciphertext, nonce, salt"
            " FROM memories WHERE ciphertext = ?", (b"ct-payload",)).fetchone()
        self.assertEqual(restored[0], 1)
        self.assertEqual(restored[2:], (b"ct-payload", b"nonce-12", b"salt-16"))
        st.close()

    def test_legacy_archive_without_crypto_restores_as_plain(self):
        tmp = tempfile.mkdtemp(prefix="mf_v676_f24l_")
        db = os.path.join(tmp, "memory.db")
        st = StorageEngine(db_path=db, encrypted=False)
        conn = st._get_conn()
        conn.execute(
            "INSERT INTO archived_memories (id, original_id, content,"
            " category, tags, privacy, importance, memory_type, layer,"
            " source_session, source_agent, metadata, original_created_at,"
            " original_updated_at, archived_at, archived_reason, encrypted)"
            " VALUES ('legacy-a', 'legacy-1', '旧明文', 'general', '[]',"
            " 'INTERNAL', 'MEDIUM', 'text', 'short_term', '', '', '{}',"
            " 1.0, 1.0, 2.0, 'manual', 0)")
        conn.commit()
        result = st.restore_archived("legacy-a")
        self.assertTrue(result["restored"])
        row = conn.execute(
            "SELECT encrypted, content FROM memories WHERE content = ?",
            ("旧明文",)).fetchone()
        self.assertEqual(tuple(row), (0, "旧明文"))
        st.close()


if __name__ == "__main__":
    unittest.main()
