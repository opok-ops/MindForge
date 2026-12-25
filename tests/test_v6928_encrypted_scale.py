# -*- coding: utf-8 -*-
"""v6.9.28 R3：keyed-hash 盲索引与向量流式无硬顶规模回归测试。"""

import os
import shutil
import struct
import tempfile
import time
import unittest
from unittest import mock

from mindforge.core.encryption import EncryptionEngine
from mindforge.core.storage import StorageEngine


def _eng(password: str = "blind-pass") -> EncryptionEngine:
    return EncryptionEngine.from_password(password, os.urandom(16), iterations=60000)[0]


def _bulk_insert_encrypted(st: StorageEngine, eng: EncryptionEngine,
                          rows, base_ts: float) -> None:
    """rows: [(memory_id, content, created_at)] 直接写入真实密文行（测试造规模用）。"""
    conn = st._get_conn()
    payload = []
    for mid, content, ts in rows:
        blob = eng.encrypt(content)
        payload.append((
            mid, "", blob.ciphertext, blob.nonce, blob.salt, "general", "[]",
            "internal", "medium", "text", "short_term", "", "", ts, ts, ts,
            0, 0, 0.0, 1.0, 0, 0, "{}", 1,
        ))
    conn.executemany("""
        INSERT INTO memories (
            id, content, ciphertext, nonce, salt, category, tags, privacy,
            importance, memory_type, layer, source_session, source_agent,
            created_at, updated_at, last_accessed_at, access_count,
            consolidation_count, forgetting_score, strength, starred, pinned,
            metadata, encrypted
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, payload)
    conn.commit()


class TestBlindIndexScaleAndLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mf_v6928_blind_scale_")
        cls.db = os.path.join(cls.tmp, "big.db")
        cls.eng1 = _eng("blind-pass-one")
        cls.st = StorageEngine(db_path=cls.db, encryption=cls.eng1, encrypted=True)
        cls.target_id = "mem-oldest-target-zxq"
        base_ts = 1_700_000_000.0
        # 最老的一条目标记忆（按 created_at DESC 排在最后，远在 50,000 名之外）
        _bulk_insert_encrypted(cls.st, cls.eng1, [
            (cls.target_id, "量子星图ZXQ独特密码短语 终极召回锚点", base_ts - 100.0),
        ], base_ts)
        fillers = [
            (f"mem-fill-{i:06d}", f"普通填充内容 filler number {i} 背景噪声", base_ts + i)
            for i in range(50050)
        ]
        for start in range(0, len(fillers), 5000):
            _bulk_insert_encrypted(cls.st, cls.eng1, fillers[start:start + 5000], base_ts)

    @classmethod
    def tearDownClass(cls):
        cls.st.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_blind_index_beyond_50k_rekey_delete_and_gdpr(self):
        st = self.st
        with mock.patch.dict(os.environ, {"MINDFORGE_FUZZY_CANDIDATE_LIMIT": "50000",
                                          "MINDFORGE_BLIND_INDEX": "1"}):
            # 未建索引时首次检索透明全量流式构建并命中 50k 之外的老记忆
            hits = st.fuzzy_search("量子星图ZXQ独特密码短语", limit=5, threshold=0.3)
            self.assertTrue(any(h["entry"].id == self.target_id for h in hits),
                            "target beyond 50k not found via blind index")
            self.assertTrue(st._last_fuzzy_meta["blind_index"])
            self.assertTrue(st._last_fuzzy_meta["candidate_truncated"])
            self.assertEqual(st._last_fuzzy_meta["total_candidates"], 50051)

            # 盲索引表只存 16 字节（32 hex）哈希与 memory_id，无明文 token
            sample = st._get_conn().execute(
                "SELECT token_hash, memory_id FROM memory_blind_index LIMIT 20").fetchall()
            self.assertTrue(sample)
            for th, mid in sample:
                self.assertEqual(len(th), 32)
                int(th, 16)
                self.assertNotIn("量子", mid)

            # 索引 ready 后增量维护：新写入、更新、软删、硬删
            added = st.add_memory("增量写入盲索引标记 NebulaFalcon-88 独立词", category="work")
            hits2 = st.fuzzy_search("NebulaFalcon-88", limit=5, threshold=0.3)
            self.assertTrue(any(h["entry"].id == added.id for h in hits2))
            self.assertTrue(st._last_fuzzy_meta["blind_index"])

            st.update_memory(added.id, content="修改后的全新标记 QuasarPhoenix-99 词组")
            old_hits = st.fuzzy_search("NebulaFalcon-88", limit=5, threshold=0.3)
            self.assertFalse(any(h["entry"].id == added.id for h in old_hits))
            new_hits = st.fuzzy_search("QuasarPhoenix-99", limit=5, threshold=0.3)
            self.assertTrue(any(h["entry"].id == added.id for h in new_hits))

            # 软删除（category='trash'）后 JOIN 过滤，不返回脏数据
            self.assertTrue(st.delete_memory(added.id, hard_delete=False))
            soft_hits = st.fuzzy_search("QuasarPhoenix-99", limit=5, threshold=0.3)
            self.assertFalse(any(h["entry"].id == added.id for h in soft_hits))

            # 硬删除清理盲索引行
            self.assertTrue(st.delete_memory(added.id, hard_delete=True))
            orphan_bi = st._get_conn().execute(
                "SELECT COUNT(*) FROM memory_blind_index WHERE memory_id = ?",
                (added.id,)).fetchone()[0]
            self.assertEqual(orphan_bi, 0)

            # 保存一组旧 DEK 下目标记忆的 token_hash，rekey 后验证失效并重建变化
            hashes_before = {r[0] for r in st._get_conn().execute(
                "SELECT token_hash FROM memory_blind_index WHERE memory_id = ?",
                (self.target_id,)).fetchall()}
            self.assertTrue(hashes_before)

            eng2 = _eng("blind-pass-two")
            st.rekey_memories(self.eng1, eng2)
            self.assertIs(st.encryption, eng2)
            st_state = st._get_conn().execute(
                "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0]
            self.assertNotEqual(st_state, "ready")

            # rekey 后首次检索透明用新 DEK 重建并命中老记忆
            hits3 = st.fuzzy_search("量子星图ZXQ独特密码短语", limit=5, threshold=0.3)
            self.assertTrue(any(h["entry"].id == self.target_id for h in hits3))
            hashes_after = {r[0] for r in st._get_conn().execute(
                "SELECT token_hash FROM memory_blind_index WHERE memory_id = ?",
                (self.target_id,)).fetchall()}
            self.assertTrue(hashes_after)
            self.assertTrue(hashes_before.isdisjoint(hashes_after),
                            "token hashes must be keyed by new DEK")

            # GDPR 擦除清理盲索引表，检索无脏数据
            res = st.gdpr_erase_all(backup=False, force=True)
            self.assertTrue(res["deleted"])
            bi_cnt = st._get_conn().execute(
                "SELECT COUNT(*) FROM memory_blind_index").fetchone()[0]
            self.assertEqual(bi_cnt, 0)
            self.assertEqual(st.fuzzy_search("量子星图ZXQ独特密码短语", limit=5), [])

            # 恢复一个干净的新引擎引用，避免 tearDown close 时 flush 异常
            st._set_encryption(eng2)

    def test_env_disabled_falls_back_to_window(self):
        tmp = tempfile.mkdtemp(prefix="mf_v6928_blind_off_")
        try:
            eng = _eng("off-pass")
            st = StorageEngine(db_path=os.path.join(tmp, "off.db"), encryption=eng, encrypted=True)
            try:
                for i in range(80):
                    st.add_memory(f"第 {i} 条普通内容 alpha{i}")
                t = st.add_memory("关闭盲索引环境变量特殊词 FalconDisabled-1")
                st.rebuild_blind_index()
                with mock.patch.dict(os.environ, {"MINDFORGE_BLIND_INDEX": "0",
                                                  "MINDFORGE_FUZZY_CANDIDATE_LIMIT": "50"}):
                    # 禁用时回退窗口路径，目标排在最前（最新）仍命中，blind_index=False
                    hits = st.fuzzy_search("FalconDisabled-1", limit=5, threshold=0.3)
                    self.assertTrue(any(h["entry"].id == t.id for h in hits))
                    self.assertFalse(st._last_fuzzy_meta.get("blind_index", False))
            finally:
                st.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestVectorStreamingNoHardCap(unittest.TestCase):
    def test_vector_top_k_beyond_100k_and_deterministic_tiebreak(self):
        tmp = tempfile.mkdtemp(prefix="mf_v6928_vec_scale_")
        try:
            eng = _eng("vec-pass")
            st = StorageEngine(db_path=os.path.join(tmp, "vec.db"), encryption=eng, encrypted=True)
            try:
                conn = st._get_conn()
                now = time.time()
                # 100,050 个向量行，全部低分（正交或负向）
                filler_blob = struct.pack("<4f", 0.0, 1.0, 0.0, 0.0)
                mem_rows = [
                    (f"vec-fill-{i:06d}", now + i, "{}", "[]")
                    for i in range(100050)
                ]
                for s in range(0, len(mem_rows), 10000):
                    batch = mem_rows[s:s + 10000]
                    conn.executemany(
                        "INSERT INTO memories (id, content, ciphertext, nonce, salt, category, "
                        "tags, privacy, importance, memory_type, layer, created_at, updated_at, "
                        "last_accessed_at, metadata, encrypted) "
                        "VALUES (?, '', X'01', X'01', X'01', 'general', ?, 'internal', 'medium', "
                        "'text', 'short_term', ?, ?, ?, ?, 1)",
                        [(m[0], m[3], m[1], m[1], m[1], m[2]) for m in batch])
                    conn.executemany(
                        "INSERT INTO memory_embeddings (memory_id, embedding, model_name, "
                        "dimension, created_at, updated_at) VALUES (?, ?, 'test', 4, ?, ?)",
                        [(m[0], filler_blob, now, now) for m in batch])
                    conn.commit()

                # 目标向量（与查询 [1,0,0,0] 完全一致）放在最老位置，超出旧 100,000 窗口
                target_ids = ["vec-zz-target-a", "vec-zz-target-b"]
                target_blob = struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)
                for tid in target_ids:
                    conn.execute(
                        "INSERT INTO memories (id, content, ciphertext, nonce, salt, category, "
                        "tags, privacy, importance, memory_type, layer, created_at, updated_at, "
                        "last_accessed_at, metadata, encrypted) "
                        "VALUES (?, '', X'01', X'01', X'01', 'general', '[]', 'internal', "
                        "'medium', 'text', 'short_term', ?, ?, ?, '{}', 1)",
                        (tid, now - 100.0, now, now))
                    conn.execute(
                        "INSERT INTO memory_embeddings (memory_id, embedding, model_name, "
                        "dimension, created_at, updated_at) VALUES (?, ?, 'test', 4, ?, ?)",
                        (tid, target_blob, now, now))
                conn.commit()

                hits = st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0], top_k=5)
                got_ids = [h["entry"].id for h in hits]
                # 两个同分目标确定性按 id 字典序排列，并突破 10 万硬顶
                self.assertEqual(got_ids[:2], sorted(target_ids), got_ids)
                self.assertAlmostEqual(hits[0]["score"], 1.0, places=5)
                self.assertEqual(hits[0]["strategy"], "vector")

                # 显式 max_scan 限制仍生效（仅扫最新 10 条低分向量时目标不在其中）
                limited = st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0],
                                           top_k=5, max_scan=10)
                self.assertFalse(any(h["entry"].id in target_ids for h in limited))
                self.assertEqual(st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0], top_k=0), [])
            finally:
                st.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
