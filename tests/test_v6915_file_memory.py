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


class TestV6915Bugfixes:
    """v6.9.15 全面查 bug 后的回归钉子（5 处修复，逐处对钉）。"""

    def test_expand_rejects_symlink_escape(self, mf, ws, tmp_path):
        # 修复前：startswith 字符串前缀匹配，同级目录名（root 同名的
        # 更长目录）可绕过检查；symlink 指向工作区外必须被拒绝
        mf.add("内部记忆")
        ws.mirror()
        outside = tmp_path / "ws-secret"
        outside.mkdir()
        (outside / "leak.md").write_text("机密\n", encoding="utf-8")
        link = ws.root / "innocent.md"
        try:
            link.symlink_to(outside / "leak.md")
        except OSError:
            pytest.skip("当前环境不支持 symlink")
        assert "error" in ws.expand("innocent.md", 1)

    def test_sync_rebinds_file_after_frontmatter_id_lost(self, mf, ws):
        # 修复前：frontmatter id 被误删 → sync 重复导入一条新记忆
        mf.add("绑定记忆", category="ops", tags=["t1"])
        ws.mirror()
        fid = list(ws._id_map)[0]
        p = ws.root / ws._id_map[fid]
        text = p.read_text(encoding="utf-8")
        # 用户误删了 frontmatter 里的 id 行
        p.write_text(
            "\n".join(ln for ln in text.split("\n")
                      if not ln.startswith("id:")),
            encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 0
        ids = {e.id for e in mf._storage.list_memories(limit=100)}
        assert ids == {fid}          # 没有产生重复记忆
        assert p.read_text(encoding="utf-8").startswith("---\n")
        meta, _s, _b = parse_frontmatter(p.read_text(encoding="utf-8"))
        assert meta["id"] == fid     # id 已被写回

    def test_sync_import_dedupes_rel_binding(self, mf, ws):
        # 导入新文件后同一 rel 只能绑定一个 id
        (ws.root / "fresh.md").write_text("新文件内容\n", encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 1
        rels = list(ws._id_map.values())
        assert rels.count("fresh.md") == 1

    def test_mirror_removes_stale_same_id_copy(self, mf, ws):
        # 修复前：同 id 的文件被复制到另一路径、sync 收编后，map 只认
        # 一个路径，另一份同 id 副本此前会永久残留
        mf.add("会复制的记忆", category="ops")
        ws.mirror()
        fid = list(ws._id_map)[0]
        orig = ws.root / ws._id_map[fid]
        copy = ws.root / "ops" / "copy.md"
        copy.write_text(orig.read_text(encoding="utf-8"), encoding="utf-8")
        s = ws.sync()                # 两份都"未变"，map 指向其一
        assert s["updated"] == 0
        ws.mirror()                  # 陈旧副本应被清掉
        md_files = [p for p in ws.root.rglob("*.md")
                    if ".mindforge" not in p.parts]
        assert len(md_files) == 1    # 全工作区只剩一份
        assert str(md_files[0].relative_to(ws.root)).replace("\\", "/") \
            == ws._id_map[fid]

    def test_sync_absorbs_frontmatter_field_edits(self, mf, ws):
        # 修复前：只收编正文/tags/category，frontmatter 其余字段改动
        # 被无视且会被 mirror 回滚
        e = mf.add("字段收编记忆", category="ops", tags=["t1"])
        ws.mirror()
        p = ws.root / ws._id_map[e.id]
        text = p.read_text(encoding="utf-8")
        # 用户只改 frontmatter：置顶 + 加星 + 改 importance，正文不动
        edited = text.replace("importance: 'MEDIUM'", "importance: 'HIGH'") \
                     .replace("pinned: false", "pinned: true") \
                     .replace("starred: false", "starred: true")
        assert edited != text
        p.write_text(edited, encoding="utf-8")
        s = ws.sync()
        assert s["updated"] == 1
        entry = mf._storage.get_memory(e.id)
        assert str(getattr(entry.importance, "value",
                           entry.importance)).lower() == "high"
        assert entry.pinned is True and entry.starred is True
        # mirror 后字段落回文件（updated_at 变更会触发重写）
        ws.mirror()
        meta, _s, _b = parse_frontmatter(p.read_text(encoding="utf-8"))
        assert meta["pinned"] is True and meta["starred"] is True
        assert meta["importance"] == "HIGH"

    def test_rebuild_rewrites_frontmatter_with_category_tags(self, mf, ws):
        # 修复前：纯 Markdown 经 rebuild 导入后，frontmatter 只剩 id，
        # category/tags 丢失
        (ws.root / "plain.md").write_text(
            "重建前正文\n", encoding="utf-8")
        s = ws.sync()
        assert s["imported"] == 1
        entry_id = list(ws._id_map)[0]
        mf._storage.delete_memory(entry_id, hard_delete=True)
        rb = ws.rebuild()
        assert rb["imported"] == 1
        meta, _s, _b = parse_frontmatter(
            (ws.root / "plain.md").read_text(encoding="utf-8"))
        assert meta["category"] == "general"
        assert meta["id"] == list(ws._id_map)[0]

    def test_corrupt_workspace_map_degrades_gracefully(self, mf, ws):
        # workspace-map.json 损坏（崩溃/半截 JSON）→ 新实例空 map 启动
        # 不抛异常，带 id 的文件仍能经 frontmatter 重新绑定
        mf.add("损坏恢复记忆", category="ops")
        ws.mirror()
        fid = list(ws._id_map)[0]
        ws._map_path.write_text('{"broken', encoding="utf-8")
        ws2 = mf.open_file_workspace(str(ws.root))
        assert ws2._id_map == {}
        s = ws2.sync()
        assert s["imported"] == 0     # 靠 frontmatter id 重新绑定
        assert ws2._id_map.get(fid) is not None
        assert not (ws.root / ".mindforge" / "workspace-map.json.tmp").exists()

    def test_crlf_content_survives_mirror_sync_untouched(self, mf, ws):
        # v6.9.18-bugfix：read_text 的 universal-newlines 此前把 \r\n
        # 翻译成 \n，mirror → sync 一轮就把库里的 CRLF 内容静默改写。
        # 保真读取（newline=""）后：文件往返零变异、完全幂等。
        e = mf.add("第一行\r\n第二行\r\n", category="ops")
        ws.mirror()
        s = ws.sync()
        assert s["updated"] == 0      # 不把 CRLF 当外部编辑
        assert mf._storage.get_memory(e.id).content == "第一行\r\n第二行\r\n"
        assert ws.mirror()["written"] == 0   # 文件比较也零重写

    def test_trailing_newline_not_stripped_from_db(self, mf, ws):
        # v6.9.18-bugfix：mirror 写文件时剥尾随 \n 是排版规范化，
        # 但 sync 此前把它当「外部编辑」回写库——尾随换行被静默删除。
        # 现比较取尾随宽容：库内容原样保留，mirror/sync 幂等。
        e = mf.add("abc\n\n\n", category="ops")
        ws.mirror()
        s = ws.sync()
        assert s["updated"] == 0
        assert mf._storage.get_memory(e.id).content == "abc\n\n\n"
        assert ws.mirror()["written"] == 0

    def test_windows_crlf_external_edit_absorbed_cleanly(self, mf, ws):
        # v6.9.18-CI-fix：Windows 编辑器以 CRLF 落盘（\n → \r\n）。
        # 保真读取后 \r 不得污染库内容：真实编辑收编为 LF 规范正文。
        mf.add("原始内容", category="ops", tags=["t1"])
        ws.mirror()
        fid = list(ws._id_map)[0]
        p = ws.root / ws._id_map[fid]
        text = p.read_text(encoding="utf-8")
        edited = text.replace("原始内容", "用户改过的内容").replace(
            "\n", "\r\n")
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(edited)
        s = ws.sync()
        assert s["updated"] == 1
        content = mf._storage.get_memory(fid).content
        assert content == "用户改过的内容"
        assert "\r" not in content

    def test_pure_crlf_relay_is_not_an_edit(self, mf, ws):
        # 纯换行风格差异（LF → CRLF 全文翻译）不算外部编辑：
        # 库内容零触碰，mirror 重写时规范回 LF
        mf.add("只有换行差异", category="ops")
        ws.mirror()
        fid = list(ws._id_map)[0]
        p = ws.root / ws._id_map[fid]
        raw = p.read_text(encoding="utf-8")
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(raw.replace("\n", "\r\n"))
        s = ws.sync()
        assert s["updated"] == 0
        assert mf._storage.get_memory(fid).content == "只有换行差异"
