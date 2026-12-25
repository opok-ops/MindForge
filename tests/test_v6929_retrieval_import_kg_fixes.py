# -*- coding: utf-8 -*-
"""v6.9.29 回归测试：检索去重/压缩掩蔽、导入原始时间戳、KG 三项缺陷与 meta/加密标志真实性。"""
import copy
import time
from types import SimpleNamespace

import pytest

from mindforge import MindForge
from mindforge.core.encryption import EncryptionEngine
from mindforge.core.query import QueryEngine
from mindforge.core.types import MemoryConfig
from mindforge.modules.importer import _build_memory_payload, import_chat_history
from mindforge.modules.knowledge_graph import KnowledgeGraph


@pytest.fixture
def mf_plain(tmp_path):
    mf = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "m.db"), encrypted=False,
        auto_load_plugins=False))
    yield mf
    mf.close()


def _ids(result):
    return [c.memory_id for c in result.chunks]


# ---------------------------------------------------------------------------
# Task 1: B-11 压缩掩蔽 + B-1 补盲去重键/压缩过滤
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mark_which", ["first", "second"])
def test_b11_compressed_source_never_masks_survivor_all_three_paths(mf_plain, mark_which):
    content = "quokka astronomy budget planning session"
    e1 = mf_plain.add(content)
    e2 = mf_plain.add(content)
    target, survivor = (e1, e2) if mark_which == "first" else (e2, e1)
    assert mf_plain.update(target.id, metadata={"compressed_into": "summary-doc-1"})
    stored_t = mf_plain._storage.get_memory(target.id)
    assert (stored_t.metadata or {}).get("compressed_into") == "summary-doc-1"

    # 1) QueryEngine.search 直接路径
    qe = mf_plain._query
    assert isinstance(qe, QueryEngine)
    r_qe = qe.search("quokka astronomy budget", max_results=10,
                     min_relevance=0.05, use_embedding=False)
    qe_ids = _ids(r_qe)
    assert survivor.id in qe_ids
    assert target.id not in qe_ids
    assert qe_ids.count(survivor.id) == 1

    # 2) MindForge.search 门面路径
    r_mf = mf_plain.search("quokka astronomy budget", max_results=10,
                           min_relevance=0.05, use_embedding=False)
    mf_ids = _ids(r_mf)
    assert survivor.id in mf_ids
    assert target.id not in mf_ids

    # 3) search_broad 门面路径
    r_broad = mf_plain.search_broad("quokka astronomy budget", max_results=10,
                                    min_relevance=0.05, use_embedding=False)
    b_ids = _ids(r_broad)
    assert survivor.id in b_ids
    assert target.id not in b_ids


def test_b1_fill_candidates_dedup_and_compressed_filter(mf_plain, monkeypatch):
    qe = mf_plain._query
    main_entry = mf_plain.add("qzxwvmainterm shared body")
    dup_entry = mf_plain.add("unrelated graph tail filler about llamas")
    comp_entry = mf_plain.add(
        "graph compressed source about llamas",
        metadata={"compressed_into": "sum-9"},
    )
    fresh_fill = mf_plain.add("fresh graph tail about llamas")

    # 让 dup_entry 在主路 score_map 之外（模拟只在图补盲候选中出现），
    # 但读取时内容恰与主路命中 main_entry 相同，精准检验主/补盲键类型一致性。
    orig_get_memory = mf_plain._storage.get_memory

    def patched_get_memory(mid, *args, **kwargs):
        ent = orig_get_memory(mid, *args, **kwargs)
        if ent is not None and mid == dup_entry.id:
            ent = copy.copy(ent)
            ent.content = main_entry.content
        return ent

    monkeypatch.setattr(mf_plain._storage, "get_memory", patched_get_memory)
    monkeypatch.setattr(
        qe, "_graph_candidates",
        lambda query, **kw: [
            (comp_entry.id, 0.6, "graph"),
            (dup_entry.id, 0.5, "graph"),
            (fresh_fill.id, 0.4, "graph"),
        ],
    )

    res = qe.search("qzxwvmainterm", max_results=10,
                    min_relevance=0.1, use_embedding=False)
    ids = _ids(res)
    assert main_entry.id in ids
    # 同内容补盲候选与主路去重（修复前 str 查 int 集合恒 False，会重复返回）
    assert dup_entry.id not in ids
    # 补盲候选带 compressed_into 必须过滤，不得补回
    assert comp_entry.id not in ids
    # 正常补盲候选仍能补入
    assert fresh_fill.id in ids
    contents = [c.content for c in res.chunks]
    assert contents.count(main_entry.content) == 1


