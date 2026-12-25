"""v6.9.28 回归：fuzzy_search(candidate_limit<=0) 公开入口不限候选语义。

钉死普通候选路径在 candidate_limit<=0 时使用 LIMIT -1 OFFSET ?（SQLite 语法合法），
避免裸 OFFSET ? 触发 sqlite3.OperationalError。
"""
import os
import shutil
import tempfile
import unittest

from mindforge.core.encryption import EncryptionEngine
from mindforge.core.storage import StorageEngine


class TestFuzzyUnlimitedCandidateLimit(unittest.TestCase):
    def _run_case(self, st: StorageEngine) -> None:
        ids = []
        for i in range(8):
            entry = st.add_memory(f"unlimited-anchor-{i} 候选不限回归短语 alpha{i}")
            ids.append(entry.id)
        # candidate_limit=0 表示不限：应扫描全部候选且不标记截断
        hits = st.fuzzy_search("unlimited-anchor", limit=20, threshold=0.2, candidate_limit=0)
        self.assertEqual(st._last_fuzzy_meta.get("candidate_limit"), 0)
        self.assertEqual(st._last_fuzzy_meta.get("candidates_scanned"), 8)
        self.assertFalse(st._last_fuzzy_meta.get("candidate_truncated"))
        self.assertGreaterEqual(len(hits), 8)
        # 负数同样按不限处理；带 offset 分页时不语法报错且跳过前 3 个候选
        hits_off = st.fuzzy_search("unlimited-anchor", limit=20, threshold=0.2,
                                   candidate_limit=-5, offset=3)
        self.assertEqual(st._last_fuzzy_meta.get("candidates_scanned"), 5)
        self.assertFalse(st._last_fuzzy_meta.get("candidate_truncated"))
        self.assertTrue(hits_off)

    def test_plain_db_unlimited_candidate_limit(self):
        tmp = tempfile.mkdtemp(prefix="mf-unlim-plain-")
        try:
            st = StorageEngine(db_path=os.path.join(tmp, "plain.db"), encrypted=False)
            try:
                self._run_case(st)
            finally:
                st.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_encrypted_db_unlimited_candidate_limit(self):
        tmp = tempfile.mkdtemp(prefix="mf-unlim-enc-")
        try:
            eng, _ = EncryptionEngine.from_password("UnlimitedTestPass!2026", os.urandom(16))
            st = StorageEngine(db_path=os.path.join(tmp, "enc.db"),
                               encryption=eng, encrypted=True)
            try:
                self._run_case(st)
            finally:
                st.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
