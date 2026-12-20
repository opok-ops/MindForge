# -*- coding: utf-8 -*-
# v6.9.19 契约测试：daemon 错误契约修复
# ======================================
# 修复：daemon add 在 facade 校验之前调用 taxonomy.suggest_category，
# content=None 时裸 AttributeError（'NoneType' object has no attribute
# 'lower'）泄漏进协议错误。现在 categorizer 对非 str / 空内容回退
# 默认值，错误契约恢复为 facade 的可读 ValueError。
#
# 契约钉住两条：
#   1. daemon add content=None / 空串 → ok:false + 「content 必须是
#      str 类型」/「content 不能为空」，进程存活（错误契约不泄漏
#      内部异常类型）
#   2. suggest_category(None) → "general"，suggest_tags(None) → []

import json
import os
import subprocess
import sys
import tempfile
import unittest

from mindforge.modules.categorizer import TaxonomyManager


class TestCategorizerGuard(unittest.TestCase):

    def test_suggest_category_none_and_empty(self):
        tm = TaxonomyManager()
        self.assertEqual(tm.suggest_category(None), "general")
        self.assertEqual(tm.suggest_category(123), "general")
        self.assertEqual(tm.suggest_category(""), "general")
        self.assertEqual(tm.suggest_category("   \t "), "general")
        # 正常路径不受影响
        self.assertEqual(tm.suggest_category("买牛奶购物清单"), tm.suggest_category("买牛奶购物清单"))

    def test_suggest_tags_none_and_empty(self):
        tm = TaxonomyManager()
        self.assertEqual(tm.suggest_tags(None), [])
        self.assertEqual(tm.suggest_tags(123), [])
        self.assertEqual(tm.suggest_tags(""), [])
        self.assertEqual(tm.suggest_tags("  "), [])


class TestDaemonAddErrorContract(unittest.TestCase):
    """v6.9.19：daemon add 传 None / 空串必须回可读 ValueError，
    不再泄漏内部 AttributeError。"""

    def _spawn(self, db_path):
        code = (
            "import sys; from mindforge.daemon.server import run_daemon;"
            "sys.exit(run_daemon(%r))" % db_path)
        return subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)

    def _roundtrip(self, proc, req):
        proc.stdin.write(json.dumps(req).encode("utf-8") + b"\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def test_add_none_content_returns_readable_valueerror(self):
        tmp = tempfile.mkdtemp(prefix="mf_v6919_daemon_")
        proc = self._spawn(os.path.join(tmp, "m.db"))
        try:
            proc.stderr.readline()  # ready
            resp = self._roundtrip(proc, {"id": 1, "cmd": "add",
                                          "args": {"content": None}})
            self.assertFalse(resp["ok"])
            self.assertIn("content 必须是 str 类型", resp["error"])
            self.assertNotIn("AttributeError", resp["error"],
                             "内部异常类型不得泄漏进协议错误")
            # 进程存活，可继续服务
            resp = self._roundtrip(proc, {"id": 2, "cmd": "ping"})
            self.assertTrue(resp["ok"])
        finally:
            try:
                proc.stdin.write(b'{"id":3,"cmd":"shutdown"}\n')
                proc.stdin.flush()
            except Exception:
                pass
            proc.wait(timeout=10)

    def test_add_empty_content_returns_readable_valueerror(self):
        tmp = tempfile.mkdtemp(prefix="mf_v6919_daemon_empty_")
        proc = self._spawn(os.path.join(tmp, "m.db"))
        try:
            proc.stderr.readline()
            resp = self._roundtrip(proc, {"id": 1, "cmd": "add",
                                          "args": {"content": "   "}})
            self.assertFalse(resp["ok"])
            self.assertIn("content 不能为空", resp["error"])
            resp = self._roundtrip(proc, {"id": 2, "cmd": "add",
                                          "args": {"content": "正常记忆 v6.9.19"}})
            self.assertTrue(resp["ok"])
            self.assertEqual(resp["data"]["content"], "正常记忆 v6.9.19")
        finally:
            try:
                proc.stdin.write(b'{"id":3,"cmd":"shutdown"}\n')
                proc.stdin.flush()
            except Exception:
                pass
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
