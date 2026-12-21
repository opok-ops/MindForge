# -*- coding: utf-8 -*-
"""v6.9.23 契约：记忆可携带权（Memory Portability）

对应产品缺口（外部报告 + 维护者指令）：
  1. ChatGPT / Claude 官方「导出数据」是 **ZIP 包**，此前 import-chat 只吃
     JSON，用户必须手动解压——现在 ZIP 直吃（内存读取，zip-slip / 解压
     炸弹护栏在 importer.load_export_file）。
  2. 官方导出的 conversations.json 是**顶层数组**（ChatGPT 每项含 mapping、
     Claude 每项含 chat_messages），此前 detect_platform 只认包裹变体，
     真实导出直接报「未识别到有效对话」——现在补齐顶层列表嗅探与解析。
  3. README 双语新增「记忆可携带权」小节 + docs/MEMORY_PORTABILITY.md。
"""

import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from mindforge.modules.importer import (
    detect_platform,
    import_chat_history,
    load_export_file,
    parse_chatgpt_export,
    parse_export,
)
from mindforge.core.types import MemoryConfig
from mindforge.core.mindforge import MindForge  # noqa: E402

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 官方口径 fixture：conversations.json 顶层数组
CHATGPT_EXPORT = [{
    "title": "setup",
    "mapping": {
        "n1": {"message": {"author": {"role": "user"},
                           "content": {"parts": ["我是小明，住在上海"],
                                       "content_type": "text"},
                           "create_time": 1.0}},
        "n2": {"message": {"author": {"role": "assistant"},
                           "content": {"parts": ["好的，我记住了"]},
                           "create_time": 2.0}},
    },
}]
CLAUDE_EXPORT = [{
    "uuid": "u1",
    "name": "chat",
    "chat_messages": [
        {"sender": "human", "text": "我在学 Rust 编译器", "created_at": 3.0},
        {"sender": "assistant", "text": "听起来很有意思", "created_at": 4.0},
    ],
}]


class TestTopLevelListDetection(unittest.TestCase):
    """缺口 2：官方导出顶层数组此前不被识别"""

    def test_detect_chatgpt_bare_list(self):
        self.assertEqual(detect_platform(CHATGPT_EXPORT), "chatgpt")

    def test_detect_claude_bare_list(self):
        self.assertEqual(detect_platform(CLAUDE_EXPORT), "claude")

    def test_detect_unknown_empty_list(self):
        self.assertEqual(detect_platform([]), "unknown")

    def test_parse_chatgpt_bare_list(self):
        msgs = parse_export(CHATGPT_EXPORT)
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertIn("我是小明", msgs[0]["text"])

    def test_parse_chatgpt_bare_list_multi_conv(self):
        two = CHATGPT_EXPORT + [{
            "title": "t2",
            "mapping": {"x": {"message": {"author": {"role": "user"},
                                          "content": {"parts": ["我的生日是 3 月 5 日"]},
                                          "create_time": 9.0}}},
        }]
        # conv1 2 条 + conv2 1 条：全量解析
        self.assertEqual(len(parse_chatgpt_export(two)), 3,
                         "顶层数组必须解析全部会话，而不是只解析最后一个")

    def test_parse_claude_bare_list(self):
        msgs = parse_export(CLAUDE_EXPORT)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")

    def test_wrapped_variants_still_work(self):
        # 旧口径不回归：accounts 包裹 / 单会话 dict / conversations 包裹
        self.assertEqual(detect_platform({"accounts": {"a": {"conversations": CLAUDE_EXPORT}}}),
                         "claude")
        self.assertEqual(detect_platform(CHATGPT_EXPORT[0]), "chatgpt")
        self.assertEqual(detect_platform({"conversations": CLAUDE_EXPORT}), "claude")


