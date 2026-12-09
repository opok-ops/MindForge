# -*- coding: utf-8 -*-
"""v6.9.5 全面修 bug 回归契约（F1/F2/F3 + 不变量守护）。

F1  TFIDFVectorizer._tokenize 丢弃单字符 token —— 纯数字/单字母
    （"42"、"plan B"、"3"）在 TF-IDF 路上永远无法命中，同前缀查询
    全库同分、top-1 失真。修复后单字符 token 进索引，噪声由 IDF 与
    max_df 剪枝自然压制。
F2  bench.dates.to_iso_date —— 月份缩写（Sep/Sept）被拒、Feb 30 产出
    假 ISO（2023-02-30）。修复后接受 ≥3 字符月份缩写，并用真实日历
    校验（datetime.date）。
F3  add/update/supersede 的 expires_at/valid_from/valid_to —— 传 ISO
    字符串或 datetime 曾直接 float() 抛裸栈。修复后统一归一化：
    float/int / None / datetime / ISO 字符串，垃圾输入报可读 ValueError。
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mindforge import MindForge
from mindforge.bench.dates import to_iso_date
from mindforge.core.indexer import TFIDFVectorizer


class _TempMF(unittest.TestCase):
    """每测试独立临时库。"""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.mf = MindForge(db_path=str(Path(self._td.name) / "m.db"),
                            encrypted=False)

    def tearDown(self):
        self.mf.close()
        self._td.cleanup()


# --------------------------------------------------------------------------
# F1 分词器
# --------------------------------------------------------------------------
class TestF1SingleCharTokens(unittest.TestCase):
    """单字符 token 必须进词表（v6.9.5 F1）。"""

    def test_single_char_tokens_survive(self):
        v = TFIDFVectorizer()
        v.fit(["plan b is ready", "contract 42 signed", "weird 3 filler"])
        toks = v._tokenize("plan b 42")
        self.assertIn("b", toks)
        self.assertIn("42", toks)

    def test_numeric_query_finds_numeric_fact(self):
        v = TFIDFVectorizer()
        docs = ["contract number is 42", "meeting has 3 attendees",
                "unrelated gardening text"]
        v.fit(docs)
        qv = v.transform("42")
        self.assertTrue(any(k for k in qv), "查询向量不能为空")
        # doc0（含 42）的余弦必须严格高于不含 42 的文档
        def cos(doc):
            dv = v.transform(doc)
            dot = sum(qv[k] * dv.get(k, 0) for k in qv)
            nq = sum(x * x for x in qv.values()) ** 0.5
            nd = sum(x * x for x in dv.values()) ** 0.5
            return dot / (nq * nd) if nq and nd else 0.0
        self.assertGreater(cos(docs[0]), cos(docs[1]))
        self.assertGreater(cos(docs[0]), cos(docs[2]))

    def test_facade_numeric_recall(self):
        with tempfile.TemporaryDirectory() as td:
            m = MindForge(db_path=str(Path(td) / "m.db"), encrypted=False)
            try:
                m.add("contract number is 42")
                m.add("meeting has 3 attendees")
                r = m.search("42")
                self.assertTrue(r.chunks)
                self.assertEqual(r.chunks[0].content, "contract number is 42")
            finally:
                m.close()


# --------------------------------------------------------------------------
# F2 日期归一化
# --------------------------------------------------------------------------
class TestF2ToIsoDate(unittest.TestCase):
    """to_iso_date 缩写月与真实日历校验（v6.9.5 F2）。"""

    def test_month_abbreviations(self):
        self.assertEqual(to_iso_date("8 Sep 2023"), "2023-09-08")
        self.assertEqual(to_iso_date("Sep 8, 2023"), "2023-09-08")
        self.assertEqual(to_iso_date("8 Sept 2023"), "2023-09-08")
        self.assertEqual(to_iso_date("8 May 2023"), "2023-05-08")

    def test_full_names_still_work(self):
        self.assertEqual(to_iso_date("1:56 pm on 8 May, 2023"), "2023-05-08")
        self.assertEqual(to_iso_date("May 8, 2023"), "2023-05-08")

    def test_real_calendar_validation(self):
        self.assertIsNone(to_iso_date("Feb 30 2023"))
        self.assertIsNone(to_iso_date("2023-02-30"))
        self.assertIsNone(to_iso_date("2023-13-01"))
        self.assertEqual(to_iso_date("29 Feb 2024"), "2024-02-29")

    def test_garbage_returns_none(self):
        self.assertIsNone(to_iso_date(""))
        self.assertIsNone(to_iso_date(None))
        self.assertIsNone(to_iso_date("not a date"))


# --------------------------------------------------------------------------
# F3 时间参数归一化
# --------------------------------------------------------------------------
class TestF3TimeCoercion(_TempMF):
    """add/update/supersede 时间参数接受 datetime / ISO（v6.9.5 F3）。"""

    def test_add_accepts_iso_string(self):
        entry = self.mf.add("ttl probe", expires_at="2030-01-01T00:00:00Z")
        self.assertIsNotNone(entry)
        r = self.mf.search("ttl probe")
        self.assertTrue(r.chunks, "未过期条目必须可召回")

    def test_add_accepts_datetime_object(self):
        future = datetime.now(timezone.utc) + timedelta(days=30)
        entry = self.mf.add("datetime probe", expires_at=future)
        self.assertIsNotNone(entry)

    def test_expired_hidden_from_search(self):
        self.mf.add("expired secret", expires_at="2020-01-01T00:00:00Z")
        self.mf.add("live secret")
        hits = [c.content for c in self.mf.search("secret").chunks]
        self.assertNotIn("expired secret", hits)
        self.assertIn("live secret", hits)

    def test_garbage_time_raises_clean_valueerror(self):
        with self.assertRaises(ValueError) as ctx:
            self.mf.add("bad", expires_at="next tuesday")
        self.assertIn("expires_at", str(ctx.exception))

    def test_bool_rejected(self):
        with self.assertRaises(ValueError):
            self.mf.add("bad", expires_at=True)

    def test_update_and_supersede_accept_iso(self):
        e = self.mf.add("bt probe")
        self.mf.update(e.id, valid_from="2020-01-01")
        new_id = self.mf.supersede(e.id, "bt probe v2", valid_from="2030-01-01")
        self.assertIsNotNone(new_id)
        # 当前时间下旧事实已让位（valid_from 2030 的新事实尚未生效）
        hits = [c.content for c in self.mf.search("bt probe").chunks]
        self.assertNotIn("bt probe v2", hits)


# --------------------------------------------------------------------------
# 面级不变量守护（本版本 fuzz 审计蒸馏）
# --------------------------------------------------------------------------
class TestInvariants(_TempMF):
    """搜索永不召回已删除条目；更新后旧词不再命中；分页一致。"""

    def test_no_ghost_after_delete_and_update(self):
        ids = [self.mf.add("ghost probe %d xylophone" % i).id for i in range(4)]
        self.mf.delete(ids[1])
        for c in self.mf.search("ghost probe").chunks:
            self.assertNotEqual(c.memory_id, ids[1])
        self.mf.update(ids[2], content="totally different xylophone")
        for c in self.mf.search("ghost probe 2").chunks:
            self.assertNotEqual(c.memory_id, ids[2])
        self.assertTrue(any(c.memory_id == ids[2]
                            for c in self.mf.search("xylophone").chunks))

    def test_pagination_windows_are_consistent(self):
        for i in range(23):
            self.mf.add("page consistency %d" % i)
        all_ids = [e.id for e in self.mf.storage.list_memories()]
        stitched = []
        off = 0
        while True:
            page = [e.id for e in self.mf.storage.list_memories(limit=7, offset=off)]
            stitched.extend(page)
            if len(page) < 7:
                break
            off += 7
        self.assertEqual(stitched, all_ids)

    def test_search_never_raises_on_adversarial_query(self):
        for i in range(3):
            self.mf.add("adversarial content %d" % i)
        for q in ['"', "'", " OR 1=1", "NEAR(a b)", "(", "a AND", "%LIKE%",
                  "不存在xyz", "", "🌗 emoji", "cjk 中文"]:
            try:
                self.mf.search(q)
            except Exception as e:  # pragma: no cover
                self.fail("search(%r) raised %s: %s" % (q, type(e).__name__, e))


if __name__ == "__main__":
    unittest.main()
