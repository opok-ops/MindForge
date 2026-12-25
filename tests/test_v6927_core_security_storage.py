# -*- coding: utf-8 -*-
"""v6.9.27 Wave 1 核心存储/加密安全修复回归测试（Cody）。

覆盖：R1 / O1 / O12 / O5 / O4 / R7 / O8 / Y13 / Y1 / Y2 / Y6 / O16 / Y3 / R3 存储侧。
"""
import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

from mindforge.core.encryption import (
    EncryptionEngine,
    EncryptedBlob,
    KDF_ALGORITHM_LEGACY,
    SecurityError,
    _set_global_engine,
    get_engine,
    get_key_params,
    init_engine,
)
from mindforge.core.storage import (
    MAX_CONTENT_LEN,
    _MAGIC_TEXT_V1,
    StorageEngine,
)


def _make_engine(password: str, iterations: int = 60000) -> EncryptionEngine:
    eng, _ = EncryptionEngine.from_password(
        password, os.urandom(16), iterations=iterations)
    return eng


class _StorageCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6927_core_")
        self.db_path = os.path.join(self.tmp, "mem.db")

    def tearDown(self):
        import shutil
        _set_global_engine(None)
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestR1ArchiveRekeyAndO12(_StorageCase):
    def test_rekey_covers_archived_and_notes_and_evolutions(self):
        old_eng = _make_engine("old-pass")
        new_eng = _make_engine("new-pass")
        st = StorageEngine(db_path=self.db_path, encryption=old_eng, encrypted=True)
        try:
            e1 = st.add_memory("活跃记忆明文 Alpha-密码学", category="work")
            e2 = st.add_memory("将被归档的记忆 SecretArchived-42", category="work")
            # 归档 e2
            n_arch = st.archive_memories_by_ids([e2.id], reason="manual")
            self.assertEqual(n_arch, 1)

            # O1：笔记与演变写入
            note = st.add_note(e1.id, content="机密批注 NoteSecret-777")
            self.assertTrue(note["success"])
            evo = st.evolve_memory(
                e1.id, content="演变后的新内容 Beta-999", reason="调整原因 ReasonSecret")
            self.assertTrue(evo["success"], evo)

            # 磁盘原始落盘检查：文本列不得以明文存储
            conn = st._get_conn()
            raw_note = conn.execute("SELECT content FROM memory_notes").fetchone()[0]
            raw_evo = conn.execute(
                "SELECT from_preview, to_preview, reason FROM memory_evolutions").fetchone()
            for v in (raw_note, *raw_evo):
                self.assertTrue(str(v).startswith(_MAGIC_TEXT_V1), v)
            self.assertNotIn("NoteSecret-777", raw_note)
            self.assertNotIn("ReasonSecret", "".join(raw_evo))

            # key_generation 初始为 1
            gen0 = conn.execute(
                "SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0]
            self.assertEqual(gen0, "1")

            cnt = st.rekey_memories(old_eng, new_eng)
            self.assertGreaterEqual(cnt, 1)
            gen1 = conn.execute(
                "SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0]
            self.assertEqual(gen1, "2")

            # 恢复归档记忆并用新引擎读取一致明文
            arch_row = conn.execute("SELECT id FROM archived_memories").fetchone()
            self.assertIsNotNone(arch_row)
            res = st.restore_archived(arch_row[0])
            self.assertTrue(res["restored"], res)
            got_arch = st.get_memory(res["memory_id"])
            self.assertEqual(
                st.decrypt_content(got_arch), "将被归档的记忆 SecretArchived-42")

            # 笔记与演变透明解密；旧引擎无法再解
            notes = st.list_notes(e1.id)
            self.assertEqual(notes[0]["content"], "机密批注 NoteSecret-777")
            evos = st.list_evolutions(e1.id)
            self.assertTrue(any("调整原因 ReasonSecret" == ev["reason"] for ev in evos))
            self.assertTrue(any("演变后的新内容 Beta-999" in ev["to_preview"] for ev in evos))
            stats = st.evolution_stats()
            self.assertTrue(any("调整原因" in r["reason"] for r in stats["top_reasons"]))

            new_raw_note = conn.execute("SELECT content FROM memory_notes").fetchone()[0]
            payload = json.loads(new_raw_note[len(_MAGIC_TEXT_V1):])
            blob = EncryptedBlob.from_dict(payload)
            with self.assertRaises(SecurityError):
                old_eng.decrypt(blob)
            self.assertEqual(new_eng.decrypt(blob), "机密批注 NoteSecret-777")

            # 再次 rekey 验证 key_generation 连续递增
            third_eng = _make_engine("third-pass")
            st.rekey_memories(new_eng, third_eng)
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0],
                "3",
            )
        finally:
            st.close()

    def test_empty_memories_table_still_rekeys_archived(self):
        old_eng = _make_engine("pass-a")
        new_eng = _make_engine("pass-b")
        st = StorageEngine(db_path=self.db_path, encryption=old_eng, encrypted=True)
        try:
            e = st.add_memory("只归档不留活库")
            # 硬删 memories 中的 trash 行，使 memories 中无 encrypted=1 行
            st.archive_memories_by_ids([e.id], reason="manual")
            conn = st._get_conn()
            conn.execute("DELETE FROM memories")
            conn.commit()

            cnt = st.rekey_memories(old_eng, new_eng)
            self.assertEqual(cnt, 0)
            arch_row = conn.execute("SELECT id FROM archived_memories").fetchone()
            restored = st.restore_archived(arch_row[0])
            self.assertTrue(restored["restored"])
            actual_mid = conn.execute("SELECT id FROM memories").fetchone()[0]
            got = st.get_memory(actual_mid)
            self.assertEqual(st.decrypt_content(got), "只归档不留活库")
        finally:
            st.close()


