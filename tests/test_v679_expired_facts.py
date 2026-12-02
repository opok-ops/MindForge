# -*- coding: utf-8 -*-
"""v6.7.9 回归契约：已作废 / 尚未生效的事实不得被当前检索召回。

背景（主张审计发现的真实 bug）：supersede / conflict reconcile 会关闭旧事实
的有效窗口（valid_to=now），但 search 主路径此前不过滤 bi-temporal 窗口——
旧事实关窗后仍被当现状召回，与「不拿已作废的事糊弄你」的产品主张不符。
v6.7.9 在 query.search 的结果构建点与补盲点加 _fact_current 过滤；
历史查询（valid_at as-of）与版本/审计保留不受影响。
"""
import shutil
import tempfile
import time
import unittest

from mindforge import MindForge


def _make_mf(encrypted=False):
    tmp = tempfile.mkdtemp(prefix="mf_v679_")
    mf = MindForge(db_path=tmp + "/memory.db", encrypted=encrypted)
    if encrypted:
        mf.init_with_password("testpassword123")
    return mf, tmp


class TestExpiredFactsHidden(unittest.TestCase):

    def setUp(self):
        self.mf, self.tmp = _make_mf()

    def tearDown(self):
        self.mf.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_expired_valid_to_hidden_from_search(self):
        now = time.time()
        e = self.mf.add("旧合同 HT-2025-0001 已作废", valid_to=now - 100)
        res = self.mf.search("旧合同 HT-2025-0001", use_embedding=False)
        self.assertNotIn(e.id, [c.memory_id for c in res.chunks])

    def test_future_valid_from_hidden_from_search(self):
        now = time.time()
        e = self.mf.add("下季度才生效的价格政策", valid_from=now + 3600)
        res = self.mf.search("价格政策", use_embedding=False)
        self.assertNotIn(e.id, [c.memory_id for c in res.chunks])

    def test_unbounded_fact_still_recallable(self):
        e = self.mf.add("用户喜欢猫", category="preferences")
        res = self.mf.search("用户喜欢什么", use_embedding=False)
        self.assertIn(e.id, [c.memory_id for c in res.chunks])

    def test_supersede_old_absent_new_present_in_search(self):
        old = self.mf.add("公司总部在北京", category="fact")
        new_id = self.mf.supersede(old.id, "公司总部在上海")
        res = self.mf.search("公司总部", use_embedding=False)
        ids = [c.memory_id for c in res.chunks]
        self.assertIn(new_id, ids)
        self.assertNotIn(old.id, ids)

    def test_as_of_history_preserved(self):
        now = time.time()
        e = self.mf.add("历史事实：驻北京", valid_to=now - 10)
        past = self.mf.valid_at(timestamp=now - 50)
        self.assertIn(e.id, [x.id for x in past])
        current = self.mf.valid_at()
        self.assertNotIn(e.id, [x.id for x in current])

    def test_temporal_path_respects_expiry(self):
        # 过期事实带日期锚：temporal 路会召回它，结果构建点必须滤掉
        e = self.mf.add("2026-05-01 签订旧合同 HT-OLD", valid_to=time.time() - 10)
        res = self.mf.search("2026-05-01 的合同", use_embedding=False)
        self.assertNotIn(e.id, [c.memory_id for c in res.chunks])


class TestExpiredFactsEncrypted(unittest.TestCase):

    def test_encrypted_expired_hidden(self):
        mf, tmp = _make_mf(encrypted=True)
        try:
            e = mf.add("加密库已作废事实 XQ-9", valid_to=time.time() - 10)
            res = mf.search("XQ-9", use_embedding=False)
            self.assertNotIn(e.id, [c.memory_id for c in res.chunks])
        finally:
            mf.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()