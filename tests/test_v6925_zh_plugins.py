# -*- coding: utf-8 -*-
"""v6.9.25 契约：中文语义扩展 + 插件生态 v1。

三组契约：
1. 中文语义词表（zh_lexicon）与 QueryExpander 集成——含 ≥4 字词条的
   「包含匹配」修复、缩写还原、显式关断（zh_lexicon=False 行为不回退）；
2. 插件系统（manifest 契约 / 发现 / 加载 / 安装卸载 / 有界隔离）；
3. 端到端：插件词表注入 → 门面 search_broad「换说法」召回；
   官方内置插件 zh-business-pack 随包发现；CLI plugin 命令族可用。

诚实边界口径：词表注入改善的是词面检索的「换说法召回」，不是语义向量；
评测口径见 scripts/eval_zh_semantic.py（自建词表覆盖评测集，非学术基准）。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)

from mindforge.modules.hybrid_search import QueryExpander
from mindforge.modules.zh_lexicon import ZH_ABBR, ZH_SYNONYMS, validate_lexicon
from mindforge.plugins.loader import (
    PLUGIN_API_VERSION,
    create_plugin_scaffold,
    discover_plugins,
    install_plugin,
    load_plugins,
    parse_manifest,
    uninstall_plugin,
)

CLI = [sys.executable, "-m", "mindforge.cli.main"]

_VALID_MANIFEST = {
    "name": "test-zh-pack",
    "version": "0.1.0",
    "api_version": 1,
    "description": "契约测试用词包",
    "entry": "plugin.py",
    "author": "test",
}

_PLUGIN_PY = '''# -*- coding: utf-8 -*-
def setup(ctx):
    ctx.add_synonym("库存盘点", ["存货清点"])
    ctx.add_abbr("gmv", "商品交易总额")
    ctx.log("loaded")
'''


class EnvTestCase(unittest.TestCase):
    """用户插件目录固定指到仓内临时目录，隔离真实 ~/.mindforge。"""

    def setUp(self):
        self._plug_root = tempfile.mkdtemp(prefix="mf_v6925_plug_", dir=_REPO)
        self.addCleanup(lambda: shutil.rmtree(self._plug_root, True))
        self._old = os.environ.get("MINDFORGE_PLUGINS_DIR")
        os.environ["MINDFORGE_PLUGINS_DIR"] = self._plug_root
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._old is None:
            os.environ.pop("MINDFORGE_PLUGINS_DIR", None)
        else:
            os.environ["MINDFORGE_PLUGINS_DIR"] = self._old


class TestZhLexicon(EnvTestCase):
    def test_lexicon_self_check_passes(self):
        self.assertEqual(validate_lexicon(), [])

    def test_lexicon_scale_and_domains(self):
        # 110 组（v6.9.25 自研整理）跨 6 大场景域；规模契约防词表被误删
        self.assertGreaterEqual(len(ZH_SYNONYMS), 100)
        self.assertGreaterEqual(len(ZH_ABBR), 15)
        domains = ["会议", "生日", "发票", "服务器", "笔记", "健身"]
        for d in domains:
            self.assertIn(d, ZH_SYNONYMS, f"场景域词条 {d} 缺失")

    def test_expander_default_merges_zh(self):
        r = QueryExpander().expand("会议什么时候开")
        self.assertIn("例会", r.expanded_terms)

    def test_four_char_entry_containment_match(self):
        # v6.9.25 修复：分词袋只切 2/3-gram，≥4 字词条靠包含匹配命中
        r = QueryExpander().expand("会议纪要发我一份")
        self.assertTrue(any("会议记录" in t for t in r.expanded_terms))
        self.assertTrue(any("会议记录" in rw for rw in r.rewrites))

    def test_zh_abbr_restored(self):
        r = QueryExpander().expand("KPI 什么时候评审")
        self.assertIn("绩效考核", r.expanded_terms)

    def test_zh_lexicon_off_keeps_en_behavior(self):
        r = QueryExpander(zh_lexicon=False).expand("k8s 报错排查")
        self.assertTrue(r.expanded_terms)  # 英文词表仍生效
        r2 = QueryExpander(zh_lexicon=False).expand("会议什么时候开")
        self.assertNotIn("例会", r2.expanded_terms)

    def test_explicit_synonyms_do_not_silently_merge_zh(self):
        custom = {"deploy": ["ship"]}
        e = QueryExpander(synonyms=custom)
        self.assertIn("ship", e.synonyms.get("deploy", []))
        # 显式词表调用方要中文包就自己叠（文档口径）
        self.assertNotIn("例会", e.synonyms.get("会议", []))


class TestPluginManifest(EnvTestCase):
    def test_parse_valid(self):
        m = parse_manifest(dict(_VALID_MANIFEST))
        self.assertEqual(m.name, "test-zh-pack")
        self.assertEqual(m.api_version, PLUGIN_API_VERSION)

    def test_missing_field_rejected(self):
        bad = {k: v for k, v in _VALID_MANIFEST.items() if k != "description"}
        with self.assertRaises(ValueError):
            parse_manifest(bad)

    def test_bad_api_version_rejected(self):
        bad = dict(_VALID_MANIFEST, api_version=999)
        with self.assertRaises(ValueError):
            parse_manifest(bad)

    def test_bad_name_rejected(self):
        with self.assertRaises(ValueError):
            parse_manifest(dict(_VALID_MANIFEST, name="Bad Name"))
        with self.assertRaises(ValueError):
            parse_manifest(dict(_VALID_MANIFEST, name=""))

    def test_bad_entry_rejected(self):
        with self.assertRaises(ValueError):
            parse_manifest(dict(_VALID_MANIFEST, entry="main.py"))


class TestPluginLifecycle(EnvTestCase):
    def _write_plugin(self, root, manifest=None, entry=_PLUGIN_PY):
        root.mkdir(parents=True, exist_ok=True)
        (root / "manifest.json").write_text(
            json.dumps(manifest or _VALID_MANIFEST, ensure_ascii=False),
            encoding="utf-8")
        (root / "plugin.py").write_text(entry, encoding="utf-8")
        return root

    def test_builtin_discovered_and_loaded(self):
        found = [d for d in discover_plugins() if d.source == "builtin"]
        names = {d.manifest.name for d in found if d.manifest}
        self.assertIn("zh-business-pack", names)
        reg = load_plugins()
        self.assertIn("zh-business-pack", {p.manifest.name for p in reg.loaded})

    def test_broken_plugin_bounded(self):
        # 坏 manifest 只记录原因，不拖垮其余插件
        bad = Path(self._plug_root) / "bad-pack"
        bad.mkdir()
        (bad / "manifest.json").write_text("{ not json", encoding="utf-8")
        reg = load_plugins()
        self.assertTrue(any(e.startswith("bad-pack") for e in reg.errors))
        self.assertIn("zh-business-pack", {p.manifest.name for p in reg.loaded})

    def test_plugin_without_setup_rejected(self):
        root = Path(self._plug_root) / "no-setup"
        self._write_plugin(root, entry="# no setup here\n")
        reg = load_plugins()
        self.assertTrue(any("no-setup" in e or "test-zh-pack" in e
                            for e in reg.errors))

    def test_create_install_uninstall_roundtrip(self):
        scaffold = create_plugin_scaffold("my-roundtrip",
                                          Path(self._plug_root) / "_scaffold")
        self.assertTrue((scaffold / "manifest.json").is_file())
        dest = install_plugin(scaffold)
        self.assertEqual(dest.name, "my-roundtrip")
        self.assertTrue((dest / "plugin.py").is_file())
        # 重复安装拒绝
        with self.assertRaises(ValueError):
            install_plugin(scaffold)
        out = uninstall_plugin("my-roundtrip")
        self.assertFalse(out.exists())
        with self.assertRaises(ValueError):
            uninstall_plugin("my-roundtrip")  # 已不存在

    def test_install_invalid_manifest_rejected(self):
        root = Path(self._plug_root) / "_invalid"
        root.mkdir()
        (root / "manifest.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            install_plugin(root)
        self.assertFalse((Path(self._plug_root) / "test-zh-pack").exists())

    def test_uninstall_builtin_refused(self):
        with self.assertRaises(ValueError):
            uninstall_plugin("zh-business-pack")

    def test_uninstall_bad_name_rejected(self):
        with self.assertRaises(ValueError):
            uninstall_plugin("../escape")

    def test_plugin_vocab_reaches_expander(self):
        root = Path(self._plug_root) / "test-zh-pack"
        self._write_plugin(root)
        reg = load_plugins()
        syn, ab = reg.expansion_vocab()
        self.assertIn("存货清点", syn.get("库存盘点", []))
        self.assertEqual(ab.get("gmv"), "商品交易总额")
        e = QueryExpander(extra_synonyms=syn, extra_abbr=ab)
        r = e.expand("库存盘点结果如何")
        self.assertIn("存货清点", r.expanded_terms)


class TestEndToEndRecall(EnvTestCase):
    @classmethod
    def setUpClass(cls):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig
        cls._tmp = tempfile.mkdtemp(prefix="mf_v6925_mf_", dir=_REPO)
        mf = MindForge(config=MemoryConfig(
            db_path=os.path.join(cls._tmp, "m.db"), encrypted=False))
        mf.add("仓库本季度存货清点没有差异", category="ops")
        mf.add("上周例会决定三月上线新版本", category="work")
        cls._mf = mf

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, True)

    def test_zh_synonym_recall(self):
        # 「生日」→记忆里写「诞辰」这类换说法，词表扩展后可召回
        self._mf.add("客户王总生日是五月初八", category="clients")
        hits = self._mf.search_broad("王总的诞辰是什么时候", max_results=5)
        self.assertTrue(any("生日" in (c.content or "") for c in hits.chunks),
                        "同义改写查询必须召回原记忆")

    def test_builtin_plugin_vocab_in_search(self):
        # 内置业务词包参与门面扩展：存货（词包「库存」组）召回
        hits = self._mf.search_broad("库存什么时候清点完", max_results=5)
        self.assertTrue(any("存货清点" in (c.content or "") for c in hits.chunks),
                        "内置插件词表必须参与检索扩展")

    def test_plugin_vocab_cached_once(self):
        v1 = self._mf._plugin_expansion_vocab()
        v2 = self._mf._plugin_expansion_vocab()
        self.assertIs(v1, v2)


class TestPluginCLI(EnvTestCase):
    def _run(self, *args):
        return subprocess.run(CLI + list(args), cwd=_REPO,
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180)

    def test_cli_plugin_list_json(self):
        r = self._run("--json", "plugin", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        names = {p["name"] for p in data["plugins"] if p.get("name")}
        self.assertIn("zh-business-pack", names)

    def test_cli_plugin_info(self):
        r = self._run("--json", "plugin", "info", "zh-business-pack")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertGreaterEqual(data["synonym_groups"], 20)
        self.assertEqual(data["source"], "builtin")

    def test_cli_plugin_search_registry(self):
        r = self._run("--json", "plugin", "search", "词包")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["registry_version"], 1)
        official = [p for p in data["plugins"] if p.get("official")]
        self.assertTrue(official and official[0]["bundled"])


class TestPluginDocs(EnvTestCase):
    def test_sdk_doc_exists_and_honest(self):
        doc = open(os.path.join(_REPO, "docs", "PLUGIN_SDK.md"),
                   encoding="utf-8").read()
        # 诚实边界必须写明：可信代码/无沙箱、远程安装不做
        self.assertIn("可信代码", doc)
        self.assertIn("沙箱", doc)
        self.assertIn("远程安装 v1 不做", doc)
        self.assertIn("ctx.add_synonym", doc)

    def test_eval_script_exists(self):
        path = os.path.join(_REPO, "scripts", "eval_zh_semantic.py")
        self.assertTrue(os.path.isfile(path))
        src = open(path, encoding="utf-8").read()
        self.assertIn("诚实边界", src)
        self.assertIn("自建评测集", src)


if __name__ == "__main__":
    unittest.main()