# ---------------------------------------------------------------------------
# Task 2: B-2 原始时间戳保留
# ---------------------------------------------------------------------------

def test_b2_chatgpt_import_preserves_zero_and_historical_ts(tmp_path):
    mf = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "imp.db"), encrypted=False,
        auto_load_plugins=False))
    try:
        payload = {
            "mapping": {
                "a": {"message": {"author": {"role": "user"},
                                  "content": {"parts": ["我住在上海做后端开发"]},
                                  "create_time": 0.0}},
                "b": {"message": {"author": {"role": "assistant"},
                                  "content": {"parts": ["了解"]},
                                  "create_time": 50.0}},
                "c": {"message": {"author": {"role": "user"},
                                  "content": {"parts": ["我喜欢周末去爬山徒步"]},
                                  "create_time": 100.0}},
            }
        }
        before = time.time()
        stats = import_chat_history(mf, payload)
        after = time.time()
        assert stats["success"] is True
        assert stats["imported"] == 2

        memories = mf._storage.list_memories(limit=20)
        by_content = {m.content: m.created_at for m in memories}
        assert by_content["我住在上海做后端开发"] == 0.0
        assert by_content["我喜欢周末去爬山徒步"] == 100.0
        # 确实不是导入时刻
        assert not (before - 1.0 <= by_content["我住在上海做后端开发"] <= after + 1.0)
    finally:
        mf.close()


def test_b2_mindforge_add_created_at_and_validation(tmp_path):
    db_path = str(tmp_path / "add_ts.db")
    mf = MindForge(config=MemoryConfig(
        db_path=db_path, encrypted=False, auto_load_plugins=False))
    try:
        e0 = mf.add("ts zero entry", created_at=0.0)
        e1 = mf.add("ts float entry", created_at=123456789.25)
        assert e0.created_at == 0.0
        assert e1.created_at == 123456789.25
        # 不传时保持默认当前时间
        e_now = mf.add("default ts entry")
        assert abs(e_now.created_at - time.time()) < 5.0
        with pytest.raises(ValueError):
            mf.add("bad ts", created_at=float("nan"))
        with pytest.raises(ValueError):
            mf.add("bad ts inf", created_at=float("inf"))
    finally:
        mf.close()

    # 重开引擎确认磁盘持久化时间戳不丢
    mf2 = MindForge(config=MemoryConfig(
        db_path=db_path, encrypted=False, auto_load_plugins=False))
    try:
        assert mf2._storage.get_memory(e0.id).created_at == 0.0
        assert mf2._storage.get_memory(e1.id).created_at == 123456789.25
    finally:
        mf2.close()


def test_b2_payload_invalid_ts_fallback_now():
    payloads = _build_memory_payload(
        [{"role": "user", "text": "我喜欢摄影旅行", "ts": None}],
        platform="chatgpt",
    )
    assert len(payloads) == 1
    assert abs(payloads[0]["created_at"] - time.time()) < 5.0


# ---------------------------------------------------------------------------
# Task 3: KG B-3 / B-4 / B-8
# ---------------------------------------------------------------------------

