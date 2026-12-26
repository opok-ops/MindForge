# -*- coding: utf-8 -*-
"""v6.9.30（6.x 系列最终版）补丁修复回归测试。

覆盖：
1. agent_shared_memories categories >10 截断后占位符与参数数一致（过滤仍生效）；
2. _filter_audit_readable fail-closed（空 caller / storage、privacy 缺失或方法不全 → []）；
3. 盲索引增量同步 _blind_index_sync_tx 异常安全（回滚部分盲写 + 独立小事务落 stale +
   原样重抛异常，杜绝 ready + 残缺索引），rebuild_blind_index 拒绝在外层未提交事务内执行；
4. REST 413 drain 未读满声明长度时 close_connection=True（真实 socket 验证 EOF 与 server 健康）；
5. publish-pypi.yml / release.yml 顶层 concurrency 串行配置与既有门禁/幂等步骤保留。
"""
import os
import socket
import threading
import time
import types
from pathlib import Path

import pytest
import yaml

from mindforge.api import server as api_server
from mindforge.core.encryption import EncryptionEngine
from mindforge.core.storage import StorageEngine
from mindforge.core.types import PrivacyLevel

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- 1. categories >10


def test_shared_memories_categories_over_10_plaintext(tmp_path):
    st = StorageEngine(db_path=str(tmp_path / "plain.db"), encrypted=False)
    try:
        for i in range(12):
            st.add_memory(f"分类 cat{i:02d} 的独特共享正文 {i}", category=f"cat{i:02d}",
                          source_agent="srcA")
        st.add_memory("不在目标分类列表内", category="outside", source_agent="srcA")

        cats = [f"cat{i:02d}" for i in range(12)]
        # 修复前：12 个占位符只绑 10 个分类参数 → sqlite3.ProgrammingError
        res = st.agent_shared_memories("srcA", "dstB", categories=cats)
        assert "error" not in res
        assert res["shared_count"] == 10
        shared_cats = {d["category"] for d in res["details"]}
        assert shared_cats == {f"cat{i:02d}" for i in range(10)}

        # 截断只取前 10，但未截断前第 11 个分类本身确实可按需共享（证明过滤按值生效）
        res_one = st.agent_shared_memories("srcA", "dstB", categories=["cat10"])
        assert res_one["shared_count"] == 1
        assert res_one["details"][0]["category"] == "cat10"

        # 空列表 / None 仍保持不过滤语义（其余分类未全部共享给新目标 dstC，验证过滤不误伤）
        res_other = st.agent_shared_memories("srcA", "dstC", categories=["cat11", "outside"])
        assert res_other["shared_count"] == 2

        # categories=[] 显式断言保持不过滤语义（12 个 catXX + 1 个 outside 共 13 条全部可共享到 dstD）
        res_empty = st.agent_shared_memories("srcA", "dstD", categories=[])
        assert res_empty["shared_count"] == 13
    finally:
        st.close()


