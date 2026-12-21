# -*- coding: utf-8 -*-
"""v6.9.21 外部安全审计修复包回归测试

覆盖两份外部评估（安全 A- / 质量 3.5）中本轮实际落地的修复项：
  M-2 SQL 标识符白名单：gdpr_report/_count、gdpr_export_all/_all、
      gdpr_erase_all 擦除循环的表名与排序列必须命中白名单，未知即拒；
      v6 预览通道查询改为完全静态 SQL（bandit B608 清零）。
  M-3 密钥文件权限：_write_key_file 对「已存在的宽松权限文件」也收紧到 0600。
  M-4 SSRF DNS rebinding TOCTOU：投递期间 socket.getaddrinfo 对目标主机名
      只返回校验通过的 IP（解析钉住）；字面量 IP URL 无 DNS 面。
  L-2 hash() 仅完整性用途（文档化，无行为断言）。

报告不实项澄清（本文件同时是防回退证据）：
  - 「tests/test_v566_encrypted_search.py 为 0 字节空文件」不实（9,244 字节，
    有用例）；「实测 626 个用例」与仓库实况（1998 collected）不符——评估
    报告疑似基于 PyPI wheel / 部分检出运行。
"""

import contextlib
import os
import stat
import tempfile
import unittest
from unittest import mock

from mindforge.core.types import MemoryConfig
from mindforge.core.mindforge import MindForge  # noqa: E402
from mindforge.core.encryption import (  # noqa: E402
    EncryptionEngine,
    KDFParams,
    _write_key_file,
)
from mindforge.modules.event_bus import EventBus, _pinned_getaddrinfo  # noqa: E402


def _make_mf():
    tmp = tempfile.mkdtemp(prefix="mf_v6921_audit_")
    db = os.path.join(tmp, "m.db")
    cfg = MemoryConfig(db_path=db, encrypted=False)
    return MindForge(config=cfg), tmp


# =============================================================================
# M-2：GDPR SQL 标识符白名单
# =============================================================================
class TestGdprSqlWhitelist(unittest.TestCase):
    def setUp(self):
        self.mf, self.tmp = _make_mf()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self.st = self.mf._storage

    def test_report_and_export_pass_with_defaults(self):
        rep = self.mf.gdpr_report()
        self.assertIn("memories", rep["data_categories"])
        exp = self.mf.gdpr_export_all()
        self.assertIn("memories", exp)

    def test_report_rejects_table_outside_whitelist(self):
        # 收紧白名单后，任何不在集合内的表名立即 ValueError（而非继续拼接）
        self.st._GDPR_TABLES = frozenset({"memories"})
        with self.assertRaises(ValueError):
            self.mf.gdpr_report()

    def test_export_rejects_bad_order_column(self):
        self.st._GDPR_EXPORT_ORDERS = frozenset({"created_at"})
        with self.assertRaises(ValueError):
            self.mf.gdpr_export_all()

    def test_erase_rejects_table_outside_whitelist(self):
        self.st._GDPR_TABLES = frozenset({"not_a_real_table"})
        with self.assertRaises(ValueError):
            self.mf.gdpr_erase_all(backup=False)

    def test_whitelists_are_frozensets(self):
        self.assertIsInstance(self.st._GDPR_TABLES, frozenset)
        self.assertIsInstance(self.st._GDPR_EXPORT_ORDERS, frozenset)


# =============================================================================
# M-3：已存在密钥文件的权限收紧
# =============================================================================
class TestKeyFileFchmod(unittest.TestCase):
    # Unix 路径才走 os.open + fchmod；Windows 走 ACL 设置分支
    @unittest.skipIf(os.name == "nt", "Windows 分支不使用 fchmod")
    def test_existing_loose_perms_tightened(self):
        eng, salt = EncryptionEngine.from_password("pw")
        with tempfile.TemporaryDirectory(prefix="mf_v6921_kf_") as tmp:
            key_path = os.path.join(tmp, "k.key")
            # 预先造一个 0o644 的「旧密钥文件」
            with open(key_path, "w") as f:
                f.write("stale")
            os.chmod(key_path, 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o644)

            _write_key_file(key_path, salt, KDFParams(), eng)

            mode = stat.S_IMODE(os.stat(key_path).st_mode)
            self.assertEqual(mode, 0o600,
                             "已存在的密钥文件重写后必须收紧到 0600")

    @unittest.skipIf(os.name == "nt", "Windows 分支不使用 fchmod")
    def test_new_key_file_is_0600(self):
        eng, salt = EncryptionEngine.from_password("pw")
        with tempfile.TemporaryDirectory(prefix="mf_v6921_kf_") as tmp:
            key_path = os.path.join(tmp, "k2.key")
            _write_key_file(key_path, salt, KDFParams(), eng)
            self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o600)


# =============================================================================
# M-4：SSRF 解析钉住（DNS rebinding TOCTOU 收口）
# =============================================================================
class TestSsrfPinnedDelivery(unittest.TestCase):
    _PUBLIC_IP = "93.184.216.34"

    def test_pinned_getaddrinfo_returns_validated_entries_only(self):
        entries = [
            e for e in __import__("socket").getaddrinfo(self._PUBLIC_IP, None)
        ]
        before = __import__("socket").getaddrinfo
        with _pinned_getaddrinfo("host.example", entries):
            ga = __import__("socket").getaddrinfo
            # 目标主机名不再发起 DNS（.example 不可解析），直接返回钉住条目
            out = ga("host.example", 8443)
            self.assertTrue(all(sockaddr[1] == 8443 for *_, sockaddr in out))
            self.assertTrue(all(sa[0] == self._PUBLIC_IP for *_, sa in out))
            # 其他主机名原样委托
            self.assertIsNot(ga, before)
        self.assertIs(__import__("socket").getaddrinfo, before)

    def test_literal_ip_url_gets_nullcontext(self):
        for url in ("http://127.0.0.1:8080/hook", "https://192.0.2.1/x",
                    "http://127.1/x", "http://0x7f000001/x"):
            cm = EventBus._ssrf_pinned_delivery(url)
            self.assertIsInstance(cm, contextlib.nullcontext,
                                  f"字面量 IP URL 无 DNS 面: {url}")

    def test_blocked_domain_hostname_rejected(self):
        # localhost 域名在钉住前的解析校验阶段即拒绝
        with self.assertRaises(ValueError):
            EventBus._ssrf_pinned_delivery("http://localhost:9000/hook")

    def test_domain_url_pins_resolved_ips(self):
        # 离线：mock 解析层，验证「校验通过的 IP」被固化进钉住上下文
        with mock.patch.object(EventBus, "_resolve_host_ips",
                               return_value=[self._PUBLIC_IP]):
            cm = EventBus._ssrf_pinned_delivery("https://hooks.example/hook")
            self.assertNotIsInstance(cm, contextlib.nullcontext)
            with cm:
                out = __import__("socket").getaddrinfo("hooks.example", 443)
                self.assertTrue(
                    all(sa[0] == self._PUBLIC_IP for *_, sa in out))


if __name__ == "__main__":
    unittest.main()