def test_b3_entity_type_new_and_upgrade_persist_across_reopen(tmp_path):
    from mindforge.core.storage import StorageEngine

    db_path = str(tmp_path / "kg.db")
    st = StorageEngine(db_path=db_path, encrypted=False)
    try:
        kg = KnowledgeGraph(storage=st, auto_load=True)
        # 场景 1：process_memory 新建实体首次落库即具体类型
        kg.process_memory("m-tech-1", "Python and Docker are popular tools.")
        new_kg = KnowledgeGraph(storage=st, auto_load=True)
        e_py = next(e for e in new_kg.entities.values() if e.name == "python")
        assert e_py.entity_type == "technology"

        # 场景 2：先落 general 再升级，UPDATE 写回 SQLite
        kg.add_entity("rust", entity_type="general")
        kg.process_memory("m-tech-2", "rust is used for systems programming")
        row = st._get_conn().execute(
            "SELECT entity_type FROM knowledge_graph WHERE entity = ?",
            ("rust",)).fetchone()
        assert row[0] == "technology"
    finally:
        st.close()

    # 完全关闭底层连接后重开 StorageEngine + KG 验证持久化
    st2 = StorageEngine(db_path=db_path, encrypted=False)
    try:
        kg2 = KnowledgeGraph(storage=st2, auto_load=True)
        types = {e.name: e.entity_type for e in kg2.entities.values()}
        assert types.get("python") == "technology"
        assert types.get("rust") == "technology"
    finally:
        st2.close()


def test_b4_find_path_multiplies_edge_weights(tmp_path):
    st_path = str(tmp_path / "kg_path.db")
    from mindforge.core.storage import StorageEngine
    st = StorageEngine(db_path=st_path, encrypted=False)
    try:
        kg = KnowledgeGraph(storage=st)
        kg.add_entity("Alpha", "person")
        kg.add_entity("Beta", "person")
        kg.add_entity("Gamma", "person")
        kg.add_relation("Alpha", "Beta", "friend_of", weight=2.0)
        kg.add_relation("Beta", "Gamma", "friend_of", weight=3.0)

        p1 = kg.find_path("Alpha", "Beta")
        assert p1 is not None
        assert p1.total_weight == pytest.approx(2.0)
        assert p1.total_weight != 1.0

        p2 = kg.find_path("Alpha", "Gamma")
        assert p2 is not None
        assert p2.total_weight == pytest.approx(6.0)
    finally:
        st.close()


def test_b8_entity_matching_word_boundary_exact_and_longest():
    kg = KnowledgeGraph(storage=None)
    # AI 不误配 OPENAI
    assert kg._find_matching_entity("OPENAI released a new model", ["ai"]) is None
    assert kg._find_matching_entity("AI is changing software", ["ai", "openai"]) == "ai"
    # alice / go 不子串误配
    assert kg._find_matching_entity("Alicia met Bob", ["alice", "alicia"]) == "alicia"
    assert kg._find_matching_entity("Google announced TPU", ["go"]) is None
    assert kg._find_matching_entity("Google announced TPU", ["go", "google"]) == "google"

    # 精确相等优先于子串/词边界候选
    assert kg._find_matching_entity("ai", ["ai", "ai lab"]) == "ai"
    # 非精确文本多候选按最长优先，与列表顺序无关
    assert kg._find_matching_entity("san francisco trip", ["san", "san francisco"]) == "san francisco"
    assert kg._find_matching_entity("san francisco trip", ["san francisco", "san"]) == "san francisco"
    # 中文实体仍可子串匹配
    assert kg._find_matching_entity("我在上海生活", ["上海"]) == "上海"
    # 空输入安全
    assert kg._find_matching_entity("", ["alice"]) is None


def test_b8_process_memory_no_dirty_relation_binding():
    kg = KnowledgeGraph(storage=None)
    kg.add_entity("alice", "person")
    rels = kg.extract_relations("Alicia met Pamela yesterday", ["alice", "alicia", "pamela"])
    for subj, _rtype, obj in rels:
        assert subj != "alice"
        assert obj != "alice"


# ---------------------------------------------------------------------------
# Task 4: search_broad meta 真实性 + _set_encryption 同步标志
# ---------------------------------------------------------------------------

