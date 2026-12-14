# -*- coding: utf-8 -*-
"""v6.9.11 导入/导出一致性修复的回归测试。

外部审计报告（基于 bbfce55）复现的 7 个数据迁移缺陷，全部按「导出 →
导入 → 逐字段比对」的往返（round-trip）方式守护：

1. Bug 001  JSON 导入丢失 bi-temporal 有效窗口（valid_from/valid_to）。
2. Bug 002  JSON 导入写死 metadata={}，自定义元数据静默丢失。
3. Bug 003  CSV 导入 skip_duplicates 完全未生效，重复导入无限堆积。
4. Bug 004  JSON/CSV 跨库重复导入产生重复记忆（ID 由存储层重新生成，
            仅按原始 ID 判重挡不住；现以 metadata["_source_id"] 幂等）。
5. Bug 005  CSV 导入不恢复 memory_type，代码型记忆被静默改回 TEXT。
6. Bug 006  含英文逗号的标签经 CSV 往返被拆成多个（导出改 JSON 数组，
            导入兼容旧版逗号拼接格式）。
7. Bug 007  JSON 导入 skip/dedup/failed 路径经 continue 跳过进度回调，
            进度条永远到不了 100%（回调移入 finally）。
"""
import json

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig, MemoryType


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


def _by_content(m, content):
    hits = [e for e in m.storage.list_memories(limit=1000)
            if e.content == content]
    assert len(hits) == 1
    return hits[0]


class TestJsonRoundTrip:
    def test_valid_window_preserved(self, tmp_path, mf):
        mf.add("时间窗口记忆", valid_from=1700000000.0,
               valid_to=2000000000.0, expires_at=2000000000.0)
        p = str(tmp_path / "exp.json")
        mf.export_json(p)
        dst = _fresh(tmp_path)
        try:
            dst.import_json(p)
            e = _by_content(dst, "时间窗口记忆")
            assert e.valid_from == 1700000000.0
            assert e.valid_to == 2000000000.0
            assert e.expires_at == 2000000000.0  # 此前已保留，守护不回退
        finally:
            dst.close()

    def test_metadata_preserved(self, tmp_path, mf):
        mf.add("元数据记忆", metadata={"name": "demo", "lang": "mixed"})
        p = str(tmp_path / "exp.json")
        mf.export_json(p)
        dst = _fresh(tmp_path)
        try:
            dst.import_json(p)
            e = _by_content(dst, "元数据记忆")
            assert e.metadata.get("name") == "demo"
            assert e.metadata.get("lang") == "mixed"
        finally:
            dst.close()

    def test_cross_db_reimport_is_idempotent(self, tmp_path, mf):
        mf.add("跨库记忆")
        p = str(tmp_path / "exp.json")
        mf.export_json(p)
        dst = _fresh(tmp_path)
        try:
            s1 = dst.import_json(p)
            s2 = dst.import_json(p)
            s3 = dst.import_json(p)
            assert s1["imported"] == 1
            assert s2["imported"] == 0 and s2["skipped"] == 1
            assert s3["imported"] == 0 and s3["skipped"] == 1
            assert len(dst.storage.list_memories(limit=1000)) == 1
        finally:
            dst.close()

    def test_source_id_dedup_can_be_disabled(self, tmp_path, mf):
        mf.add("不去重记忆")
        p = str(tmp_path / "exp.json")
        mf.export_json(p)
        dst = _fresh(tmp_path)
        try:
            assert dst.import_json(p, skip_duplicates=False)["imported"] == 1
            assert dst.import_json(p, skip_duplicates=False)["imported"] == 1
            assert len(dst.storage.list_memories(limit=1000)) == 2
        finally:
            dst.close()

    def test_progress_callback_fires_on_skip(self, tmp_path, mf):
        """Bug 007：全部 skip 时回调仍须触达到 (1, 1)。"""
        mf.add("已存在的记忆")
        p = str(tmp_path / "exp.json")
        mf.export_json(p)
        calls = []
        stats = mf.import_json(p, progress_callback=lambda d, t: calls.append((d, t)))
        assert stats["skipped"] == 1
        assert calls == [(1, 1)]

    def test_progress_callback_fires_on_failure(self, tmp_path):
        """Bug 007：failed 路径（非字符串 content）同样不得吞回调。"""
        mf = _fresh(tmp_path, "fail.db")
        try:
            p = tmp_path / "bad.json"
            p.write_text(json.dumps({"memories": [
                {"content": 123}, {"content": "好的"}]}), encoding="utf-8")
            calls = []
            stats = mf.import_json(str(p),
                                   progress_callback=lambda d, t: calls.append((d, t)))
            assert stats["failed"] == 1 and stats["imported"] == 1
            assert calls == [(2, 2)]
        finally:
            mf.close()

    def test_non_dict_metadata_is_dropped_not_crash(self, tmp_path):
        mf = _fresh(tmp_path, "meta.db")
        try:
            p = tmp_path / "weird.json"
            p.write_text(json.dumps({"memories": [
                {"id": "aa" * 32, "content": "奇怪元数据",
                 "metadata": "not-a-dict"}]}),
                encoding="utf-8")
            stats = mf.import_json(str(p))
            assert stats["imported"] == 1
            e = _by_content(mf, "奇怪元数据")
            assert e.metadata.get("_source_id")  # 源 ID 仍记录
            assert "name" not in e.metadata
        finally:
            mf.close()


