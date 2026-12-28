# -*- coding: utf-8 -*-
"""v6.9.28 Archi 线测试：core→modules 分层 AST 守卫、标准 RRF 与 mypy 扩面。"""
import ast
import math
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from mindforge.core.fusion import reciprocal_rank_fusion
from mindforge.core.mindforge import MindForge, ModuleRegistry
from mindforge.core.ports import (
    ModuleDefaultsPort,
    ModuleRegistryPort,
    RankedFusionPort,
)
from mindforge.core.query import MemoryChunk, RecallResult
from mindforge.core.types import MemoryConfig


REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = REPO_ROOT / "mindforge" / "core"


def _import_targets_for_file(path: Path, tree: ast.AST) -> list:
    """解析 AST 中所有 import（含函数内与相对导入）的绝对模块目标。

    ``from X import a, b`` 同时产出 ``X`` 与 ``X.a``、``X.b``，确保
    ``from mindforge import modules`` 也能被识别为 ``mindforge.modules``。
    """
    rel = path.relative_to(REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        pkg_parts = parts[:-1]
    else:
        pkg_parts = parts[:-1]

    targets = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(pkg_parts) - (node.level - 1)
                if keep < 0:
                    base = ""
                else:
                    base_parts = pkg_parts[:keep]
                    base = ".".join(base_parts)
            else:
                base = node.module or ""
            if node.module or node.level == 0:
                if base:
                    targets.append((node.lineno, base))
            for alias in node.names:
                full = f"{base}.{alias.name}" if base else alias.name
                targets.append((node.lineno, full))
    return targets


class TestLayeringASTGuard:
    def test_core_direct_modules_imports_zero_outside_whitelist(self):
        violations = []
        whitelist_imports = 0
        core_files = sorted(CORE_DIR.rglob("*.py"))
        assert len(core_files) >= 15
        for py_file in core_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for lineno, mod in _import_targets_for_file(py_file, tree):
                is_modules = mod == "mindforge.modules" or mod.startswith("mindforge.modules.")
                if not is_modules:
                    continue
                if py_file.name == "module_defaults.py" and py_file.parent == CORE_DIR:
                    whitelist_imports += 1
                else:
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}:{mod}")
        assert violations == [], f"非白名单 core 文件仍存在 modules 导入: {violations}"
        assert whitelist_imports > 0, "白名单装配文件应承载全部 modules 懒导入"

    def test_ast_resolver_catches_varied_import_forms(self):
        fake_file = CORE_DIR / "sub" / "fake_layer_probe.py"
        src = (
            "import mindforge.modules.privacy\n"
            "from mindforge.modules import connectors\n"
            "from mindforge import modules\n"
            "from ...modules import privacy as p\n"
            "from ... import modules\n"
            "def inner():\n"
            "    from mindforge.modules.v6 import v6_status\n"
        )
        tree = ast.parse(src)
        pairs = _import_targets_for_file(fake_file, tree)
        assert len(pairs) >= 6
        targets = {m for _ln, m in pairs}
        assert "mindforge.modules.privacy" in targets
        assert "mindforge.modules.connectors" in targets
        assert "mindforge.modules.v6" in targets

    def test_ports_import_boundary_pure_typing(self):
        ports_file = CORE_DIR / "ports.py"
        tree = ast.parse(ports_file.read_text(encoding="utf-8"))
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    top_imports.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                top_imports.add((node.module or "__future__").split(".")[0])
        assert top_imports <= {"__future__", "typing"}, f"ports 顶层导入越界: {top_imports}"

        for _lineno, mod in _import_targets_for_file(ports_file, tree):
            for forbidden in ("mindforge.modules", "mindforge.core.storage",
                              "mindforge.core.mindforge"):
                assert not (mod == forbidden or mod.startswith(forbidden + ".")), mod

        for proto in (ModuleRegistryPort, ModuleDefaultsPort, RankedFusionPort):
            assert getattr(proto, "_is_runtime_protocol", False) is False

    def test_default_module_factories_is_lazy_and_complete(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT)
        code = (
            "import sys\n"
            "from mindforge.core.module_defaults import default_module_factories\n"
            "before = {k for k in sys.modules if k.startswith('mindforge.modules')}\n"
            "factories = default_module_factories()\n"
            "after = {k for k in sys.modules if k.startswith('mindforge.modules')}\n"
            "leaked = sorted(after - before)\n"
            "assert not leaked, f'factory table construction triggered imports: {leaked}'\n"
            "assert len(factories) >= 40, len(factories)\n"
            "cls = factories['query_expander_cls']()\n"
            "from mindforge.modules.hybrid_search import QueryExpander\n"
            "assert cls is QueryExpander\n"
            "print('LAZY_OK', len(factories))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        assert "LAZY_OK" in proc.stdout

    def test_embedding_connectors_via_module_defaults(self, monkeypatch):
        from mindforge.core import module_defaults
        from mindforge.modules import connectors as real_conn
        assert module_defaults.get_connectors_module() is real_conn
        from mindforge.core.embedding import HTTPBackend
        b = HTTPBackend(api_url="http://127.0.0.1:9/embed")
        # 回环地址默认放行（原 SSRF 语义不变）
        b._validate_endpoint("http://127.0.0.1:9/embed")

    def test_registry_class_symbol_vs_cached_instance_semantics(self, tmp_path):
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "layer.db"), encrypted=False, auto_load_plugins=False))
        try:
            # 类符号在注册表中缓存，但每次实例化仍是新对象
            cls1 = mf._mod("skill_extractor_cls")
            cls2 = mf._mod("skill_extractor_cls")
            assert cls1 is cls2
            s1 = cls1(min_cluster_size=2)
            s2 = cls1(min_cluster_size=2)
            assert s1 is not s2

            # 原有实例缓存语义保留，且写回原属性
            kg1 = mf._module_registry.get("knowledge_graph")
            kg2 = mf._module_registry.get("knowledge_graph")
            assert kg1 is kg2 and mf._kg is kg1

            # 工厂重注册 + reset 后门面立即走新装配（证明不经旧 import 旁路）
            mf._module_registry.register("v6_status_func", lambda: (lambda: {"patched": True}))
            mf._module_registry.reset("v6_status_func")
            assert mf.v6_status() == {"patched": True}
            mf._module_registry.reset("v6_status_func")
        finally:
            mf.close()

    def test_module_registry_and_ports_protocol_conformance(self):
        reg = ModuleRegistry()
        reg.register("x", lambda: object())
        assert reg.get("x") is reg.get("x")
        reg.reset("x")
        assert reg.get("x") is reg.get("x")
        # Protocol 仅静态契约（非 runtime_checkable），核对方法面存在即可
        for attr in ("register", "get", "reset"):
            assert callable(getattr(ModuleRegistryPort, attr))
            assert callable(getattr(reg, attr))
        assert callable(RankedFusionPort.__call__)


