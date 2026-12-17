# v6.9.15「记忆就是文件」契约测试
# ================================
# FileWorkspace：DB ↔ Markdown 双向同步、带坐标检索、派生重建。
# 三条设计约定逐条钉住：
#   1. 文件是事实源（frontmatter 字段完整、纯 Markdown 也能进来）
#   2. 检索返回片段 + 文件路径 + 行号（绝对行号，与编辑器一致）
#   3. 索引只是派生状态（库清空后 rebuild 从文件还原）

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig
from mindforge.core.file_workspace import (
    SnippetRef, _dump_frontmatter, parse_frontmatter)


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "src.db"), encrypted=False))
    yield m
    m.close()


@pytest.fixture()
def ws(mf, tmp_path):
    return mf.open_file_workspace(str(tmp_path / "ws"))


class TestFrontmatter:
    def test_round_trip_scalars(self):
        meta = {"id": "abc'123", "title": "hello: world", "pinned": True,
                "valid_from": 1700000000.0, "tags": [], "layer": "work"}
        text = _dump_frontmatter(meta) + "\n\n正文\n"
        got, body_start, body = parse_frontmatter(text)
        assert got["id"] == "abc'123"
        assert got["title"] == "hello: world"
        assert got["pinned"] is True
        assert got["valid_from"] == 1700000000.0
        assert got["tags"] == []
        assert got["layer"] == "work"
        assert body == ["正文"]

    def test_round_trip_tag_list(self):
        meta = {"tags": ["a b", "中文,标签", "x'y"]}
        text = _dump_frontmatter(meta)
        got, _s, _b = parse_frontmatter(text)
        assert got["tags"] == ["a b", "中文,标签", "x'y"]

    def test_no_frontmatter_is_plain_body(self):
        got, body_start, body = parse_frontmatter("just text\nline2")
        assert got == {}
        assert body == ["just text", "line2"]

    def test_unclosed_fence_is_plain_body(self):
        got, _s, body = parse_frontmatter("---\nid: x\nno closing")
        assert got == {}

    def test_missing_keys_omitted_not_crash(self):
        got, _s, _b = parse_frontmatter("---\nid: x\n---\nbody")
        assert got["id"] == "x"


class TestMirror:
    def test_mirror_writes_parseable_markdown(self, mf, ws):
        mf.add("部署方案第一行\n第二行", category="ops", tags=["deploy"])
        r = ws.mirror()
        assert r["written"] == 1
        p = ws.root / ws._id_map[list(ws._id_map)[0]]
        text = p.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        meta, _s, body = parse_frontmatter(text)
        assert meta["category"] == "ops"
        assert meta["tags"] == ["deploy"]
        assert "\n".join(body) == "部署方案第一行\n第二行"

    def test_mirror_is_idempotent(self, mf, ws):
        mf.add("记忆 A", category="c1")
        mf.add("记忆 B", category="c2")
        ws.mirror()
        r2 = ws.mirror()
        assert r2["written"] == 0
        assert r2["unchanged"] == 2

    def test_mirror_removes_file_of_deleted_memory(self, mf, ws):
        e = mf.add("将被删除的记忆")
        ws.mirror()
        p = ws.root / ws._id_map[e.id]
        assert p.exists()
        mf._storage.delete_memory(e.id, hard_delete=True)
        r = ws.mirror()
        assert r["removed"] == 1
        assert not p.exists()

    def test_workspace_rejects_non_dir_root(self, mf, tmp_path):
        f = tmp_path / "afile"
        f.write_text("x")
        with pytest.raises(ValueError):
            mf.open_file_workspace(str(f))