class TestCsvRoundTrip:
    def test_skip_duplicates_rejects_reimport(self, tmp_path, mf):
        """Bug 003：skip_duplicates=True 时同库重复导入必须 skipped=1。"""
        mf.add("测试记忆")
        p = str(tmp_path / "one.csv")
        mf.export_csv(p)
        stats = mf.import_csv(p, skip_duplicates=True)
        assert stats == {"imported": 0, "skipped": 1,
                         "failed": 0, "deduped": 0}
        assert len(mf.storage.list_memories(limit=1000)) == 1

    def test_cross_db_reimport_is_idempotent(self, tmp_path, mf):
        """Bug 003 + 004：CSV 跨库导入同样幂等。"""
        mf.add("跨库 CSV 记忆")
        p = str(tmp_path / "x.csv")
        mf.export_csv(p)
        dst = _fresh(tmp_path, "csvdst.db")
        try:
            s1 = dst.import_csv(p)
            s2 = dst.import_csv(p)
            assert s1["imported"] == 1
            assert s2["imported"] == 0 and s2["skipped"] == 1
            assert len(dst.storage.list_memories(limit=1000)) == 1
        finally:
            dst.close()

    def test_memory_type_preserved(self, tmp_path, mf):
        """Bug 005：memory_type 不再被静默改回 TEXT。"""
        mf.add("代码记忆", memory_type=MemoryType.CODE)
        p = str(tmp_path / "x.csv")
        mf.export_csv(p)
        dst = _fresh(tmp_path, "mt.db")
        try:
            dst.import_csv(p)
            assert _by_content(dst, "代码记忆").memory_type == MemoryType.CODE
        finally:
            dst.close()

    def test_tags_with_comma_round_trip(self, tmp_path, mf):
        """Bug 006：含英文逗号的标签不再被拆分。"""
        mf.add("标签记忆", tags=["北京,上海"])
        p = str(tmp_path / "x.csv")
        mf.export_csv(p)
        dst = _fresh(tmp_path, "tags.db")
        try:
            dst.import_csv(p)
            assert _by_content(dst, "标签记忆").tags == ["北京,上海"]
        finally:
            dst.close()

    def test_legacy_comma_tags_still_import(self, tmp_path, mf):
        """Bug 006 兼容面：旧版 CSV（逗号拼接）导入行为不变。"""
        p = tmp_path / "legacy.csv"
        p.write_text(
            "id,content,category,tags,privacy,importance,memory_type,layer,"
            "access_count,created_at,updated_at\n"
            ",旧格式记忆,general,\"甲,乙\",INTERNAL,MEDIUM,TEXT,"
            "short_term,0,0,0\n",
            encoding="utf-8-sig")
        dst = _fresh(tmp_path, "legacy.db")
        try:
            stats = dst.import_csv(str(p))
            assert stats["imported"] == 1
            assert _by_content(dst, "旧格式记忆").tags == ["甲", "乙"]
        finally:
            dst.close()

    def test_formula_guard_tab_prefix_stripped(self, tmp_path):
        """导出对 = 开头内容加 Tab 前缀防公式注入，导入侧须剥掉还原。"""
        mf = _fresh(tmp_path, "formula.db")
        try:
            mf.add("=1+1 危险内容")
            p = str(tmp_path / "f.csv")
            mf.export_csv(p)
            dst = _fresh(tmp_path, "formula_dst.db")
            try:
                dst.import_csv(p)
                assert _by_content(dst, "=1+1 危险内容").content == "=1+1 危险内容"
            finally:
                dst.close()
        finally:
            mf.close()