@pytest.fixture
def mf_plain(tmp_path):
    mf = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "rrf.db"), encrypted=False, auto_load_plugins=False))
    yield mf
    mf.close()


class TestRRFPureFunction:
    def test_exact_formula_and_order(self):
        lists = {
            "tfidf": ["x", "y", "z"],
            "vector": ["y", "w"],
        }
        out = reciprocal_rank_fusion(lists, k=60.0)
        by_id = {o.item_id: o for o in out}
        assert math.isclose(by_id["x"].score, 1 / 61)
        assert math.isclose(by_id["y"].score, 1 / 62 + 1 / 61)
        assert math.isclose(by_id["z"].score, 1 / 63)
        assert math.isclose(by_id["w"].score, 1 / 62)
        assert [o.item_id for o in out] == ["y", "x", "w", "z"]
        assert by_id["y"].ranks == {"tfidf": 2, "vector": 1}
        assert set(by_id["y"].contributions) == {"tfidf", "vector"}

    def test_weights_missing_routes_and_duplicate_in_single_route(self):
        out = reciprocal_rank_fusion(
            {"a": ["m1", "m2", "m2"], "b": ["m2"], "empty": []},
            k=10.0, weights=[2.0, 0.5, 100.0])
        by_id = {o.item_id: o for o in out}
        # m2 在第一路只计首次名次 2（不是名次 3）
        assert by_id["m2"].ranks["a"] == 2
        assert math.isclose(by_id["m1"].score, 2.0 / 11)
        assert math.isclose(by_id["m2"].score, 2.0 / 12 + 0.5 / 11)
        assert "empty" not in by_id["m1"].ranks

    def test_tuple_payload_and_tie_break_deterministic(self):
        # 两条互不相交的列表，首元素分数与 best_rank 完全相同 → item_id 字典序决胜
        out1 = reciprocal_rank_fusion({"z_src": ["b"], "a_src": ["a"]}, k=60)
        out2 = reciprocal_rank_fusion({"a_src": ["a"], "z_src": ["b"]}, k=60)
        assert [o.item_id for o in out1] == ["a", "b"]
        assert [o.item_id for o in out2] == ["a", "b"]

        tagged = reciprocal_rank_fusion(
            {"r1": [("m1", "payload-1"), ("m2", "p2")]},
            k=60)
        assert tagged[0].payload == "payload-1"
        assert tagged[0].best_rank == 1

    @pytest.mark.parametrize("bad_k", [0, -1, -0.5, float("nan"), float("inf")])
    def test_invalid_k_rejected(self, bad_k):
        with pytest.raises(ValueError):
            reciprocal_rank_fusion([["a"]], k=bad_k)

    def test_invalid_weights_rejected(self):
        with pytest.raises(ValueError):
            reciprocal_rank_fusion([["a"], ["b"]], weights=[1.0])
        with pytest.raises(ValueError):
            reciprocal_rank_fusion([["a"]], weights=[-1.0])


