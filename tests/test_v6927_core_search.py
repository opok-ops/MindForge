# -*- coding: utf-8 -*-
"""v6.9.27 Wave 1 检索侧安全与截断可观测性测试（Cody）：R2 / R3。"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from mindforge.core.encryption import EncryptionEngine
from mindforge.core.indexer import IndexEngine
from mindforge.core.query import QueryEngine
from mindforge.core.storage import StorageEngine


class TestFuzzyEncryptedOver2000AndMeta(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6927_search_")
        self.db = os.path.join(self.tmp, "enc.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_newest_memory_recallable_beyond_2000_and_meta_visible(self):
        eng, _ = EncryptionEngine.from_password("pass-fuzzy", os.urandom(16), iterations=60000)
        st = StorageEngine(db_path=self.db, encryption=eng, encrypted=True)
        try:
            with mock.patch.object(st, "_store_embedding", return_value=None):
                # 大批量写入 >2000 条无关填充记忆（单次/少量分块事务保证快速落盘）
                fillers = [
                    {"content": f"普通填充内容 filler number {i} 无任何目标词", "category": "filler"}
                    for i in range(2050)
                ]
                n = st.batch_add(fillers, chunk_size=500)
                self.assertEqual(n, 2050)
                # 最新写入的目标记忆（最旧 2000 条截断下会永远漏掉）
                target = st.add_memory("量子星图ZXQ独特密码短语 终极召回锚点", category="target")

            hits = st.fuzzy_search("量子星图ZXQ独特密码短语", limit=5, threshold=0.3)
            self.assertTrue(
                any(h["entry"].id == target.id for h in hits),
                [h["entry"].id for h in hits])
            meta = st._last_fuzzy_meta
            self.assertFalse(meta["candidate_truncated"])
            self.assertGreaterEqual(meta["candidates_scanned"], 2051)
            self.assertGreaterEqual(meta["candidate_coverage"], 0.999)

            # 显式小 candidate_limit 触发截断元信息，并透传到 QueryEngine.RecallResult
            orig_fuzzy = st.fuzzy_search

            def _wrapped_fuzzy(*args, **kwargs):
                kwargs["candidate_limit"] = 50
                return orig_fuzzy(*args, **kwargs)

            qe = QueryEngine(st, IndexEngine())
            with mock.patch.object(st, "fuzzy_search", side_effect=_wrapped_fuzzy):
                with mock.patch.object(st, "get_indexable_documents", return_value={}):
                    rr = qe.search("量子星图ZXQ独特密码短语", max_results=5,
                                   use_embedding=False, _record_search=False)
            self.assertTrue(rr.fuzzy_candidate_truncated)
            self.assertIn("fuzzy", rr.retrieval_meta)
            self.assertTrue(rr.retrieval_meta["fuzzy"]["candidate_truncated"])
            self.assertTrue(any("fuzzy" in w for w in rr.warnings))
        finally:
            st.close()

    def test_hydration_truncated_exposed_on_recall_result(self):
        st = StorageEngine(db_path=os.path.join(self.tmp, "plain.db"), encrypted=False)
        try:
            st.add_memory("一条普通记忆")

            def _fake_get_docs():
                st._hydration_truncated = True
                return {"doc1": "水化截断测试"}

            qe = QueryEngine(st, IndexEngine())
            with mock.patch.object(st, "get_indexable_documents", side_effect=_fake_get_docs):
                rr = qe.search("水化截断测试", max_results=5, use_embedding=False,
                               _record_search=False)
            self.assertTrue(rr.hydration_truncated)
            self.assertTrue(rr.retrieval_meta.get("hydration_truncated"))
            self.assertTrue(rr.warnings)
        finally:
            st.close()

    def test_legacy_recall_result_fields_still_work(self):
        st = StorageEngine(db_path=os.path.join(self.tmp, "plain2.db"), encrypted=False)
        try:
            st.add_memory("苹果 香蕉 水果")
            rr = QueryEngine(st, IndexEngine()).search(
                "苹果", max_results=3, use_embedding=False, _record_search=False)
            # 原有字段契约保持不变，新字段有默认值
            self.assertIsInstance(rr.chunks, list)
            self.assertIsInstance(rr.total_found, int)
            self.assertIsInstance(rr.warnings, list)
            self.assertFalse(rr.hydration_truncated)
        finally:
            st.close()


if __name__ == "__main__":
    unittest.main()