class TestSync:
    def test_external_edit_is_absorbed(self, mf, ws):
        mf.add("原始内容", category="ops", tags=["t1"])
        ws.mirror()
        p = ws.root / ws._id_map[list(ws._id_map)[0]]
        text = p.read_text(encoding="utf-8")
        p.write_text(text.replace("原始内容", "用户改过的内容"),
                     encoding="utf-8")
        s = ws.sync()
        assert s["updated"] == 1
        entry = mf._storage.get_memory(list(ws._id_map)[0])
        assert entry.content == "用户改过的内容"

    def test_plain_markdown_imports_then_idempotent(self, mf, ws):
        (ws.root / "notes").mkdir()
        (ws.root / "notes" / "plain.md").write_text(
            "密码学作业周三交\n", encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 1
        # 回写后文件应有 frontmatter 且带 id
        text = (ws.root / "notes" / "plain.md").read_text(encoding="utf-8")
        assert text.startswith("---\n")
        s2 = ws.sync()
        assert s2["imported"] == 0
        assert s2["unchanged"] == 1

    def test_fm_without_id_imports(self, mf, ws):
        (ws.root / "with-fm.md").write_text(
            "---\ncategory: notes\ntags:\n  - handwritten\n---\n\n内容\n",
            encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 1
        entries = mf._storage.list_memories(limit=100)
        assert len(entries) == 1
        assert entries[0].category == "notes"

    def test_empty_body_file_is_ignored(self, mf, ws):
        (ws.root / "blank.md").write_text("---\nid: x\n---\n\n\n",
                                          encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 0


class TestRebuild:
    def test_rebuild_restores_from_files(self, mf, ws):
        mf.add("记忆 一", category="ops", tags=["a"])
        mf.add("记忆 二\n多行内容", category="life")
        ws.mirror()
        # 索引/库坏了：全部硬删
        for e in list(mf._storage.list_memories(limit=1000)):
            mf._storage.delete_memory(e.id, hard_delete=True)
        assert len(mf._storage.list_memories(limit=1000)) == 0
        rb = ws.rebuild()
        assert rb["imported"] == 2
        # 内容与标签都从文件还原
        got = {x.content: x for x in mf._storage.list_memories(limit=1000)}
        assert "记忆 一" in got and "记忆 二\n多行内容" in got
        assert got["记忆 一"].tags == ["a"]

    def test_rebuild_without_force_keeps_existing(self, mf, ws):
        mf.add("已存在")
        ws.mirror()
        rb = ws.rebuild()
        assert rb["imported"] == 0

    def test_search_after_rebuild_returns_coordinates(self, mf, ws):
        mf.add("部署方案：先跑 lint\n然后打 tag", category="ops")
        ws.mirror()
        for e in list(mf._storage.list_memories(limit=1000)):
            mf._storage.delete_memory(e.id, hard_delete=True)
        ws.rebuild()
        sr = ws.search("部署方案 lint")
        assert sr.refs and sr.refs[0].path
        assert sr.refs[0].start_line >= 1


class TestSearchCoordinates:
    def test_search_returns_path_and_absolute_lines(self, mf, ws):
        mf.add("第一行内容\n第二行有部署关键词\n第三行", category="ops")
        ws.mirror()
        sr = ws.search("部署")
        assert sr.refs and sr.refs[0].path
        ref = sr.refs[0]
        # 绝对行号：与整文件行对齐（编辑器 vim 行号语义）
        whole = (ws.root / ref.path).read_text(
            encoding="utf-8").split("\n")
        assert ref.snippet.split("\n")[0] in whole[ref.start_line - 1]
        assert ref.end_line >= ref.start_line

    def test_search_outside_workspace_memory_gets_empty_path(self, mf, tmp_path):
        mf.add("没进镜像的记忆", category="x")
        ws2 = mf.open_file_workspace(str(tmp_path / "ws2"))
        sr = ws2.search("没进镜像")
        assert sr.refs and sr.refs[0].path == ""


class TestExpand:
    def test_expand_window_and_bounds(self, mf, ws):
        body = [f"line {i}" for i in range(1, 41)]
        mf.add("\n".join(body), category="big")
        ws.mirror()
        sr = ws.search("line 30")
        ref = sr.refs[0]
        # 锚点取文件里 "line 30" 所在的绝对行号（编辑器语义）
        whole = (ws.root / ref.path).read_text(encoding="utf-8").split("\n")
        anchor = next(i + 1 for i, t in enumerate(whole)
                      if t == "line 30")
        ex = ws.expand(ref.path, anchor, before=2, after=3)
        assert not ex.get("error")
        nums = [w["n"] for w in ex["window"]]
        assert nums == [anchor - 2, anchor - 1, anchor,
                        anchor + 1, anchor + 2, anchor + 3]
        assert ex["window"][2]["text"] == "line 30"
        assert ex["has_more_before"] and ex["has_more_after"]
        # search 坐标与文件内容对齐（绝对行号）
        assert ref.snippet.split("\n")[0] in whole[ref.start_line - 1]

    def test_expand_rejects_path_escape(self, ws):
        assert "error" in ws.expand("../outside.md", 1)
        assert "error" in ws.expand("/etc/passwd", 1)
        assert "error" in ws.expand("no-such.md", 1)

    def test_expand_rejects_bad_line(self, mf, ws):
        mf.add("内容")
        ws.mirror()
        rel = list(ws._id_map.values())[0]
        assert "error" in ws.expand(rel, "abc")


class TestSnippetRef:
    def test_as_dict_contract(self):
        ref = SnippetRef(memory_id="m1", path="a/b.md", start_line=2,
                         end_line=4, snippet="x", score=0.9,
                         category="ops")
        d = ref.as_dict()
        assert set(d) == {"memory_id", "path", "start_line", "end_line",
                          "snippet", "score", "category"}
        assert d["start_line"] == 2
