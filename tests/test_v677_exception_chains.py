# -*- coding: utf-8 -*-
"""v6.7.7 回归测试：异常链保留（B904 全量清偿）。

背景：全面体检（CI 六 job 本地复现 + ruff 高信号规则深扫）发现 9 处
「内部异常 → 用户面异常」转换未带 raise ... from，traceback 里原始
异常被降级为隐式上下文，排障时无法区分「转换自哪个底层错误」。
v6.7.7 统一补链（异常类型与文案零变更），本文件对其中可跨平台
稳定触发的 6 条路径断言 __cause__ 显式保留：

- API _validate_float_ts：float 转换失败 → ValueError（真实触发）
- storage._safe_path / CLI _validate_path：resolve 失败 → ValueError
  （mock 注入 OSError/RuntimeError，零文件系统依赖，Windows 短名
  路径不会干扰——路径组件全部取自仓库目录）
- CLI _validate_url_safe：DNS 解析失败 → ValueError（mock gaierror，
  零网络）
- exclusive_file_lock：锁竞争超时 → TimeoutError（真实双 fd 竞争，
  Linux flock / Windows msvcrt 均适用）
- baidu_push.extract_urls_from_sitemap：非法 XML → ValueError
  （真实临时文件，importlib 加载脚本，模块级仅常量无副作用）

其余 3 处（backup key_file 拒绝、rekey 回滚 SecurityError、e2e_cli
JSON 契约）为同型补链，行为由既有安全测试与 e2e 守护覆盖。
"""
import importlib.util
import os
import shutil
import socket
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from mindforge.api.server import _validate_float_ts
from mindforge.cli.main import _validate_path, _validate_url_safe
from mindforge.core.filelock import exclusive_file_lock
from mindforge.core.storage import _safe_path

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_baidu_push():
    """importlib 加载 scripts/baidu_push.py（scripts 非包，模块级无副作用）。"""
    spec = importlib.util.spec_from_file_location(
        "mf_baidu_push_v677", os.path.join(_REPO, "scripts", "baidu_push.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestExceptionChains(unittest.TestCase):
    """9 处 B904 补链中 6 条可稳定触发路径的 __cause__ 契约。"""

    def test_api_float_ts_keeps_cause(self):
        with self.assertRaises(ValueError) as cm:
            _validate_float_ts("not-a-number")
        self.assertIn("must be a number", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, ValueError)

    def test_storage_safe_path_resolve_keeps_cause(self):
        # 路径组件全部安全（仓库目录 + 普通文件名），resolve 被 mock
        # 注入 OSError；_safe_path 的 strict=False 预解析同样失败并
        # 走 fallback，最终在第二次 resolve 处转换 ValueError。
        target = os.path.join(_REPO, "mf_v677_nonexistent.db")
        with patch.object(Path, "resolve",
                          side_effect=OSError("mock resolve failure")):
            with self.assertRaises(ValueError) as cm:
                _safe_path(target)
        self.assertIn("路径解析失败", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, OSError)

    def test_cli_validate_path_resolve_keeps_cause(self):
        target = os.path.join(_REPO, "mf_v677_nonexistent.db")
        with patch.object(Path, "resolve",
                          side_effect=RuntimeError("mock symlink loop")):
            with self.assertRaises(ValueError) as cm:
                _validate_path(target)
        self.assertIn("路径解析失败", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, RuntimeError)

    def test_cli_dns_failure_keeps_cause(self):
        with patch("mindforge.cli.main.socket.getaddrinfo",
                   side_effect=socket.gaierror("mock dns failure")):
            with self.assertRaises(ValueError) as cm:
                _validate_url_safe("https://example.com")
        self.assertIn("DNS 解析失败", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, socket.gaierror)

    def test_filelock_timeout_keeps_cause(self):
        tmp = tempfile.mkdtemp(prefix="mf_v677_lock_", dir=_REPO)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        lock = Path(tmp) / "k.lock"
        # 外层持锁期间，内层以第二个 open file description 竞争：
        # Linux flock 与 Windows msvcrt.locking 均立即失败 → 重试至
        # 超时 → TimeoutError，__cause__ 应为最后一次 OSError。
        with exclusive_file_lock(lock, timeout=5):
            with self.assertRaises(TimeoutError) as cm:
                with exclusive_file_lock(lock, timeout=0.05):
                    pass
        self.assertIn("Timed out waiting for lock", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, OSError)

    def test_baidu_sitemap_parse_error_keeps_cause(self):
        mod = _load_baidu_push()
        tmp = tempfile.mkdtemp(prefix="mf_v677_sitemap_", dir=_REPO)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bad = Path(tmp) / "bad.xml"
        bad.write_text("<urlset><unclosed>", encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            mod.extract_urls_from_sitemap(bad)
        self.assertIn("Sitemap 不是合法的 XML", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, ET.ParseError)


if __name__ == "__main__":
    unittest.main()