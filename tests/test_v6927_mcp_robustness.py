# -*- coding: utf-8 -*-
"""v6.9.27 MCP 健壮性契约：O6 认证畸形帧存活 / O3 加密库解锁 / Y14 工具禁用 / O15 stats 摘要。

测试方式：真实 `serve_forever` 主循环 + 伪 stdin/stdout Content-Length 帧流（确定性无端口占用），
以及真实加密 SQLite 存储（init_with_password）验证端到端解密解锁。
"""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from mindforge.mcp import server as mcp


class _FakeStream:
    def __init__(self, data: bytes = b""):
        self.buffer = io.BytesIO(data)


def _frame(obj) -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n%s" % (len(body), body)


def _parse_frames(raw: bytes):
    out = []
    pos = 0
    while pos < len(raw):
        hdr_end = raw.find(b"\r\n\r\n", pos)
        if hdr_end == -1:
            break
        header = raw[pos:hdr_end].decode("ascii", "replace")
        length = None
        for line in header.split("\r\n"):
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        assert length is not None
        start = hdr_end + 4
        out.append(json.loads(raw[start:start + length].decode("utf-8")))
        pos = start + length
    return out


def _run_mcp(requests, *, db_path, key_file=None, auth_secret=None, password=None, env=None):
    env_map = {k: v for k, v in (env or {}).items()}
    managed = ("MINDFORGE_PASSWORD", "MINDFORGE_MCP_SECRET",
               "MINDFORGE_MCP_REQUIRE_AUTH", "MINDFORGE_READONLY",
               "MINDFORGE_MCP_DISABLED_TOOLS", "MINDFORGE_AGENT_ID")
    with mock.patch.dict("os.environ", env_map, clear=False):
        for k in managed:
            if k not in env_map:
                os.environ.pop(k, None)
        stdin = _FakeStream(b"".join(_frame(r) for r in requests))
        stdout = _FakeStream()
        stderr = io.StringIO()
        with mock.patch.object(mcp.sys, "stdin", stdin), \
                mock.patch.object(mcp.sys, "stdout", stdout), \
                mock.patch.object(mcp.sys, "stderr", stderr):
            rc = mcp.serve_forever(
                db_path=db_path, key_file=key_file,
                auth_secret=auth_secret, password=password)
    return rc, _parse_frames(stdout.buffer.getvalue()), stderr.getvalue()


def _by_id(responses, rid):
    return next(r for r in responses if r.get("id") == rid)


class TestMCPAuthMalformedFrames(unittest.TestCase):
    """O6：开启 MINDFORGE_MCP_SECRET 后畸形认证帧绝不杀死进程，后续正常帧继续响应。"""

    SECRET = "v6927-mcp-secret"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6927_mcp_auth_")
        self.db = os.path.join(self.tmp, "m.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _assert_survives(self, bad_params_or_msg):
        good_init = {
            "jsonrpc": "2.0", "id": 20, "method": "initialize",
            "params": {"_meta": {"authSecret": self.SECRET}},
        }
        ping = {"jsonrpc": "2.0", "id": 30, "method": "ping"}
        msgs = [bad_params_or_msg, good_init, ping]
        rc, resps, _ = _run_mcp(msgs, db_path=self.db, auth_secret=self.SECRET)
        self.assertEqual(rc, 0, f"server must exit cleanly on EOF, got {rc}; resps={resps}")
        first = _by_id(resps, 1)
        self.assertIn("error", first, f"bad frame must yield JSON-RPC error: {first}")
        self.assertIn(first["error"]["code"], (-32602, -32001))
        # 坏帧后正确 initialize 与 ping 均正常响应
        self.assertIn("protocolVersion", _by_id(resps, 20).get("result", {}))
        self.assertEqual(_by_id(resps, 30).get("result"), {})

    def test_params_list_rejected_and_alive(self):
        self._assert_survives(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1, 2]})

    def test_params_str_rejected_and_alive(self):
        self._assert_survives(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": "x"})

    def test_meta_int_rejected_and_alive(self):
        self._assert_survives({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"_meta": 123}})

    def test_authsecret_list_rejected_and_alive(self):
        self._assert_survives({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"_meta": {"authSecret": ["bad"]}}})

    def test_authsecret_dict_rejected_and_alive(self):
        self._assert_survives({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"_meta": {"authSecret": {"s": 1}}}})

    def test_wrong_secret_then_right_secret(self):
        bad = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"_meta": {"authSecret": "wrong-secret"}}}
        good = {
            "jsonrpc": "2.0", "id": 2, "method": "initialize",
            "params": {"_meta": {"authSecret": self.SECRET}}}
        rc, resps, _ = _run_mcp(
            [bad, good, {"jsonrpc": "2.0", "id": 3, "method": "ping"}],
            db_path=self.db, auth_secret=self.SECRET)
        self.assertEqual(rc, 0)
        self.assertEqual(_by_id(resps, 1)["error"]["code"], -32001)
        self.assertIn("protocolVersion", _by_id(resps, 2)["result"])
        self.assertEqual(_by_id(resps, 3)["result"], {})

    def test_check_auth_direct_never_raises_on_non_dict(self):
        for bad in ([1, 2], "x", None, 123):
            self.assertFalse(mcp._check_auth(bad, "s"))