class TestO1PlaintextDbCompatibility(_StorageCase):
    def test_plaintext_db_notes_and_evolutions_stay_plain(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            e = st.add_memory("普通记忆", category="a")
            st.add_note(e.id, content="明文笔记内容")
            st.save_evolution(e.id, from_preview="旧预览", to_preview="新预览", reason="原因")
            conn = st._get_conn()
            self.assertEqual(
                conn.execute("SELECT content FROM memory_notes").fetchone()[0], "明文笔记内容")
            self.assertFalse(
                conn.execute("SELECT reason FROM memory_evolutions").fetchone()[0].startswith(
                    _MAGIC_TEXT_V1))
            self.assertEqual(st.list_notes(e.id)[0]["content"], "明文笔记内容")
            self.assertEqual(st.list_evolutions(e.id)[0]["from_preview"], "旧预览")
        finally:
            st.close()


class TestO5SanitizeNoSilentTruncation(_StorageCase):
    def test_long_content_not_truncated_at_10000_and_xss_cleaned(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            payload = ("正文段落 abcdefgh" * 1000) + "<script>alert(1)</script>尾部标记"
            self.assertGreater(len(payload), 10000)
            self.assertLess(len(payload), MAX_CONTENT_LEN)
            entry = st.add_memory(payload)
            got = st.get_memory(entry.id)
            self.assertIn("尾部标记", got.content)
            self.assertNotIn("<script", got.content)
            self.assertGreater(len(got.content), 10000)

            st.update_memory(entry.id, content=payload + "更新后")
            got2 = st.get_memory(entry.id)
            self.assertIn("更新后", got2.content)
            self.assertNotIn("<script", got2.content)
        finally:
            st.close()


class TestO4GdprReportAndErase(_StorageCase):
    def test_gdpr_report_17_tables_and_legacy_categories(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            st.add_memory("数据主体记录")
            rep = st.gdpr_report()
            self.assertEqual(len(rep["table_counts"]), 17)
            self.assertEqual(set(rep["table_counts"]), set(st._GDPR_TABLES))
            self.assertEqual(rep["table_counts"]["memories"], 1)
            for k in ("memories", "memory_versions", "memory_links",
                      "audit_log", "archived_memories"):
                self.assertIn(k, rep["data_categories"])
        finally:
            st.close()

    def test_gdpr_erase_aborts_on_backup_failure_unless_force(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            st.add_memory("不可丢失记录")
            with mock.patch.object(st, "create_backup", side_effect=OSError("disk full")):
                with self.assertRaises(RuntimeError):
                    st.gdpr_erase_all(backup=True)
                with self.assertRaises(RuntimeError):
                    st.gdpr_erase_all(backup=True, force=False)
            # 原库数据仍在
            self.assertEqual(st.get_detailed_stats()["total"], 1)

            with mock.patch.object(st, "create_backup",
                                   return_value={"success": False, "error": "io"}):
                with self.assertRaises(RuntimeError):
                    st.gdpr_erase_all(backup=True)
            self.assertEqual(st.get_detailed_stats()["total"], 1)

            # force=True 显式跳过备份失败继续删
            with mock.patch.object(st, "create_backup", side_effect=OSError("disk full")):
                res = st.gdpr_erase_all(backup=True, force=True)
            self.assertEqual(res["deleted"]["memories"], 1)
            self.assertEqual(st.get_detailed_stats()["total"], 0)
        finally:
            st.close()

    def test_gdpr_key_file_copy_failure_vs_missing_key_semantics(self):
        import shutil
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            st.add_memory("明文库无 key 记录")
            # 1. 显式传入不存在的 key_file：跳过 key 复制，正常备份擦除
            missing_key = os.path.join(self.tmp, "missing.key")
            res = st.gdpr_erase_all(backup=True, key_file=missing_key)
            self.assertEqual(res["deleted"]["memories"], 1)
            self.assertTrue(res["backup"])

            # 2. 已存在的 key 文件复制失败：默认中止；force=True 继续
            st.add_memory("加密库有 key 记录")
            real_key = os.path.join(self.tmp, "present.key")
            Path(real_key).write_bytes(b"fake-key-bytes")
            orig_copy2 = shutil.copy2

            def _copy2(src, dst, **kw):
                if str(src) == real_key:
                    raise OSError("key copy denied")
                return orig_copy2(src, dst, **kw)

            with mock.patch("shutil.copy2", side_effect=_copy2):
                with self.assertRaises(RuntimeError):
                    st.gdpr_erase_all(backup=True, key_file=real_key)
            self.assertEqual(st.get_detailed_stats()["total"], 1)

            with mock.patch("shutil.copy2", side_effect=_copy2):
                r2 = st.gdpr_erase_all(backup=True, key_file=real_key, force=True)
            self.assertEqual(r2["deleted"]["memories"], 1)
            self.assertEqual(st.get_detailed_stats()["total"], 0)
        finally:
            st.close()


class TestR7AtomicRestore(_StorageCase):
    def test_restore_success_and_corrupt_backup_keeps_original(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            st.add_memory("原始记忆 Original")
            bk_dir = os.path.join(self.tmp, "bk")
            bk_file = st.backup(bk_dir)
            # 添加恢复后应消失的垃圾记忆
            st.add_memory("恢复后应消失的 garbage")
            self.assertEqual(st.get_detailed_stats()["total"], 2)

            with mock.patch.object(st, "create_backup",
                                   return_value={"success": False, "error": "no space"}):
                res_fail = st.restore_backup(str(bk_file), create_backup_before=True)
            self.assertFalse(res_fail["success"])
            self.assertEqual(st.get_detailed_stats()["total"], 2)

            ok = st.restore_backup(str(bk_file), create_backup_before=False)
            self.assertTrue(ok["success"], ok)
            self.assertEqual(st.get_detailed_stats()["total"], 1)
            names = [e.content for e in st.list_memories(limit=10)]
            self.assertEqual(names, ["原始记忆 Original"])
            # 无残留 .tmp 文件
            leftovers = [p for p in os.listdir(self.tmp) if ".restore-" in p or ".pre-restore-" in p]
            self.assertEqual(leftovers, [])

            # 损坏备份文件不得破坏原库
            bad_bk = os.path.join(self.tmp, "corrupt.db")
            Path(bad_bk).write_bytes(b"NOT A SQLITE DATABASE" * 100)
            bad_res = st.restore_backup(bad_bk, create_backup_before=False)
            self.assertFalse(bad_res["success"])
            self.assertEqual(st.get_detailed_stats()["total"], 1)
            self.assertEqual(st.list_memories(limit=10)[0].content, "原始记忆 Original")
        finally:
            st.close()


class TestO8AndY13KeyManagement(_StorageCase):
    def test_legacy_key_params_validated_by_from_dict(self):
        for bad in (
            {"version": "5.4", "kdf": "PBKDF2-SHA256", "iterations": 1000},
            {"version": "5.4", "kdf": "MD5-CUSTOM", "iterations": 60000},
            {"version": "6.3", "kdf": "scrypt", "iterations": 1024},
        ):
            kf = Path(self.tmp) / f"legacy_{len(bad['kdf'])}_{bad['iterations']}.key"
            kf.write_text(json.dumps({
                **bad, "salt": base64.b64encode(os.urandom(16)).decode()}), encoding="utf-8")
            with self.assertRaises(SecurityError):
                get_key_params(str(kf))

        ok_kf = Path(self.tmp) / "ok_legacy.key"
        ok_kf.write_text(json.dumps({
            "version": "5.4", "kdf": KDF_ALGORITHM_LEGACY, "iterations": 60000,
            "salt": base64.b64encode(os.urandom(16)).decode()}), encoding="utf-8")
        params = get_key_params(str(ok_kf))
        self.assertEqual(params.algorithm, KDF_ALGORITHM_LEGACY)
        self.assertEqual(params.iterations, 60000)

    def test_atomic_write_key_file_and_per_path_cache(self):
        k1 = os.path.join(self.tmp, ".key1")
        k2 = os.path.join(self.tmp, ".key2")
        e1 = init_engine("pass-one", key_file=k1)
        e2 = init_engine("pass-two", key_file=k2)
        self.assertIsNot(e1, e2)
        self.assertIs(get_engine(key_file=k1), e1)
        self.assertIs(get_engine(key_file=k2), e2)
        # 兼容旧接口：无参返回最近引擎
        self.assertIs(get_engine(), e2)
        # 重新 init k1 使用正确密码不会互相覆盖
        e1_again = init_engine("pass-one", key_file=k1)
        self.assertIs(get_engine(key_file=k2), e2)
        self.assertEqual(e1_again.decrypt(e1.encrypt("ping")), "ping")
        # 无残留临时文件
        temps = [f for f in os.listdir(self.tmp) if f.endswith(".tmp")]
        self.assertEqual(temps, [])
        if sys.platform != "win32":
            import stat
            self.assertEqual(stat.S_IMODE(os.stat(k1).st_mode), 0o600)
        _set_global_engine(None)
        with self.assertRaises(SecurityError):
            get_engine()


class TestY1MigrationOrderAndY2FtsVocab(_StorageCase):
    def test_stamped_db_skips_0002_on_reopen(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        self.assertEqual(st.get_db_version(), 2)
        st.close()

        with mock.patch.object(
                StorageEngine, "_execute_sql_resource",
                side_effect=AssertionError("已盖章库不应重跑 0002")):
            st2 = StorageEngine(db_path=self.db_path, encrypted=False)
            st2.close()

    def test_new_db_migration_failure_does_not_stamp_version_2(self):
        db2 = os.path.join(self.tmp, "fail_migrate.db")

        def _boom(conn, filename, direction="up"):
            if filename == "0002_v676.up.sql":
                raise RuntimeError("injected migration failure")

        with mock.patch.object(StorageEngine, "_execute_sql_resource", side_effect=_boom):
            with self.assertRaises(RuntimeError):
                StorageEngine(db_path=db2, encrypted=False)

        conn = sqlite3.connect(db2)
        try:
            try:
                row = conn.execute("SELECT value FROM schema_version").fetchone()
            except sqlite3.OperationalError:
                row = None  # 整体回滚后 schema_version 表一并回滚不存在
            self.assertTrue(row is None or int(row[0]) < 2, row)
        finally:
            conn.close()

    def test_fts_vocab_table_created_at_init_and_read_path_no_ddl(self):
        from mindforge.core.indexer import IndexEngine

        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            for i in range(250):
                st.add_memory(f"高频词阿尔法 文档编号 {i} 独立后缀词{i % 7}")
            conn = st._get_conn()
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("memory_fts_v", tables)

            traced = []
            conn.set_trace_callback(lambda sql: traced.append(sql))
            try:
                idx = IndexEngine()
                idx._prune_fts_query(conn, "阿尔法 编号", '"阿尔法" AND "编号"')
            finally:
                conn.set_trace_callback(None)
            ddl = [s for s in traced if s.lstrip().upper().startswith(
                ("CREATE", "DROP", "ALTER"))]
            self.assertEqual(ddl, [])

            # TTL 过期触发重载不报错
            idx._fts_vocab_cache_ts -= (idx._FTS_VOCAB_TTL_SECONDS + 1)
            out = idx._prune_fts_query(conn, "阿尔法 编号", '"阿尔法" AND "编号"')
            self.assertIsInstance(out, str)
            # rebuild_fts 后 vocab 表仍可正常读取
            rb = st.rebuild_fts()
            self.assertTrue(rb["rebuilt"])
            self.assertGreater(rb["indexed"], 0)
            self.assertEqual(st.rebuild_fts()["rebuilt"], True)
        finally:
            st.close()


class TestY6StatsSimilarAndRestoreCache(_StorageCase):
    def test_detailed_stats_keys_and_find_similar_scan_limit(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            for i in range(10):
                st.add_memory(f"共同关键词 shared token 序号 {i}", category="c1")
            trashed = st.add_memory("进回收站", category="c1")
            st.update_memory(trashed.id, category="trash")

            with mock.patch.object(st, "_plaintext_for_index", wraps=st._plaintext_for_index) as spy:
                # 高阈值确保无结果进入二次回填，专注验证扫描行数受 scan_limit 限制
                res = st.find_similar("共同关键词 shared", limit=3, threshold=0.99, scan_limit=2)
            self.assertEqual(spy.call_count, 2)
            self.assertEqual(res, [])
            res_default = st.find_similar("共同关键词 shared", limit=3, threshold=0.1, scan_limit=2)
            self.assertLessEqual(len(res_default), 3)

            stats = st.get_detailed_stats()
            expected_keys = {
                "total", "trash", "starred", "encrypted", "first_created",
                "last_created", "avg_access_count", "avg_strength",
                "avg_forgetting_score", "max_access_count", "min_strength",
                "by_category", "by_layer", "by_privacy", "by_importance",
                "audit_records",
            }
            self.assertEqual(set(stats.keys()), expected_keys)
            self.assertEqual(stats["total"], 10)
            self.assertEqual(stats["trash"], 1)
        finally:
            st.close()

    def test_restore_archived_invalidates_real_ids_not_chars(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            e = st.add_memory("缓存一致性测试内容")
            st.archive_memories_by_ids([e.id])
            arch_id = st._get_conn().execute(
                "SELECT id FROM archived_memories").fetchone()[0]
            st._memory_cache.set(e.id, {"stale": True})
            with mock.patch.object(st._memory_cache, "invalidate",
                                   wraps=st._memory_cache.invalidate) as inv:
                res = st.restore_archived(arch_id)
            self.assertTrue(res["restored"])
            called_ids = {c.args[0] for c in inv.call_args_list}
            self.assertIn(e.id, called_ids)
            self.assertTrue(all(len(cid) > 1 for cid in called_ids))
            self.assertIsNone(st._memory_cache.get(e.id))
        finally:
            st.close()


class TestO16BatchAddAndY3NetworkFs(_StorageCase):
    def test_batch_add_chunked_and_audit_whitelist(self):
        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            with self.assertRaises(ValueError):
                st.batch_add([{"content": "x"}], chunk_size=0)
            with self.assertRaises(ValueError):
                st.batch_add([{"content": "x"}], chunk_size=True)

            n = st.batch_add(
                [{"content": f"批量条目 {i}"} for i in range(5)], chunk_size=2)
            self.assertEqual(n, 5)
            rows = st._get_conn().execute(
                "SELECT action, details FROM audit_log WHERE action = 'add'").fetchall()
            self.assertGreaterEqual(len(rows), 3)
            self.assertNotIn("other", [r[0] for r in rows])
            details = [json.loads(r[1]) for r in rows if "batch_add" in (r[1] or "")]
            self.assertTrue(any(d.get("operation") == "batch_add" for d in details))
            chunk_sizes = sorted(
                d["chunk_added"] for d in details if d.get("operation") == "batch_add")
            self.assertEqual(chunk_sizes, [1, 2, 2])

            # 默认单事务模式同样写审计
            n2 = st.batch_add([{"content": "默认模式 A"}, {"content": "默认模式 B"}])
            self.assertEqual(n2, 2)
            all_details = [
                json.loads(r[0]) for r in st._get_conn().execute(
                    "SELECT details FROM audit_log WHERE action = 'add'").fetchall()
                if "batch_add" in (r[0] or "")]
            self.assertTrue(any(d.get("chunk_size") is None for d in all_details))
        finally:
            st.close()

    def test_network_fs_warns_and_fail_closed_env(self):
        with mock.patch("mindforge.core.storage._is_network_fs", return_value=True):
            with self.assertRaises(RuntimeError):
                with mock.patch.dict(os.environ, {"MINDFORGE_FAIL_ON_NETWORK_FS": "1"}):
                    StorageEngine(db_path=self.db_path, encrypted=False)

            with mock.patch.dict(os.environ, {"MINDFORGE_FAIL_ON_NETWORK_FS": "0"}):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    st_ok = StorageEngine(db_path=self.db_path, encrypted=False)
                try:
                    self.assertTrue(any(
                        issubclass(w.category, RuntimeWarning) for w in caught))
                finally:
                    st_ok.close()


class TestR3StorageDeterministicAndStreaming(_StorageCase):
    def test_vector_search_order_and_indexable_streaming(self):
        import struct

        st = StorageEngine(db_path=self.db_path, encrypted=False)
        try:
            e1 = st.add_memory("向量一")
            e2 = st.add_memory("向量二")
            conn = st._get_conn()
            for eid, v in ((e1.id, (1.0, 0.0)), (e2.id, (0.0, 1.0))):
                conn.execute(
                    "INSERT INTO memory_embeddings (memory_id, embedding, dimension, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (eid, struct.pack("<2f", *v), 2, 1.0))
            conn.commit()

            traced = []
            conn.set_trace_callback(lambda sql: traced.append(sql))
            try:
                res = st.vector_search(query_vector=[1.0, 0.0], top_k=2)
            finally:
                conn.set_trace_callback(None)
            self.assertTrue(any(
                "ORDER BY m.created_at DESC" in s for s in traced))
            self.assertEqual(res[0]["entry"].id, e1.id)

            docs = st.get_indexable_documents(limit=1, offset=0)
            self.assertEqual(len(docs), 1)
            self.assertTrue(st.is_hydration_truncated())
        finally:
            st.close()


if __name__ == "__main__":
    unittest.main()