def test_shared_memories_categories_over_10_encrypted(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    eng = EncryptionEngine.from_password("v6930-cat-pass", os.urandom(16), iterations=60000)[0]
    st = StorageEngine(db_path=str(tmp_path / "enc.db"), encryption=eng, encrypted=True)
    try:
        for i in range(12):
            st.add_memory(f"加密分类 cat{i:02d} 独特正文 EncShared-{i:02d}-xyz",
                          category=f"cat{i:02d}", source_agent="srcEnc")
        assert st.rebuild_blind_index()["success"] is True

        cats = [f"cat{i:02d}" for i in range(12)]
        res = st.agent_shared_memories("srcEnc", "dstEnc", categories=cats)
        assert res["shared_count"] == 10
        conn = st._get_conn()
        assert st._blind_index_is_ready(conn)
        for row in conn.execute(
                "SELECT * FROM memories WHERE source_agent='dstEnc'").fetchall():
            assert row["encrypted"] == 1 and row["content"] == ""
    finally:
        st.close()


# ---------------------------------------------------------------- 2. _filter_audit_readable fail-closed


def _bare_handler(mindforge):
    h = object.__new__(api_server.MindForgeAPIHandler)
    h.mindforge = mindforge
    return h


def test_audit_filter_fail_closed_empty_caller_and_missing_deps():
    entries = [{"memory_id": "m-1"}, {"memory_id": "m-2"}]
    storage_ok = types.SimpleNamespace(
        _get_conn=lambda: None, _row_to_entry=lambda r: r)
    privacy_ok = types.SimpleNamespace(check_access=lambda *a: (True, "ok"))
    full_mf = types.SimpleNamespace(storage=storage_ok, privacy_engine=privacy_ok)

    # 空/None caller → []
    assert _bare_handler(full_mf)._filter_audit_readable(entries, "", "") == []
    assert _bare_handler(full_mf)._filter_audit_readable(entries, None, "") == []
    # 空 entries 且无 caller 同样为 []
    assert _bare_handler(full_mf)._filter_audit_readable([], "", "") == []

    # storage / _storage 均缺失 → []
    mf_no_st = types.SimpleNamespace(storage=None, _storage=None, privacy_engine=privacy_ok)
    assert _bare_handler(mf_no_st)._filter_audit_readable(entries, "alice", "") == []

    # mf 为 None → []
    assert _bare_handler(None)._filter_audit_readable(entries, "alice", "") == []

    # privacy 缺失 → []
    mf_no_priv = types.SimpleNamespace(storage=storage_ok, privacy_engine=None)
    assert _bare_handler(mf_no_priv)._filter_audit_readable(entries, "alice", "") == []

    # storage 缺 _get_conn → []
    st_no_conn = types.SimpleNamespace(_row_to_entry=lambda r: r)
    mf_no_conn = types.SimpleNamespace(storage=st_no_conn, privacy_engine=privacy_ok)
    assert _bare_handler(mf_no_conn)._filter_audit_readable(entries, "alice", "") == []

    # storage 缺 _row_to_entry → []
    st_no_row = types.SimpleNamespace(_get_conn=lambda: None)
    mf_no_row = types.SimpleNamespace(storage=st_no_row, privacy_engine=privacy_ok)
    assert _bare_handler(mf_no_row)._filter_audit_readable(entries, "alice", "") == []


def test_audit_filter_valid_caller_still_filters_readable():
    from mindforge.core.mindforge import MindForge
    # 使用临时文件库避免 :memory: 多连接隔离问题
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        mf = MindForge(db_path=os.path.join(td, "m.db"), encrypted=False)
        try:
            pub = mf.add("公开笔记 alpha", privacy=PrivacyLevel.PUBLIC, source_agent="alice")
            priv = mf.add("私有笔记 beta", privacy=PrivacyLevel.PRIVATE, source_agent="bob")
            entries = [{"memory_id": pub.id}, {"memory_id": priv.id}, {"memory_id": "missing"}]
            h = _bare_handler(mf)
            out = h._filter_audit_readable(entries, "alice", "")
            ids = {e["memory_id"] for e in out}
            assert pub.id in ids
            assert priv.id not in ids and "missing" not in ids
            # 空 entries + 合法 caller 原样返回空列表
            assert h._filter_audit_readable([], "alice", "") == []
        finally:
            mf.close()


# ---------------------------------------------------------------- 3. 盲索引同步异常安全


def _open_enc_st(tmp_path, name="blind.db"):
    monkey_eng = EncryptionEngine.from_password(
        "v6930-blind-pass", os.urandom(16), iterations=60000)[0]
    return StorageEngine(db_path=str(tmp_path / name), encryption=monkey_eng,
                         encrypted=True), monkey_eng


def test_blind_sync_failure_rolls_back_business_and_marks_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path)
    try:
        old = st.add_memory("原有盲索引记忆 OriginalToken-8888", category="fact")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        assert st._blind_index_is_ready(conn)
        before_mem_cnt = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        before_blind_rows = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())

        orig_hmac = st._blind_hmac_hexes

        def broken_hmac(tokens):
            raise RuntimeError("injected blind hmac failure after DELETE")

        monkeypatch.setattr(st, "_blind_hmac_hexes", broken_hmac)
        with pytest.raises(RuntimeError, match="injected blind hmac failure"):
            st.add_memory("这次写入必须整体失败回滚 NoCommit-9999", category="fact")

        # 事务已关闭（无悬挂未提交事务），状态持久化为 stale 而非 ready
        assert not conn.in_transaction
        assert not st._blind_index_is_ready(conn)
        state = conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0]
        assert state == "stale"
        # 业务行未落库，且旧盲索引未被半截 DELETE 破坏
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == before_mem_cnt
        after_blind_rows = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        assert after_blind_rows == before_blind_rows
        assert st.get_memory(old.id) is not None

        # 恢复后可重建回 ready
        monkeypatch.setattr(st, "_blind_hmac_hexes", orig_hmac)
        assert st.rebuild_blind_index()["success"] is True
        assert st._blind_index_is_ready(conn)
    finally:
        st.close()


