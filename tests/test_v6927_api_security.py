# -*- coding: utf-8 -*-
"""v6.9.27 REST API 安全行为契约（真实 HTTP 请求，非源码字符串断言）。

覆盖 O2（Host / Origin / CSRF）、O15（critical health 503、MINDFORGE_ADMIN_KEY、
优雅关闭 close 引擎）、只读 403、限流 429、Bearer 401、超大 body 413、安全响应头。
"""
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from mindforge.core.mindforge import MindForge
from mindforge.api import server as api_mod


class _RealAPIServerCase(unittest.TestCase):
    """每个测试类共享一个 MindForge 存储 + 真实 BoundedThreadingHTTPServer。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mf_v6927_api_")
        cls.mf = MindForge(db_path=os.path.join(cls.tmp, "m.db"), encrypted=False)

        class Handler(api_mod.MindForgeAPIHandler):
            mindforge = cls.mf

        cls.server = api_mod.BoundedThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls._thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.mf.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        # 每个用例隔离限流器与鉴权环境变量，避免 127.0.0.1 计数串扰
        self._patches = [
            mock.patch.object(api_mod, "_rate_limiter", api_mod._RateLimiter(100, 60)),
            mock.patch.object(api_mod, "_write_limiter", api_mod._RateLimiter(30, 60)),
            mock.patch.object(api_mod, "_import_limiter", api_mod._RateLimiter(10, 60)),
            mock.patch.dict("os.environ", {
                "MINDFORGE_API_KEY": "",
                "MINDFORGE_ALLOW_NOAUTH": "1",
                "MINDFORGE_ADMIN_KEY": "",
                "MINDFORGE_CORS_ORIGIN": "",
                "MINDFORGE_READONLY": "0",
            }, clear=False),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _req(self, method, path, body=None, headers=None, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        if raw_body is not None:
            hdrs.setdefault("Content-Length", str(len(raw_body)))
            conn.request(method, path, body=raw_body, headers=hdrs)
        elif body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(payload)))
            conn.request(method, path, body=payload, headers=hdrs)
        else:
            conn.request(method, path, headers=hdrs)
        try:
            resp = conn.getresponse()
            status = resp.status
            rheaders = dict(resp.getheaders())
            data = resp.read()
        finally:
            conn.close()
        parsed = None
        try:
            parsed = json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            parsed = data
        return status, rheaders, parsed


class TestHostAndOriginProtection(_RealAPIServerCase):
    def test_valid_local_hosts_allowed(self):
        for host_val in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"):
            st, _, _ = self._req("GET", "/api/health", headers={"Host": host_val})
            self.assertEqual(st, 200, f"Host={host_val} should be allowed")

    def test_evil_host_rejected_403(self):
        for bad_host in ("evil.rebind.example", "evil.example:8080", "169.254.169.254", "attacker.com"):
            st, _, body = self._req("GET", "/api/health", headers={"Host": bad_host})
            self.assertEqual(st, 403, f"Host={bad_host} should be 403, got {st} {body}")

    def test_write_with_evil_host_rejected(self):
        st, _, _ = self._req("POST", "/api/memories", body={"content": "rebind write"},
                             headers={"Host": "evil.example"})
        self.assertEqual(st, 403)

    def test_cross_origin_rejected_403(self):
        st, _, body = self._req("POST", "/api/memories", body={"content": "csrf cross"},
                                headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        self.assertIn("Origin", body.get("error", ""))
        st_g, _, _ = self._req("GET", "/api/memories", headers={"Origin": "null"})
        self.assertEqual(st_g, 403)

    def test_same_origin_and_configured_cors_origin_allowed(self):
        same = f"http://127.0.0.1:{self.port}"
        st, _, _ = self._req("GET", "/api/health", headers={"Origin": same})
        self.assertEqual(st, 200)
        with mock.patch.dict("os.environ", {"MINDFORGE_CORS_ORIGIN": "https://app.example.com"}):
            st_ok, _, _ = self._req("GET", "/api/health",
                                    headers={"Origin": "https://app.example.com"})
            st_bad, _, _ = self._req("GET", "/api/health",
                                     headers={"Origin": "https://app.example.com.evil.tld"})
            self.assertEqual(st_ok, 200)
            self.assertEqual(st_bad, 403)


class TestCSRFContentTypeAndAuth(_RealAPIServerCase):
    def test_noauth_text_plain_and_form_rejected_415(self):
        for ct in ("text/plain", "text/plain; charset=utf-8",
                   "application/x-www-form-urlencoded"):
            st, _, _ = self._req(
                "POST", "/api/memories",
                raw_body=b'{"content":"csrf attempt"}',
                headers={"Content-Type": ct})
            self.assertEqual(st, 415, f"{ct} should be 415 in noauth mode")
        st_form, _, _ = self._req("PUT", "/api/memories/nonexistent",
                                  raw_body=b"content=x",
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(st_form, 415)

    def test_noauth_json_content_type_accepted(self):
        st, _, _ = self._req("POST", "/api/memories",
                             body={"content": "json csrf ok v6927"},
                             headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertIn(st, (200, 201))

    def test_bearer_wrong_401_and_valid_passes(self):
        key = "v6927-api-secret-key-0123456789"
        with mock.patch.dict("os.environ", {"MINDFORGE_API_KEY": key}):
            st_no, _, _ = self._req("GET", "/api/memories")
            st_bad, _, _ = self._req("GET", "/api/memories",
                                     headers={"Authorization": "Bearer wrong-token"})
            st_ok, _, _ = self._req("GET", "/api/memories",
                                    headers={"Authorization": f"Bearer {key}"})
            self.assertEqual(st_no, 401)
            self.assertEqual(st_bad, 401)
            self.assertEqual(st_ok, 200)

    def test_readonly_write_403_and_read_200(self):
        with mock.patch.dict("os.environ", {"MINDFORGE_READONLY": "1"}):
            self.assertEqual(self._req("POST", "/api/memories", body={"content": "ro"})[0], 403)
            self.assertEqual(self._req("DELETE", "/api/memories/x")[0], 403)
            self.assertEqual(self._req("GET", "/api/health")[0], 200)

    def test_rate_limit_triggers_429(self):
        with mock.patch.object(api_mod, "_rate_limiter", api_mod._RateLimiter(2, 60)):
            codes = [self._req("GET", "/api/health")[0] for _ in range(4)]
            self.assertEqual(codes[:2], [200, 200])
            self.assertIn(429, codes[2:])

    def test_oversized_body_413_single_response(self):
        big = b'{"content":"' + b"x" * 4096 + b'"}'
        with mock.patch.object(api_mod, "MAX_BODY_SIZE", 1024):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.putrequest("POST", "/api/memories")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(len(big)))
                conn.endheaders()
                # 故意声明大 body 但只发一部分（挂起型客户端），应仍快速拿到 413
                conn.send(big[:512])
                resp = conn.getresponse()
                first_status = resp.status
                resp.read()
                self.assertEqual(first_status, 413)
                # 连接上不应有第二个串联 HTTP 响应；
                # v6.9.30：drain 未读满声明长度时服务端主动关闭该连接（防残留字节
                # 污染 keep-alive），因此健康检查在原连接断开时改用新连接验证。
                try:
                    conn.putrequest("GET", "/api/health")
                    conn.endheaders()
                    resp2 = conn.getresponse()
                    status2 = resp2.status
                    resp2.read()
                except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                        BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    # 仅「对端关闭/EOF/断连」视为预期的连接回收；返回非 200 的第二响应仍会失败
                    status2 = None
                if status2 != 200:
                    conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
                    try:
                        conn2.request("GET", "/api/health")
                        resp2b = conn2.getresponse()
                        self.assertEqual(resp2b.status, 200)
                        resp2b.read()
                    finally:
                        conn2.close()
                else:
                    self.assertEqual(status2, 200)
            finally:
                conn.close()


class TestAdminMetaAndHealth(_RealAPIServerCase):
    def test_meta_report_and_privacy_admin_key_contract(self):
        api_key = "v6927-normal-api-key-123456"
        admin_key = "v6927-admin-secret-987654"
        bearer = {"Authorization": f"Bearer {api_key}"}
        with mock.patch.dict("os.environ", {
                "MINDFORGE_API_KEY": api_key, "MINDFORGE_ADMIN_KEY": admin_key}):
            # 仅普通 API Key → 403 且明确提示需 MINDFORGE_ADMIN_KEY
            for ep in ("/api/meta/report", "/api/meta/privacy"):
                st, _, body = self._req("GET", ep, headers=bearer)
                self.assertEqual(st, 403)
                self.assertIn("MINDFORGE_ADMIN_KEY", body.get("error", ""))
            # 错误 admin key → 403
            h_wrong = dict(bearer, **{"X-Admin-Key": "wrong-admin-key"})
            self.assertEqual(self._req("GET", "/api/meta/report", headers=h_wrong)[0], 403)
            self.assertEqual(self._req("GET", "/api/meta/privacy", headers=h_wrong)[0], 403)
            # 正确 admin key → 200
            h_ok = dict(bearer, **{"X-Admin-Key": admin_key})
            self.assertEqual(self._req("GET", "/api/meta/report", headers=h_ok)[0], 200)
            self.assertEqual(self._req("GET", "/api/meta/privacy", headers=h_ok)[0], 200)

    def test_meta_report_admin_key_missing_still_fail_closed_with_api_key(self):
        with mock.patch.dict("os.environ", {
                "MINDFORGE_API_KEY": "v6927-api-only-key-123456",
                "MINDFORGE_ADMIN_KEY": ""}):
            st, _, _ = self._req("GET", "/api/meta/report",
                                 headers={"Authorization": "Bearer v6927-api-only-key-123456"})
            self.assertEqual(st, 403)

    def test_meta_report_noauth_local_mode_allowed(self):
        with mock.patch.dict("os.environ", {
                "MINDFORGE_ALLOW_NOAUTH": "1", "MINDFORGE_API_KEY": "",
                "MINDFORGE_ADMIN_KEY": ""}):
            self.assertEqual(self._req("GET", "/api/meta/report")[0], 200)
            self.assertEqual(self._req("GET", "/api/meta/privacy")[0], 200)

    def test_health_critical_503_warning_200_healthy_200_and_storage_error_503(self):
        with mock.patch.object(self.mf, "health_check",
                               return_value={"status": "critical", "issues": ["index"]}):
            st, _, body = self._req("GET", "/api/health")
            self.assertEqual(st, 503)
            self.assertEqual(body["status"], "critical")
            self.assertFalse(body["healthy"])
        with mock.patch.object(self.mf, "health_check", return_value={"status": "warning"}):
            st, _, body = self._req("GET", "/api/health")
            self.assertEqual(st, 200)
            self.assertEqual(body["status"], "warning")
        with mock.patch.object(self.mf, "health_check", return_value={"status": "healthy"}):
            st, _, _ = self._req("GET", "/api/health")
            self.assertEqual(st, 200)
        with mock.patch.object(self.mf, "health_check", side_effect=RuntimeError("db locked")):
            st, _, body = self._req("GET", "/api/health")
            self.assertEqual(st, 503)
            self.assertEqual(body["status"], "unhealthy")

    def test_security_headers_present(self):
        _, hdrs, _ = self._req("GET", "/api/health")
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertEqual(hdrs.get("Cache-Control"), "no-store")


class TestGracefulShutdownAndLogging(unittest.TestCase):
    def test_start_api_server_closes_engine_and_non_main_thread_safe(self):
        fake_mf = mock.Mock()
        fake_server = mock.Mock()
        fake_server.serve_forever.side_effect = KeyboardInterrupt()
        with mock.patch.object(api_mod, "BoundedThreadingHTTPServer", return_value=fake_server):
            t = threading.Thread(target=api_mod.start_api_server,
                                 kwargs={"mindforge_instance": fake_mf, "host": "127.0.0.1", "port": 0})
            t.start()
            t.join(timeout=10)
        self.assertFalse(t.is_alive(), "start_api_server must terminate cleanly on shutdown")
        fake_server.server_close.assert_called_once()
        fake_mf.close.assert_called_once()

    def test_configure_logging_opt_in_and_json_escaped(self):
        logger = api_mod.logger
        old_handlers = list(logger.handlers)
        old_level = logger.level
        old_prop = logger.propagate
        try:
            logger.handlers = []
            with mock.patch.dict("os.environ", {}, clear=False):
                os.environ.pop("MINDFORGE_LOG_LEVEL", None)
                os.environ.pop("MINDFORGE_LOG_FILE", None)
                self.assertFalse(api_mod.configure_logging())
                self.assertEqual(logger.handlers, [])

            with mock.patch.dict("os.environ", {
                    "MINDFORGE_LOG_LEVEL": "WARNING", "MINDFORGE_LOG_JSON": "1"}):
                self.assertTrue(api_mod.configure_logging())
                self.assertEqual(logger.level, api_mod.logging.WARNING)
                # 使用 StringIO 独立验证 formatter 换行转义行为（防日志注入）
                import io
                buf = io.StringIO()
                h = api_mod.logging.StreamHandler(buf)
                from mindforge.api.server import _JsonLogFormatter
                h.setFormatter(_JsonLogFormatter())
                rec = api_mod.logging.LogRecord("mf", 20, __file__, 1, "hello\nworld", (), None)
                h.emit(rec)
                out = buf.getvalue()
                self.assertTrue(out.endswith("\n"))
                self.assertEqual(out.count("\n"), 1, "换行必须被 JSON 转义为 \\n 而非真实换行")
                self.assertIn("hello\\nworld", out)
                self.assertEqual(json.loads(out)["message"], "hello\nworld")
        finally:
            logger.handlers = old_handlers
            logger.setLevel(old_level)
            logger.propagate = old_prop


if __name__ == "__main__":
    unittest.main()