def _chunk(mid: str, score: float = 0.5) -> MemoryChunk:
    return MemoryChunk(
        memory_id=mid, content=f"content of {mid}", relevance_score=score)


class TestFusionFacadeIntegration:
    def test_config_defaults_and_keyword_only_compat(self, monkeypatch):
        monkeypatch.delenv("MINDFORGE_FUSION_STRATEGY", raising=False)
        monkeypatch.delenv("MINDFORGE_RRF_K", raising=False)
        cfg = MemoryConfig(db_path="./x.db", key_file=None, encrypted=False)
        assert cfg.encrypted is False
        assert cfg.fusion_strategy == "rrf"
        assert cfg.rrf_k == 60.0

    def test_strategy_and_k_resolution_precedence(self, mf_plain, monkeypatch):
        monkeypatch.setenv("MINDFORGE_FUSION_STRATEGY", "legacy")
        monkeypatch.setenv("MINDFORGE_RRF_K", "42")
        assert mf_plain._resolve_fusion_options() == ("legacy", 42.0)
        assert mf_plain._resolve_fusion_options("rrf", 15) == ("rrf", 15.0)
        monkeypatch.delenv("MINDFORGE_FUSION_STRATEGY")
        monkeypatch.delenv("MINDFORGE_RRF_K")
        assert mf_plain._resolve_fusion_options() == (
            mf_plain.config.fusion_strategy, mf_plain.config.rrf_k)
        # 入口级默认边界：主检索走 config（默认 rrf），多查询入口默认 legacy
        assert mf_plain._resolve_fusion_options(
            use_config_default=False) == ("legacy", mf_plain.config.rrf_k)
        assert mf_plain.search_multi(["a"], fusion_strategy="legacy").retrieval_meta["fusion_strategy"] == "legacy"
        for bad in ("bogus",):
            with pytest.raises(ValueError):
                mf_plain.search_multi(["a"], fusion_strategy=bad)
        for bad_k in (0, -3, float("nan")):
            with pytest.raises(ValueError):
                mf_plain.search_broad("a", fusion_strategy="rrf", rrf_k=bad_k)

    def test_search_multi_legacy_vs_rrf_dedup_and_order(self, mf_plain, monkeypatch):
        # 子查询 1: [B, A]；子查询 2: [A, C]
        # legacy 首见序 = [B, A, C]；RRF A = 1/61+1/62 最高，B=1/61，C=1/62
        mapping = {
            "q1": [_chunk("B", 0.9), _chunk("A", 0.8)],
            "q2": [_chunk("A", 0.95), _chunk("C", 0.7)],
        }
        single_calls = []

        def fake_search(q, max_results=3, **kwargs):
            single_calls.append((q, kwargs.get("fusion_strategy")))
            return RecallResult(
                chunks=[_chunk(c.memory_id, c.relevance_score) for c in mapping[q]],
                total_found=len(mapping[q]), query_time_ms=0.1,
                strategy_used="fake", token_estimate=1)

        monkeypatch.setattr(mf_plain, "search", fake_search)
        leg = mf_plain.search_multi(["q1", "q2"], fusion_strategy="legacy")
        rrf = mf_plain.search_multi(["q1", "q2"], fusion_strategy="rrf", rrf_k=60.0)
        assert isinstance(leg, RecallResult) and isinstance(rrf, RecallResult)
        assert [c.memory_id for c in leg.chunks] == ["B", "A", "C"]
        assert [c.relevance_score for c in leg.chunks] == [0.9, 0.8, 0.7]
        assert [c.memory_id for c in rrf.chunks] == ["A", "B", "C"]
        scores = [c.relevance_score for c in rrf.chunks]
        assert scores == sorted(scores, reverse=True)
        # 不修改子路返回的原 chunk 对象，浅拷贝写 RRF 分
        assert mapping["q1"][0].relevance_score == 0.9
        assert rrf.retrieval_meta["fusion_strategy"] == "rrf"
        assert rrf.retrieval_meta["rrf_k"] == 60.0
        assert "A" in rrf.retrieval_meta["fusion_details"]
        assert leg.retrieval_meta["fusion_strategy"] == "legacy"
        # 单路检索入参未收到融合策略参数（单路本身不变）
        assert all(sc is None for _q, sc in single_calls)

    def test_search_broad_rrf_switch_and_meta(self, mf_plain, monkeypatch):
        def fake_search(query, max_results=10, **kwargs):
            rows = {
                "orig": [_chunk("B", 0.9), _chunk("A", 0.8)],
                "rw1": [_chunk("A", 0.95), _chunk("C", 0.7)],
            }.get(query, [_chunk("Z", 0.4)])
            return RecallResult(
                chunks=rows, total_found=len(rows), query_time_ms=0.1,
                strategy_used="fake", token_estimate=1)

        class FakeExp:
            def __init__(self, **kwargs):
                pass

            def expand(self, q):
                return SimpleNamespace(rewrites=["rw1"], expanded_terms=[],
                                       to_dict=lambda: {"rewrites": ["rw1"]})

        monkeypatch.setattr(mf_plain, "search", fake_search)
        mf_plain._module_registry.register("query_expander_cls", lambda: FakeExp)
        mf_plain._module_registry.reset("query_expander_cls")

        leg = mf_plain.search_broad("orig", max_results=10, fusion_strategy="legacy")
        rrf = mf_plain.search_broad("orig", max_results=10, fusion_strategy="rrf")
        assert [c.memory_id for c in leg.chunks] == ["B", "A", "C"]
        assert [c.memory_id for c in rrf.chunks] == ["A", "B", "C"]
        assert rrf.retrieval_meta["fusion_strategy"] == "rrf"
        assert leg.retrieval_meta["fusion_strategy"] == "legacy"

    def test_split_defaults_multi_legacy_vs_main_rrf(self, mf_plain):
        # 默认环境变量清空时：直接 search_multi 默认 legacy（保留 query-priority 与标签）
        r_multi = mf_plain.search_multi(["alpha", "beta"], fusion_strategy="legacy")
        assert r_multi.strategy_used == "multi:2queries"
        r_multi_implicit = mf_plain.search_multi(["alpha", "beta"])
        assert r_multi_implicit.strategy_used == "multi:2queries"
        assert r_multi_implicit.retrieval_meta["fusion_strategy"] == "legacy"
        # search_enhanced 与 search_broad 默认 rrf（写进 retrieval_meta）
        r_enh = mf_plain.search_enhanced("alpha", rerank=False)
        assert r_enh["retrieval_meta"]["fusion_strategy"] == "rrf"
        r_broad = mf_plain.search_broad("alpha", max_results=5)
        assert r_broad.retrieval_meta["fusion_strategy"] == "rrf"

    def test_search_enhanced_real_db_and_rerank(self, mf_plain):
        mf_plain.add("Project Apollo launch budget approved in March", category="work")
        mf_plain.add("Apollo budget review meeting on Friday", category="work")
        mf_plain.add("Unrelated lunch recipe with tomatoes", category="life")

        for strategy in ("legacy", "rrf"):
            out = mf_plain.search_enhanced(
                "Apollo budget", max_results=5, rerank=False,
                fusion_strategy=strategy, rrf_k=55.0)
            assert out["retrieval_meta"]["fusion_strategy"] == strategy
            assert out["retrieval_meta"]["rrf_k"] == 55.0
            ids = [c["memory_id"] for c in out["chunks"]]
            assert len(ids) == len(set(ids))
            assert len(ids) <= 5

        rr = mf_plain.search_enhanced(
            "Apollo budget", max_results=5, rerank=True, fusion_strategy="rrf")
        assert isinstance(rr["reranked"], list)
        assert rr["retrieval_meta"]["fusion_strategy"] == "rrf"


class TestMypyExpansionConfig:
    def test_mypy_ini_covers_at_least_nine_modules_without_relaxation(self):
        text = (REPO_ROOT / "mypy.ini").read_text(encoding="utf-8")
        non_comment = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("#"))
        assert "disable_error_code" not in non_comment
        assert "ignore_errors = True" not in text
        files_section = text.split("files =", 1)[1]
        files = [p.strip() for p in files_section.replace("\n", " ").split(",") if p.strip()]
        assert len(files) >= 9
        for required in ("mindforge/core/lang.py", "mindforge/core/ports.py",
                         "mindforge/core/fusion.py", "mindforge/core/query.py"):
            assert required in files
        for f in files:
            assert (REPO_ROOT / f).is_file(), f