def test_blind_sync_sql_error_reraised_and_stale_persisted(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path, "sqlerr.db")
    try:
        st.add_memory("原始内容 AlphaToken", category="fact")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()

        def op_err(tokens):
            raise sqlite3.OperationalError("simulated sqlite failure")

        monkeypatch.setattr(st, "_blind_extract_tokens", op_err)
        with pytest.raises(sqlite3.OperationalError, match="simulated sqlite failure"):
            st.add_memory("第二条件不会提交 BetaToken", category="fact")
        assert not st._blind_index_is_ready(conn)
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1
    finally:
        st.close()


def test_blind_sync_failure_agent_shared_no_later_partial_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path, "sharefail.db")
    try:
        st.add_memory("AgentA 的共享内容 UniqueShare-1", category="tech", source_agent="agentA")
        st.add_memory("AgentA 的另一条内容 UniqueShare-2", category="tech", source_agent="agentA")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        before_b = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent='agentB'").fetchone()[0]

        def broken_hmac(tokens):
            raise RuntimeError("shared blind sync boom")

        orig_hmac = st._blind_hmac_hexes
        monkeypatch.setattr(st, "_blind_hmac_hexes", broken_hmac)
        with pytest.raises(RuntimeError, match="shared blind sync boom"):
            st.agent_shared_memories("agentA", "agentB", categories=["tech"])

        # agent_shared_memories 无 @_with_rollback 也不能留下半截未提交插入
        assert not conn.in_transaction
        assert not st._blind_index_is_ready(conn)
        monkeypatch.setattr(st, "_blind_hmac_hexes", orig_hmac)
        # 同线程后续另一笔正常写并 commit 时，绝不能把上次失败共享的行夹带提交
        st.add_memory("后续正常写入 NormalAdd", category="general", source_agent="other")
        after_b = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent='agentB'").fetchone()[0]
        assert after_b == before_b
        assert before_b == 0
    finally:
        st.close()


def test_blind_sync_failure_batch_add_never_ready_with_partial_index(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path, "batchfail.db")
    try:
        st.add_memory("批处理基线记忆 Baseline", category="fact")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        before_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())

        def broken_hmac(tokens):
            raise RuntimeError("batch blind sync failure")

        monkeypatch.setattr(st, "_blind_hmac_hexes", broken_hmac)
        with pytest.raises(RuntimeError, match="batch blind sync failure"):
            st.batch_add([
                {"content": f"批次新记忆 {i} UniqBatch", "category": "fact"}
                for i in range(4)
            ])
        # batch_add 内部逐条 SAVEPOINT 释放已落库的行，但盲索引状态必须持久化为
        # stale（绝不保持 ready 掩盖缺失的盲索引行），且盲表不出现半截新行。
        assert not conn.in_transaction
        assert not st._blind_index_is_ready(conn)
        state = conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0]
        assert state == "stale"
        after_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        assert after_blind == before_blind
    finally:
        st.close()


def test_rebuild_blind_index_rejects_outer_transaction_without_rolling_back(tmp_path):
    st, _eng = _open_enc_st(tmp_path, "outertx.db")
    try:
        st.add_memory("外层事务保护测试记忆", category="fact")
        conn = st._get_conn()
        assert st.rebuild_blind_index()["success"] is True

        # 模拟调用方在同一连接上有未提交业务写事务
        conn.execute(
            "INSERT OR REPLACE INTO mindforge_meta(key, value) VALUES('outer_tx_probe', 'alive')")
        assert conn.in_transaction

        res = st.rebuild_blind_index()
        assert res["success"] is False
        assert "transaction" in res["error"]
        # 外部未提交事务未被 rebuild 回滚或提交
        assert conn.in_transaction
        assert conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='outer_tx_probe'").fetchone()[0] == "alive"
        conn.rollback()
        assert conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='outer_tx_probe'").fetchone() is None

        # 非外层事务下正常重建
        assert st.rebuild_blind_index()["success"] is True
        assert st._blind_index_is_ready(conn)
    finally:
        st.close()