class TestMCPDisabledTools(unittest.TestCase):
    """Y14：MINDFORGE_MCP_DISABLED_TOOLS 禁用工具不影响 90 工具集合。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6927_mcp_dis_")
        self.db = os.path.join(self.tmp, "m.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_disabled_tool_blocked_with_log_and_other_tools_work(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "memory_search", "arguments": {"query": "x"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "memory_stats", "arguments": {}}},
        ]
        rc, resps, stderr = _run_mcp(
            reqs, db_path=self.db,
            env={"MINDFORGE_MCP_DISABLED_TOOLS": "memory_search, other_tool"})
        self.assertEqual(rc, 0)
        self.assertEqual(_by_id(resps, 2)["error"]["code"], -32601)
        self.assertIn("MINDFORGE_MCP_DISABLED_TOOLS", stderr)
        self.assertIn("result", _by_id(resps, 3))
        self.assertEqual(len(mcp.TOOL_SCHEMAS), 90)
        self.assertEqual(set(mcp.HANDLERS), {t["name"] for t in mcp.TOOL_SCHEMAS})

    def test_disabled_takes_precedence_over_readonly_whitelist(self):
        # memory_search 在只读白名单内，但被 DISABLED_TOOLS 点名后仍拒绝
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "memory_search", "arguments": {"query": "x"}}}]
        rc, resps, _ = _run_mcp(
            reqs, db_path=self.db,
            env={"MINDFORGE_READONLY": "1", "MINDFORGE_MCP_DISABLED_TOOLS": "memory_search"})
        self.assertEqual(rc, 0)
        self.assertEqual(_by_id(resps, 1)["error"]["code"], -32601)


class TestMCPStatsHealthSummary(unittest.TestCase):
    def test_memory_stats_carries_memory_report_summary(self):
        from mindforge.core.mindforge import MindForge
        tmp = tempfile.mkdtemp(prefix="mf_v6927_mcp_stats_")
        mf = None
        try:
            mf = MindForge(db_path=os.path.join(tmp, "s.db"), encrypted=False)
            mf.add("健康摘要样例记忆")
            out = mcp.h_memory_stats(mf, {})
            self.assertIn("total", out)
            self.assertIn("memory_report", out)
            rep = out["memory_report"]
            self.assertGreaterEqual(rep["total_memories"], 1)
            self.assertIn("fts_consistent", rep)
            self.assertIn("journal_mode", rep)
            self.assertIn("trash_count", rep)
        finally:
            if mf is not None:
                mf.close()
            shutil.rmtree(tmp, ignore_errors=True)


class TestMCPEncryptedUnlock(unittest.TestCase):
    """O3：加密库支持 --password / MINDFORGE_PASSWORD 解锁；无密码/错密码 fail-closed。"""

    PASSWORD = "v6927-enc-password-88"

    @classmethod
    def setUpClass(cls):
        from mindforge.core.mindforge import MindForge
        cls.tmp = tempfile.mkdtemp(prefix="mf_v6927_mcp_enc_")
        cls.db = os.path.join(cls.tmp, "enc.db")
        cls.key_file = os.path.join(cls.tmp, "enc.key")
        mf = MindForge(db_path=cls.db, key_file=cls.key_file, encrypted=True)
        mf.init_with_password(cls.PASSWORD)
        mf.add("MCP加密库机密标记v6927", source_agent="v6927")
        mf.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_correct_password_arg_unlocks_and_searches(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "memory_search", "arguments": {"query": "机密标记v6927", "use_embedding": False}}},
        ]
        rc, resps, stderr = _run_mcp(
            reqs, db_path=self.db, key_file=self.key_file, password=self.PASSWORD,
            env={"MINDFORGE_AGENT_ID": "v6927"})
        self.assertEqual(rc, 0, stderr)
        self.assertIn("MCP加密库机密标记v6927", json.dumps(resps, ensure_ascii=False))

    def test_env_password_unlocks(self):
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}]
        rc, resps, stderr = _run_mcp(
            reqs, db_path=self.db, key_file=self.key_file,
            env={"MINDFORGE_PASSWORD": self.PASSWORD})
        self.assertEqual(rc, 0, stderr)
        self.assertIn("protocolVersion", _by_id(resps, 1)["result"])

    def test_missing_password_fail_closed(self):
        rc, _, stderr = _run_mcp([], db_path=self.db, key_file=self.key_file)
        self.assertNotEqual(rc, 0)
        self.assertIn("requires password", stderr)

    def test_wrong_password_fail_closed(self):
        rc, _, stderr = _run_mcp(
            [], db_path=self.db, key_file=self.key_file, password="wrong-password-999")
        self.assertNotEqual(rc, 0)
        self.assertIn("failed to unlock", stderr)

    def test_parse_args_and_main_pass_password(self):
        cfg = mcp._parse_args(["--db-path", self.db, "--password", "abc12345", "--key-file", self.key_file])
        self.assertEqual(cfg["password"], "abc12345")
        cfg2 = mcp._parse_args(["--password=xyz98765"])
        self.assertEqual(cfg2["password"], "xyz98765")
        with mock.patch.object(mcp, "serve_forever", return_value=0) as sf:
            rc = mcp.main(["--db-path", self.db, "--password", "cli-pass-123"])
        self.assertEqual(rc, 0)
        self.assertEqual(sf.call_args.kwargs.get("password"), "cli-pass-123")


if __name__ == "__main__":
    unittest.main()