def test_search_broad_meta_single_vs_rrf_and_legacy_fused(mf_plain, monkeypatch):
    # 非空单路直接返回（召回充足）不虚标 rrf
    for i in range(6):
        mf_plain.add(f"nebula project milestone {i}")
    single = mf_plain.search_broad("nebula project milestone", max_results=4,
                                   fusion_strategy="rrf", use_embedding=False)
    assert len(single.chunks) >= 2  # >= max_results // 2，提前返回单路
    assert single.retrieval_meta["fusion_applied"] is False
    assert single.retrieval_meta["fusion_strategy"] == "single"

    # 走 RRF 合并返回：fusion_strategy=rrf, fusion_applied=True
    def fake_search(query, **kwargs):
        from mindforge.core.query import MemoryChunk, RecallResult
        rows = {
            "orig": [MemoryChunk(memory_id="B", content="b", category="g",
                                 relevance_score=0.9, layer=None),
                     MemoryChunk(memory_id="A", content="a", category="g",
                                 relevance_score=0.8, layer=None)],
            "rw1": [MemoryChunk(memory_id="A", content="a", category="g",
                                relevance_score=0.95, layer=None),
                    MemoryChunk(memory_id="C", content="c", category="g",
                                relevance_score=0.7, layer=None)],
        }.get(query, [])
        return RecallResult(chunks=rows, total_found=len(rows), query_time_ms=0.1,
                            strategy_used="fake", token_estimate=1)

    class FakeExp:
        def __init__(self, **kwargs):
            pass

        def expand(self, q):
            return SimpleNamespace(rewrites=["rw1"], expanded_terms=[])

    monkeypatch.setattr(mf_plain, "search", fake_search)
    mf_plain._module_registry.register("query_expander_cls", lambda: FakeExp)
    mf_plain._module_registry.reset("query_expander_cls")
    try:
        rrf_res = mf_plain.search_broad("orig", max_results=10, fusion_strategy="rrf")
        assert _ids(rrf_res) == ["A", "B", "C"]
        assert rrf_res.retrieval_meta["fusion_strategy"] == "rrf"
        assert rrf_res.retrieval_meta["fusion_applied"] is True

        leg_res = mf_plain.search_broad("orig", max_results=10, fusion_strategy="legacy")
        assert leg_res.retrieval_meta["fusion_strategy"] == "legacy"
        assert leg_res.retrieval_meta["fusion_applied"] is False
    finally:
        from mindforge.core.module_defaults import default_module_factories
        mf_plain._module_registry.register(
            "query_expander_cls",
            default_module_factories()["query_expander_cls"])
        mf_plain._module_registry.reset("query_expander_cls")


def test_search_broad_final_fallback_single_meta(mf_plain, monkeypatch):
    # rewrites 为空时最终落回 res：非空标 single + fusion_applied=False
    def fake_search(query, **kwargs):
        from mindforge.core.query import MemoryChunk, RecallResult
        return RecallResult(
            chunks=[MemoryChunk(memory_id="X", content="x", category="g",
                                relevance_score=0.8, layer=None)],
            total_found=1, query_time_ms=0.1, strategy_used="fake", token_estimate=1)

    class EmptyExp:
        def __init__(self, **kwargs):
            pass

        def expand(self, q):
            return SimpleNamespace(rewrites=[], expanded_terms=[])

    monkeypatch.setattr(mf_plain, "search", fake_search)
    mf_plain._module_registry.register("query_expander_cls", lambda: EmptyExp)
    mf_plain._module_registry.reset("query_expander_cls")
    out = mf_plain.search_broad("orig", max_results=10, fusion_strategy="rrf")
    assert _ids(out) == ["X"]
    assert out.retrieval_meta["fusion_strategy"] == "single"
    assert out.retrieval_meta["fusion_applied"] is False


def test_set_encryption_syncs_encrypted_flag(tmp_path):
    from mindforge.core.storage import StorageEngine

    st_plain = StorageEngine(db_path=str(tmp_path / "plain.db"),
                             encryption=None, encrypted=False)
    try:
        assert st_plain.encrypted is False
        st_plain._set_encryption(None)
        assert st_plain.encrypted is False
    finally:
        st_plain.close()

    # 加密引擎关闭/开启切换时 self.encrypted 同步翻转（在独立引擎测试）
    st_enc = StorageEngine(db_path=str(tmp_path / "enc.db"),
                           encryption=None, encrypted=False)
    try:
        eng, _salt = EncryptionEngine.from_password("test-password-123")
        st_enc._set_encryption(eng)
        assert st_enc.encrypted is True
        st_enc._set_encryption(None)
        assert st_enc.encrypted is False
    finally:
        st_enc.close()
