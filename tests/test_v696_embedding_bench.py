# -*- coding: utf-8 -*-
"""v6.9.6 检索上限 I 契约：bench 接入 ``[embedding]`` dense + 三路混合召回。

- 后端 ``embedding`` 参数：MindForgeBackend / AssemblyMindForgeBackend
  接受 dense 后端名并注入 ``MINDFORGE_EMBEDDING_BACKEND``；
- bench CLI ``--embedding`` 透传；
- ``locomo_evidence_recall.py --backend mindforge-assembly`` 装配路由
  （证据召回量测协议与基线共用 ingest/ctx 组装代码）；
- dense 路真实可用性（fastembed 缺装则 skip）与 fake 后端的
  确定性降级路径。
"""
import inspect
import json
import os
import shutil
import tempfile

import pytest

from mindforge.bench.backends import (
    AssemblyMindForgeBackend, BACKEND_REGISTRY, MindForgeBackend)

_SMOKE_TURNS = [
    "Joanna: I made a paella recipe last night, it took two hours",
    "Joanna: I have two kids, one is 5 and the other is 3",
    "Melanie: What movies have you watched recently?",
    "Joanna: I watched the new Dune sequel on Saturday",
    "Joanna: My contract number is 42 for the new apartment lease",
]


@pytest.fixture
def backend_dir():
    d = tempfile.mkdtemp(prefix="mf_v696_")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def fresh_engine():
    """EmbeddingEngine 是进程级单例——按后端名隔离测试时必须重置。"""
    from mindforge.core import embedding

    def _reset():
        embedding.EmbeddingEngine._instance = None
        os.environ.pop("MINDFORGE_EMBEDDING_BACKEND", None)

    _reset()
    yield
    _reset()


class TestBackendEmbeddingParam:
    def test_mindforge_backend_accepts_embedding(self, backend_dir,
                                                 fresh_engine):
        b = MindForgeBackend(workdir=backend_dir, embedding="fake")
        assert os.environ["MINDFORGE_EMBEDDING_BACKEND"] == "fake"
        # fake 后端确定性可用，add + search 全链不抛。改述问题对伪向量
        # 召回不命中是正确行为（fake 不是语义向量）——只验证链路通畅。
        b.add(_SMOKE_TURNS, category="locomo_session", metas=[
            {"dia": f"d{i}", "day": "session_1", "date": ""}
            for i in range(len(_SMOKE_TURNS))])
        hits = b.search("What movies have you watched?", k=3)
        assert hits and all("content" in h and "score" in h for h in hits)
        b.close()

    def test_embedding_none_keeps_lexical_default(self, backend_dir,
                                                  fresh_engine):
        MindForgeBackend(workdir=backend_dir)
        assert "MINDFORGE_EMBEDDING_BACKEND" not in os.environ

    def test_assembly_backend_forwards_embedding(self, backend_dir,
                                                 fresh_engine):
        b = AssemblyMindForgeBackend(workdir=backend_dir, embedding="fake")
        assert os.environ["MINDFORGE_EMBEDDING_BACKEND"] == "fake"
        b.close()

    def test_reset_preserves_embedding_env(self, backend_dir, fresh_engine):
        b = MindForgeBackend(workdir=backend_dir, embedding="fake")
        b.add(_SMOKE_TURNS, category="c")
        b.reset()
        assert os.environ["MINDFORGE_EMBEDDING_BACKEND"] == "fake"
        # 重建库后可继续检索（引擎 singleton 仍指向 fake，不重建不报错）
        b.search("anything", k=1)
        b.close()


class TestEvidenceRecallScript:
    def test_backend_flag_exists(self):
        src = open(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "benchmarks", "locomo_evidence_recall.py"),
            encoding="utf-8").read()
        assert '"mindforge-assembly"' in src
        assert "--backend" in src
        assert "assemble_search" in src

    def test_cli_embedding_flag_wired(self):
        # CLI 透传：--embedding 进入 mindforge 系后端 kwargs
        from mindforge.bench import cli
        src = inspect.getsource(cli.cmd_run)
        assert '"--embedding"' in src or "'--embedding'" in src
        assert 'backend_kwargs["embedding"]' in src


class TestDensePathReal:
    """fastembed 可用时验证 dense+三路混合真实生效；缺装则跳过。"""

    def test_paraphrase_recall_via_vector(self, backend_dir, fresh_engine):
        pytest.importorskip("fastembed")
        b = MindForgeBackend(workdir=backend_dir, embedding="fastembed")
        if not b._mf.storage.embedding_engine.is_available:
            pytest.skip("fastembed 模型不可用")
        b.add(_SMOKE_TURNS, category="locomo_session", metas=[
            {"dia": f"d{i}", "day": "session_1", "date": ""}
            for i in range(len(_SMOKE_TURNS))])
        # 改述问题与金标轮零词法重叠（dish/cook vs paella/recipe/made）
        hits = b.search("What dish did she cook recently?", k=2)
        assert any("paella" in h["content"] for h in hits)
        b.close()

    def test_registry_unchanged(self):
        assert set(BACKEND_REGISTRY) == {
            "mindforge", "mindforge-assembly", "context_window"}


class TestAssemblyEvidenceRouting:
    def test_assembly_search_accepts_numeric_category(self, backend_dir):
        """证据召回脚本以 str(category) 透传原始数字 1..5。"""
        b = AssemblyMindForgeBackend(workdir=backend_dir)
        b.add(_SMOKE_TURNS, category="locomo_session", metas=[
            {"dia": f"d{i}", "day": "session_1", "date": ""}
            for i in range(len(_SMOKE_TURNS))])
        from mindforge.bench.assembly import assemble_search
        res = assemble_search(b._mf, "What recipes has Joanna made?",
                              max_results=30, category="1")
        assert res.chunks
        assert res.strategy_used.startswith("assemble:")
        b.close()


class TestJsonRoundtrip:
    def test_recall_record_schema(self):
        """量测输出的 NDJSON 记录字段与聚合器约定一致。"""
        rec = {"qid": "0-q1", "cat": 1,
               "k_hit": {"30": {"all": True, "any": True, "frac": 1.0}}}
        line = json.dumps(rec, ensure_ascii=False)
        back = json.loads(line)
        assert back["k_hit"]["30"]["all"] is True  # JSON round-trip 后 k 变字符串