class TestZipImport(unittest.TestCase):
    """缺口 1：官方导出是 ZIP，此前必须手动解压"""

    def setUp(self):
        # CLI 的 _validate_path 只放行仓库目录，因此 ZIP 放仓库本地临时目录
        self.tmp = tempfile.mkdtemp(prefix="mf_v6923_zip_", dir=_REPO)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

    def _zip(self, name="export.zip", members=None):
        path = os.path.join(self.tmp, name)
        members = members or {"user.json": "{}",
                              "conversations.json": json.dumps(CHATGPT_EXPORT)}
        with zipfile.ZipFile(path, "w") as zf:
            for n, content in members.items():
                zf.writestr(n, content)
        return path

    def test_load_zip_prefers_conversations_json(self):
        data = load_export_file(self._zip())
        self.assertEqual(detect_platform(data), "chatgpt")

    def test_load_zip_fallback_largest_json(self):
        path = self._zip(members={"small.json": "[]",
                                  "big.json": json.dumps(CLAUDE_EXPORT)})
        self.assertEqual(detect_platform(load_export_file(path)), "claude")

    def test_load_plain_json_unchanged(self):
        p = os.path.join(self.tmp, "conv.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(CHATGPT_EXPORT, f)
        self.assertEqual(detect_platform(load_export_file(p)), "chatgpt")

    def test_zip_slip_member_skipped(self):
        path = self._zip(members={"../evil.json": '{"mapping": {}}',
                                  "conversations.json": json.dumps(CLAUDE_EXPORT)})
        data = load_export_file(path)
        self.assertEqual(detect_platform(data), "claude",
                         "路径逃逸成员必须被跳过，只读合法成员")

    def test_zip_bomb_guard(self):
        big = "x" * (4096)  # 用 monkeypatch 把上限压到 1KB 触发护栏
        path = self._zip(members={"conversations.json": big})
        import mindforge.modules.importer as imp
        with mock.patch.object(imp, "MAX_EXPORT_SIZE", 1024):
            with self.assertRaises(ValueError):
                load_export_file(path)

    def test_zip_without_json_raises(self):
        path = os.path.join(self.tmp, "nojson.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("readme.txt", "hi")
        with self.assertRaises(ValueError):
            load_export_file(path)

    def test_cli_safe_import_path_accepts_zip(self):
        from mindforge.cli.main import _safe_import_path
        p = self._zip()
        self.assertEqual(str(_safe_import_path(
            p, allowed_exts={".json", ".zip"})), str(p))

    def test_end_to_end_zip_to_memories(self):
        mf, _ = self._make_mf()
        data = load_export_file(self._zip())
        r = import_chat_history(mf, data, dry_run=True)
        self.assertTrue(r["success"])
        self.assertEqual(r["platform"], "chatgpt")
        self.assertEqual(r["messages_parsed"], 2)
        # dry-run 不写入
        self.assertEqual(mf.search("上海").chunks, [])

    def test_end_to_end_zip_real_import(self):
        mf, _ = self._make_mf()
        data = load_export_file(self._zip())
        r = import_chat_history(mf, data)
        self.assertEqual(r["imported"], 1)
        hits = [c for c in mf.search("住在上海").chunks]
        self.assertTrue(hits, "导入的画像记忆必须可召回")
        src = {t for h in hits for t in (h.tags or [])}
        self.assertIn("user_preference", src)

    def _make_mf(self):
        tmp = tempfile.mkdtemp(prefix="mf_v6923_mf_")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        cfg = MemoryConfig(db_path=os.path.join(tmp, "m.db"), encrypted=False)
        return MindForge(config=cfg), tmp


class TestPortabilityDocs(unittest.TestCase):
    def test_doc_exists_and_honest(self):
        p = os.path.join(_REPO, "docs", "MEMORY_PORTABILITY.md")
        self.assertTrue(os.path.isfile(p))
        src = open(p, encoding="utf-8").read()
        self.assertIn("import-chat", src)
        self.assertIn("诚实边界", src, "可携带权文档必须含诚实边界")

    def test_readmes_reference_portability(self):
        for readme in ("README.md", "README.zh-CN.md"):
            src = open(os.path.join(_REPO, readme), encoding="utf-8").read()
            self.assertIn("import-chat", src)
            self.assertIn("docs/MEMORY_PORTABILITY.md", src)
            self.assertIn(".zip", src)


if __name__ == "__main__":
    unittest.main()
