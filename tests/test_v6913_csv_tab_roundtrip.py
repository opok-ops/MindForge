# v6.9.13 修复回归测试
# ====================
# 1) CSV Tab 前缀往返无损：v6.9.11 的 _csv_unsafe 无条件剥一个前导 Tab，
#    内容真实以 Tab 开头（或 Tab 后跟 = + - @）的记忆经 CSV 往返被误剥。
#    v6.9.13 改为：导出对真实前导 Tab 转义（双 Tab），导入按
#    「Tab+特殊字符」或「双 Tab」条件剥离——全部 case 无损，
#    且对 v6.9.11 及更早的导出文件向后兼容。

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "src.db"), encrypted=False))
    yield m
    m.close()


def _fresh(tmp_path, name="dst.db"):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / name), encrypted=False))
    return m


def _contents(m):
    return [e.content for e in m.storage.list_memories(limit=1000)]


class TestCsvTabRoundTrip:
    CONTENTS = [
        "\tleading-tab content",      # 真实前导 Tab（v6.9.11 误剥）
        "\t=formula-after-tab",       # Tab 后跟 = （v6.9.11 误剥）
        "\t\ttab-tab-eq",             # 双 Tab 开头内容
        "=1+1 formula",               # 公式注入内容（防护前缀，原有行为）
        "+sum", "-dash", "@at",       # 其余特殊字符前缀
        "plain content",              # 普通内容不受影响
    ]

    def test_tab_initial_content_round_trip(self, tmp_path, mf):
        for c in self.CONTENTS:
            mf.add(c)
        p = str(tmp_path / "r.csv")
        mf.export_csv(p)
        dst = _fresh(tmp_path, "dst.db")
        try:
            dst.import_csv(p, dedup_threshold=0.0)
            got = _contents(dst)
            for c in self.CONTENTS:
                assert got.count(c) == 1, f"丢失/变形: {c!r} in {got!r}"
        finally:
            dst.close()

    def test_import_strips_formula_prefix_only(self, tmp_path, mf):
        """导入侧只剥「公式防护前缀」，真实 Tab 原样保留。"""
        mf.add("\tleading-tab content")
        mf.add("=1+1 formula")
        p = str(tmp_path / "r.csv")
        mf.export_csv(p)
        dst = _fresh(tmp_path, "dst.db")
        try:
            dst.import_csv(p, dedup_threshold=0.0)
            assert _contents(dst).count("\tleading-tab content") == 1
            assert _contents(dst).count("=1+1 formula") == 1
        finally:
            dst.close()

    def test_legacy_export_file_still_imports(self, tmp_path):
        """向后兼容：旧版（≤6.9.11）导出的「Tab+公式」单元格照常还原。"""
        legacy = (
            "id,content,category,tags,privacy,importance,memory_type,"
            "layer,access_count,created_at,updated_at\n"
            ',"\t=1+1 formula",general,[],PUBLIC,MEDIUM,TEXT,work,0,0,0\n'
            ',"\tx tabbed",general,[],PUBLIC,MEDIUM,TEXT,work,0,0,0\n'
        )
        p = tmp_path / "legacy.csv"
        p.write_text(legacy, encoding="utf-8-sig")
        dst = _fresh(tmp_path, "legacy_dst.db")
        try:
            dst.import_csv(str(p), dedup_threshold=0.0)
            got = _contents(dst)
            # 旧格式「Tab+特殊字符」= 公式防护前缀 → 照旧剥掉
            assert "=1+1 formula" in got
            # 旧格式真实 Tab 内容（旧导入会误剥）→ 新导入原样保留
            assert "\tx tabbed" in got
        finally:
            dst.close()