def test_blind_sync_failure_update_memory_rolls_back_content_and_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path, "updrollback.db")
    try:
        entry = st.add_memory("更新前原始正文 BeforeUpdate-111", category="fact")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        before_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        before_audit = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='update'").fetchone()[0]
        assert before_blind, "前置条件：目标记忆原有非空盲索引行"

        def broken_hmac(tokens):
            raise RuntimeError("update blind sync boom")

        monkeypatch.setattr(st, "_blind_hmac_hexes", broken_hmac)
        with pytest.raises(RuntimeError, match="update blind sync boom"):
            st.update_memory(entry.id, content="不应落库的新正文 MustNotPersist-222")

        assert not conn.in_transaction
        assert not st._blind_index_is_ready(conn)
        got = st.get_memory(entry.id)
        assert st._plaintext_for_index(got) == "更新前原始正文 BeforeUpdate-111"
        after_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        assert after_blind == before_blind
        after_audit = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='update'").fetchone()[0]
        assert after_audit == before_audit
    finally:
        st.close()


def test_blind_sync_failure_restore_archived_rolls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
    st, _eng = _open_enc_st(tmp_path, "restorollback.db")
    try:
        target = st.add_memory("归档恢复回滚验证记忆 RestoreRollback-555", category="secret")
        assert st.rebuild_blind_index()["success"] is True
        assert st.archive_memories_by_ids([target.id], reason="manual") == 1
        conn = st._get_conn()
        arc_row = conn.execute(
            "SELECT id FROM archived_memories ORDER BY rowid DESC LIMIT 1").fetchone()
        arc_id = arc_row[0]
        before_arc_cnt = conn.execute("SELECT COUNT(*) FROM archived_memories").fetchone()[0]
        before_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())

        def broken_hmac(tokens):
            raise RuntimeError("restore blind sync boom")

        monkeypatch.setattr(st, "_blind_hmac_hexes", broken_hmac)
        with pytest.raises(RuntimeError, match="restore blind sync boom"):
            st.restore_archived(arc_id)

        assert not conn.in_transaction
        assert not st._blind_index_is_ready(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM archived_memories").fetchone()[0] == before_arc_cnt
        # 归档状态未被恢复提交（若原行是 category='trash' 或已删除，保持归档前原状）
        mem_row = conn.execute("SELECT category FROM memories WHERE id = ?", (target.id,)).fetchone()
        assert mem_row is None or mem_row[0] == "trash"
        after_blind = set(
            conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        assert after_blind == before_blind
    finally:
        st.close()


# ---------------------------------------------------------------- 4. 413 drain 连接关闭


def _make_fake_conn(initial_timeout=3.0):
    class FakeConn:
        def __init__(self):
            self.cur = initial_timeout

        def gettimeout(self):
            return self.cur

        def settimeout(self, t):
            self.cur = t

    return FakeConn()


def test_413_drain_timeout_sets_close_connection(monkeypatch):
    monkeypatch.setattr(api_server, "MAX_BODY_SIZE", 1024)

    class SlowRFile:
        def __init__(self):
            self.sent = 0

        def read(self, n):
            # 先发一点字节，然后超时
            if self.sent == 0:
                self.sent += 1
                return b"x" * 64
            import socket as _s
            raise _s.timeout("drain timed out")

    h = object.__new__(api_server.MindForgeAPIHandler)
    h.connection = _make_fake_conn(2.75)
    h.rfile = SlowRFile()
    h.server = types.SimpleNamespace(request_timeout=2.75)
    h.headers = {"Content-Length": str(1024 * 10)}
    h.close_connection = False
    sent = []
    h._send_json = lambda data, status=200: sent.append((status, data))

    ret = h._read_body()
    assert ret is h._BODY_RESPONSE_SENT
    assert sent and sent[0][0] == 413
    assert h.close_connection is True
    assert h.connection.gettimeout() == pytest.approx(2.75)


def test_413_drain_eof_before_declared_length_closes_connection(monkeypatch):
    monkeypatch.setattr(api_server, "MAX_BODY_SIZE", 1024)
    h = object.__new__(api_server.MindForgeAPIHandler)
    h.connection = _make_fake_conn(3.0)
    h.rfile = types.SimpleNamespace(read=lambda n: b"")  # 立即 EOF
    h.server = types.SimpleNamespace(request_timeout=3.0)
    h.headers = {"Content-Length": str(1024 * 10)}
    h.close_connection = False
    h._send_json = lambda data, status=200: None
    assert h._read_body() is h._BODY_RESPONSE_SENT
    assert h.close_connection is True


def test_413_drain_complete_keeps_connection_open(monkeypatch):
    monkeypatch.setattr(api_server, "MAX_BODY_SIZE", 1024)
    full_body = b"x" * (1024 + 50)  # 超过 1024 但小于 cap，客户端全量发送
    h = object.__new__(api_server.MindForgeAPIHandler)
    h.connection = _make_fake_conn(3.0)
    # 精确按 n 切片并推进游标
    state = {"pos": 0}

    def read_exact(n):
        chunk = full_body[state["pos"]:state["pos"] + n]
        state["pos"] += len(chunk)
        return chunk

    h.rfile = types.SimpleNamespace(read=read_exact)
    h.server = types.SimpleNamespace(request_timeout=3.0)
    h.headers = {"Content-Length": str(len(full_body))}
    h.close_connection = False
    sent = []
    h._send_json = lambda data, status=200: sent.append(status)
    assert h._read_body() is h._BODY_RESPONSE_SENT
    assert sent == [413]
    assert state["pos"] == len(full_body)
    assert h.close_connection is False


def test_413_real_socket_closes_when_drain_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(api_server, "MAX_BODY_SIZE", 1024)
    monkeypatch.setattr(api_server, "_rate_limiter", api_server._RateLimiter(1000, 60))
    monkeypatch.setattr(api_server, "_write_limiter", api_server._RateLimiter(1000, 60))
    monkeypatch.setenv("MINDFORGE_API_KEY", "")
    monkeypatch.setenv("MINDFORGE_ALLOW_NOAUTH", "1")

    from mindforge.core.mindforge import MindForge
    mf = MindForge(db_path=str(tmp_path / "api413.db"), encrypted=False)

    class Handler(api_server.MindForgeAPIHandler):
        mindforge = mf

    srv = api_server.BoundedThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=6.0)
        s.settimeout(6.0)
        body_declared = 100_000
        req = (
            f"POST /api/memories HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {body_declared}\r\n"
            f"Connection: keep-alive\r\n\r\n"
        ).encode("ascii") + b"x" * 100  # 只发 100 字节，声明 100KB
        s.sendall(req)

        try:
            # 读取完整 413 响应头（drain 超时约 2s）
            buf = b""
            hdr_deadline = time.time() + 6.0
            while b"\r\n\r\n" not in buf and time.time() < hdr_deadline:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            assert b"413" in buf.split(b"\r\n", 1)[0], buf[:200]

            # 服务端 drain 不完整后应关闭 socket：继续 recv 最终返回 EOF（而非收到第二个响应）
            got_eof = False
            eof_deadline = time.time() + 4.0
            while time.time() < eof_deadline:
                chunk = s.recv(4096)
                if not chunk:
                    got_eof = True
                    break
            assert got_eof, "drain 不完整时服务端必须关闭连接（recv 返回 EOF）"
        finally:
            s.close()

        # 服务器本身保持健康，新连接可正常访问
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c.request("GET", "/api/health")
            r = c.getresponse()
            assert r.status == 200
            r.read()
        finally:
            c.close()
    finally:
        srv.shutdown()
        srv.server_close()
        mf.close()


# ---------------------------------------------------------------- 5. 工作流 concurrency 与门禁


def test_workflows_concurrency_and_guards():
    for rel, key_expr in (
        (".github/workflows/publish-pypi.yml", "release-publish-${{ github.workflow }}"),
        (".github/workflows/release.yml", "release-publish-${{ github.workflow }}"),
    ):
        raw = (REPO_ROOT / rel).read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
        conc = data.get("concurrency")
        assert isinstance(conc, dict), f"{rel} 缺少顶层 concurrency"
        assert conc["cancel-in-progress"] is False
        assert conc["group"].startswith(key_expr)

    pub_raw = (REPO_ROOT / ".github/workflows/publish-pypi.yml").read_text(encoding="utf-8")
    assert "GH_TOKEN: ${{ github.token }}" in pub_raw
    assert "release_gate.py" in pub_raw
    assert "https://pypi.org/pypi/mindforge-memory/${VERSION}/json" in pub_raw
    assert pub_raw.index("GH_TOKEN: ${{ github.token }}") < pub_raw.index("scripts/release_gate.py")

    # concurrency group 解析：release 事件与标签触发的 workflow_run 映射到同一 tag 组
    rel_group = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    )["concurrency"]["group"]
    assert "github.event.inputs.tag" in rel_group and "github.ref_name" in rel_group
    pub_group = yaml.safe_load(pub_raw)["concurrency"]["group"]
    assert "github.event.release.tag_name" in pub_group
    assert "github.event.workflow_run.head_branch" in pub_group
