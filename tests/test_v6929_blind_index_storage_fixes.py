# -*- coding: utf-8 -*-
"""v6.9.29 存储与测试隔离修复回归测试。

覆盖：
- 盲索引全量重建单事务原子性、失败回滚不假 ready、key_generation 漂移回滚、
  并发 double-check / 跨进程重建文件锁回退、非 ready 窗口回退 warning 与遥测；
- restore_archived 同事务盲索引同步（无需重建即可盲查命中、无孤儿盲行）；
- vector_search categories / layers SQL 下推不被无关高分挤掉；
- agent_shared_memories 加密库密文落库、无 FTS 明文、enc_cnt==total、
  盲索引同步与明文去重（含明文库回归）；
- rotate_backups 混合文件/冷备/隐藏/子目录/symlink/dry_run/同 mtime 不变量。
"""

import contextlib
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mindforge.core.backup_retention import rotate_backups
from mindforge.core.encryption import EncryptionEngine
from mindforge.core.storage import StorageEngine
from mindforge.core.types import MemoryLayer


def _make_eng(password: str = "tessa-v6929-pass") -> EncryptionEngine:
    return EncryptionEngine.from_password(password, os.urandom(16), iterations=60000)[0]


def _open_encrypted(tmp_path: Path, name: str = "enc.db"):
    db_path = tmp_path / name
    eng = _make_eng(name)
    st = StorageEngine(db_path=str(db_path), encryption=eng, encrypted=True)
    return st, eng, db_path


def _bulk_insert_encrypted(st: StorageEngine, eng: EncryptionEngine, rows, category: str = "fact", base_ts: float = 1_700_000_000.0) -> None:
    """批量写入真实加密行（rows: [(memory_id, content, ts_offset)]），加速造规模数据。"""
    conn = st._get_conn()
    payload = []
    for mid, content, off in rows:
        blob = eng.encrypt(content)
        ts = base_ts + off
        payload.append((
            mid, "", blob.ciphertext, blob.nonce, blob.salt, category, "[]",
            "INTERNAL", "MEDIUM", "text", "short_term", "", "", ts, ts, ts,
            0, 0, 0.0, 1.0, 0, 0, "{}", 1,
        ))
    conn.executemany("""
        INSERT INTO memories (
            id, content, ciphertext, nonce, salt, category, tags, privacy,
            importance, memory_type, layer, source_session, source_agent,
            created_at, updated_at, last_accessed_at, access_count,
            consolidation_count, forgetting_score, strength, starred, pinned,
            metadata, encrypted
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, payload)
    conn.commit()


def _expected_token_hashes(st: StorageEngine, text: str) -> set:
    toks = st._blind_extract_tokens(text)
    return set(st._blind_hmac_hexes(toks))


# ---------------------------------------------------------------- 盲索引原子性与并发


def test_rebuild_atomic_batches_and_token_ledger_consistency(tmp_path):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        # 跨越 1000 批次边界（2305 条有效 + 3 条 trash 不入索引）
        rows = [(f"atomic-{i:04d}", f"批量原子盲索引测试内容编号ax{i} unique_{i % 37}", i) for i in range(2305)]
        _bulk_insert_encrypted(st, eng, rows, category="fact")
        _bulk_insert_encrypted(st, eng, [("trash-1", "垃圾箱盲索引排除词zx", 1)], category="trash")

        res = st.rebuild_blind_index()
        assert res["success"] is True and res["indexed"] == 2305

        conn = st._get_conn()
        assert st._blind_index_is_ready(conn)
        meta = dict(conn.execute(
            "SELECT key, value FROM mindforge_meta WHERE key IN "
            "('key_generation', 'blind_index_key_generation', 'blind_index_state')"
        ).fetchall())
        assert meta["blind_index_state"] == "ready"
        assert meta["blind_index_key_generation"] == meta["key_generation"] == res["key_generation"]

        # 盲表无孤儿 memory_id、无 trash 行，且与全库逐条 token 重算对账完全一致
        orphan_cnt = conn.execute(
            "SELECT COUNT(*) FROM memory_blind_index bi LEFT JOIN memories m ON m.id = bi.memory_id "
            "WHERE m.id IS NULL OR m.category = 'trash'"
        ).fetchone()[0]
        assert orphan_cnt == 0

        # 抽取抽样行核对哈希集合一致 + 全量 memory_id 覆盖非 trash 行
        distinct_indexed_mids = {r[0] for r in conn.execute(
            "SELECT DISTINCT memory_id FROM memory_blind_index").fetchall()}
        expected_mids = {r[0] for r in conn.execute(
            "SELECT id FROM memories WHERE category != 'trash'").fetchall()}
        assert distinct_indexed_mids == expected_mids

        for mid in ("atomic-0000", "atomic-1023", "atomic-2304"):
            row_entry = st._row_to_entry(conn.execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone())
            assert row_entry is not None
            plain = st.decrypt_content(row_entry)
            actual = {r[0] for r in conn.execute(
                "SELECT token_hash FROM memory_blind_index WHERE memory_id = ?", (mid,)).fetchall()}
            assert actual == _expected_token_hashes(st, plain)
    finally:
        st.close()


def test_rebuild_failure_rolls_back_mid_batch_and_marks_stale(tmp_path, monkeypatch):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        rows = [(f"rb-{i:04d}", f"回滚验证原始内容 rbword{i}", i) for i in range(1300)]
        _bulk_insert_encrypted(st, eng, rows)
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        before_rows = set(conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())

        # 跨批次后（>1000 行，第一批已 executemany 未 commit）注入异常
        orig_plain = st._plaintext_for_index
        counter = {"n": 0}

        def flaky_plain(entry):
            counter["n"] += 1
            if counter["n"] > 1100:
                raise RuntimeError("injected mid-batch failure")
            return orig_plain(entry)

        monkeypatch.setattr(st, "_plaintext_for_index", flaky_plain)
        res = st.rebuild_blind_index()
        assert counter["n"] > 1000  # 确认真的跑进了第二批
        assert res["success"] is False and res["error"] == "rebuild failed"

        # 独立小事务把状态标 stale（不假 ready），索引表回滚到重建前完整快照
        assert not st._blind_index_is_ready(conn)
        state = conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0]
        assert state == "stale"
        after_rows = set(conn.execute("SELECT token_hash, memory_id FROM memory_blind_index").fetchall())
        assert after_rows == before_rows

        # 去除故障注入后恢复 ready 可重建成功
        monkeypatch.setattr(st, "_plaintext_for_index", orig_plain)
        assert st.rebuild_blind_index()["success"] is True
        assert st._blind_index_is_ready(conn)
    finally:
        st.close()


def test_rebuild_key_generation_drift_in_tx_rolls_back(tmp_path, monkeypatch):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        st.add_memory("密钥代际变化验证内容 alpha", category="fact")
        assert st.rebuild_blind_index()["success"] is True
        conn = st._get_conn()
        orig_kg = conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0]

        orig_hmac = st._blind_hmac_hexes
        mutated = {"done": False}

        def hmac_and_bump(tokens):
            out = orig_hmac(tokens)
            if not mutated["done"] and out:
                mutated["done"] = True
                # 同一连接内模拟代际字段变化（提交由外层重建事务统一处理）
                conn.execute(
                    "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                    "VALUES('key_generation', '888')")
            return out

        monkeypatch.setattr(st, "_blind_hmac_hexes", hmac_and_bump)
        res = st.rebuild_blind_index()
        assert mutated["done"] is True
        assert res["success"] is False
        assert not st._blind_index_is_ready(conn)
        # 代际篡改随事务整体回滚（库内仍是原 key_generation），状态标 stale 不假 ready
        kg = conn.execute("SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0]
        assert kg == orig_kg and kg != "888"
        assert conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0] == "stale"
    finally:
        st.close()


def test_concurrent_two_threads_single_full_scan_and_gate_double_check(tmp_path, monkeypatch):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        _bulk_insert_encrypted(
            st, eng,
            [(f"cc-{i:03d}", f"并发重建去重内容 ccword{i}", i) for i in range(160)],
        )
        conn = st._get_conn()

        # 锁文件桩为 nullcontext，使两个线程都进入 _write_gate，专门验证闸内 double-check
        monkeypatch.setattr(
            "mindforge.core.filelock.exclusive_file_lock",
            lambda path, timeout=60.0: contextlib.nullcontext(),
        )

        scanned_lock = threading.Lock()
        scan_counter = {"rows": 0}
        orig_plain = st._plaintext_for_index

        def counting_plain(entry):
            with scanned_lock:
                scan_counter["rows"] += 1
            time.sleep(0.0005)  # 放大并发窗口，让两线程同时进入调用
            return orig_plain(entry)

        monkeypatch.setattr(st, "_plaintext_for_index", counting_plain)
        barrier = threading.Barrier(2)
        results, errors = [], []

        def worker():
            try:
                barrier.wait(timeout=10)
                results.append(st.rebuild_blind_index())
            except Exception as exc:  # noqa: BLE001 - 测试收集线程异常统一断言
                errors.append(exc)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=60)
        t2.join(timeout=60)

        assert not errors, f"worker 异常: {errors}"
        assert not t1.is_alive() and not t2.is_alive()
        assert len(results) == 2 and all(r["success"] is True for r in results)
        # 第二个进闸线程命中 double-check 返回 already_ready，全库只完整扫描了一次 160 行
        assert any(r.get("already_ready") for r in results), results
        assert scan_counter["rows"] == 160
        assert st._blind_index_is_ready(conn)
        mid_count = conn.execute(
            "SELECT COUNT(DISTINCT memory_id) FROM memory_blind_index").fetchone()[0]
        assert mid_count == 160
    finally:
        st.close()


def test_cross_process_rebuild_lock_busy_falls_back_without_crash(tmp_path, monkeypatch, caplog):
    st, eng, db_path = _open_encrypted(tmp_path)
    try:
        for i in range(20):
            st.add_memory(f"窗口回退普通填充内容 filler{i}", category="fact")
        target = st.add_memory("窗口回退独特词 fallbackanchor99", category="fact")
        # 确认盲索引未 ready，并持跨进程锁阻止本进程获取重建锁
        monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")

        holder_code = (
            "import sys, time\n"
            "from mindforge.core.filelock import exclusive_file_lock\n"
            f"with exclusive_file_lock(r'{str(db_path) + '.blind-index.lock'}', timeout=5.0):\n"
            "    print('LOCKED', flush=True)\n"
            "    time.sleep(15)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", holder_code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            line = proc.stdout.readline().strip()
            assert line == "LOCKED", f"子进程未成功持锁: {line}, {proc.stderr.read()}"

            res = st.rebuild_blind_index()
            assert res["success"] is False and res["error"] == "rebuild lock busy"

            # fuzzy_search 触发透明重建遇锁繁忙 → 不抛崩、回退窗口扫描并如实给遥测与 warning
            t0 = time.monotonic()
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                hits = st.fuzzy_search(
                    "fallbackanchor99", limit=5, threshold=0.3, candidate_limit=5)
            elapsed = time.monotonic() - t0
            assert elapsed < 5.0  # 非阻塞文件锁，不长时间卡死查询

            meta = st._last_fuzzy_meta
            assert meta["blind_index"] is False and isinstance(meta["blind_index"], bool)
            assert meta["candidate_truncated"] is True  # total_cand=21 > candidate_limit=5 且回退窗口
            assert 0.0 < meta["candidate_coverage"] < 1.0
            # 目标为最新写入记忆（created_at DESC 排第一），回退窗口内可命中
            assert any(h["entry"].id == target.id for h in hits)
            joined = "\n".join(r.getMessage() for r in caplog.records)
            assert "盲索引未就绪，回退候选窗口扫描" in joined
            assert "rebuild lock busy" in joined
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
    finally:
        st.close()


def test_fuzzy_blind_fallback_and_coverage_telemetry_accurate(tmp_path, monkeypatch):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
        # 60 条普通词记忆 + 2 条仅共享稀有 token 的记忆
        _bulk_insert_encrypted(
            st, eng,
            [(f"cov-fill-{i}", f"普通背景语料填充{ i }号" , i) for i in range(60)],
        )
        m1 = st.add_memory("稀有密码短语BlueWhaleAnchor", category="fact")
        m2 = st.add_memory("BlueWhaleAnchor 另一处提及", category="fact")
        assert st.rebuild_blind_index()["success"] is True

        # 盲索引仅命中 2 条（< candidate_limit=50），candidate_coverage 不得报 50/62≈80.6%
        hits = st.fuzzy_search("BlueWhaleAnchor", limit=10, threshold=0.3, candidate_limit=50)
        assert {h["entry"].id for h in hits} == {m1.id, m2.id}
        meta = st._last_fuzzy_meta
        assert meta["blind_index"] is True and isinstance(meta["blind_index"], bool)
        assert meta["blind_fallback"] is False
        assert meta["candidates_scanned"] <= 2
        expected_cov = round(meta["candidates_scanned"] / meta["total_candidates"], 6)
        assert meta["candidate_coverage"] == pytest.approx(expected_cov)
        assert meta["candidate_coverage"] < 0.1

        # 盲索引无候选命中时透明回退窗口扫描：blind_index 必须如实为 False，blind_fallback=True
        hits_fb = st.fuzzy_search("zzqqnnppmm", limit=5, threshold=0.0, candidate_limit=10)
        assert isinstance(hits_fb, list)
        meta_fb = st._last_fuzzy_meta
        assert meta_fb["blind_index"] is False
        assert meta_fb["blind_fallback"] is True
        assert 0.0 <= meta_fb["candidate_coverage"] <= 1.0
    finally:
        st.close()


# ---------------------------------------------------------------- restore_archived 盲索引同步


@pytest.mark.parametrize("hard_delete_before_restore", [False, True])
def test_restore_archived_syncs_blind_index_without_rebuild(tmp_path, monkeypatch, hard_delete_before_restore):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
        _bulk_insert_encrypted(
            st, eng, [(f"arc-fill-{i}", f"归档恢复填充记忆 {i}", i) for i in range(40)])
        content = "归档机密恢复独特标记 RestoreFalcon-332 密语"
        target = st.add_memory(content, category="secret", source_agent="alice")
        assert st.rebuild_blind_index()["success"] is True

        conn = st._get_conn()
        assert st.archive_memories_by_ids([target.id], reason="manual") == 1

        if hard_delete_before_restore:
            # 模拟原行已物理删除，走 restore_archived 的 INSERT 新行分支
            conn.execute("DELETE FROM memories WHERE id = ?", (target.id,))
            conn.execute("DELETE FROM memory_blind_index WHERE memory_id = ?", (target.id,))
            conn.commit()

        arch_id = conn.execute(
            "SELECT id FROM archived_memories WHERE original_id = ?", (target.id,)
        ).fetchone()[0]

        # 严禁重建：restore_archived 与随后的盲查 fuzzy_search 都不得触发全量重建
        def forbid_rebuild():
            raise AssertionError("restore_archived 后不应触发全量重建")

        monkeypatch.setattr(st, "rebuild_blind_index", forbid_rebuild)
        restored = st.restore_archived(arch_id)
        assert restored["restored"] is True

        assert st._blind_index_is_ready(conn)
        state = conn.execute(
            "SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()[0]
        assert state == "ready"

        # 找出恢复后库内有效行（existing 更新分支沿用原 id；硬删 INSERT 分支为新 uuid）
        active_rows = conn.execute(
            "SELECT id FROM memories WHERE category = 'secret' AND category != 'trash'"
        ).fetchall()
        assert len(active_rows) == 1
        restored_mid = active_rows[0][0]

        actual_hashes = {r[0] for r in conn.execute(
            "SELECT token_hash FROM memory_blind_index WHERE memory_id = ?", (restored_mid,)).fetchall()}
        assert actual_hashes == _expected_token_hashes(st, content)
        # 全表无孤儿盲行
        orphan_cnt = conn.execute(
            "SELECT COUNT(*) FROM memory_blind_index bi LEFT JOIN memories m ON m.id = bi.memory_id "
            "WHERE m.id IS NULL"
        ).fetchone()[0]
        assert orphan_cnt == 0

        # 直接盲索引检索命中（total_cand=41 > candidate_limit=5 确保走盲索引候选路径）
        hits = st.fuzzy_search("RestoreFalcon-332", limit=5, threshold=0.3, candidate_limit=5)
        assert any(h["entry"].id == restored_mid for h in hits)
        assert st._last_fuzzy_meta["blind_index"] is True
    finally:
        st.close()


# ---------------------------------------------------------------- vector_search 过滤前置


def test_vector_search_categories_and_layers_pushdown_fills_top_k(tmp_path, monkeypatch):
    monkeypatch.setattr(StorageEngine, "embedding_engine", property(lambda self: None))
    st = StorageEngine(db_path=str(tmp_path / "vec.db"), encrypted=False)
    try:
        now = time.time()
        conn = st._get_conn()

        def insert_with_vec(vec4, category, layer, ts):
            entry = st.add_memory("向量占位", category=category, layer=layer)
            conn.execute("UPDATE memories SET created_at = ? WHERE id = ?", (ts, entry.id))
            conn.execute(
                "INSERT INTO memory_embeddings (memory_id, embedding, dimension, created_at) "
                "VALUES (?, ?, ?, ?)",
                (entry.id, struct.pack("<4f", *vec4), 4, ts),
            )
            return entry

        # 80 条高分（score=1.0）无关类别向量排在最前（最新），目标向量得分更低且排最后
        for i in range(80):
            insert_with_vec((1.0, 0.0, 0.0, 0.0), "noise_cat", MemoryLayer.SHORT_TERM, now + i)
        targets = [
            insert_with_vec((0.9, 0.1, 0.0, 0.0), "target_cat", MemoryLayer.SHORT_TERM, now - 1000 + i)
            for i in range(6)
        ]
        long_targets = [
            insert_with_vec((0.8, 0.2, 0.0, 0.0), "target_cat", MemoryLayer.LONG_TERM, now - 2000 + i)
            for i in range(4)
        ]
        conn.commit()

        res = st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0], top_k=5, categories=["target_cat"])
        assert len(res) == 5
        assert {h["entry"].id for h in res} <= {e.id for e in targets}
        assert all(h["entry"].category == "target_cat" for h in res)

        # layers + categories 同时过滤：long_term 层仅 4 条，全部返回且不被 short_term 挤掉
        res_lt = st.vector_search(
            query_vector=[1.0, 0.0, 0.0, 0.0], top_k=6,
            categories=["target_cat"], layers=[MemoryLayer.LONG_TERM])
        assert len(res_lt) == 4
        assert {h["entry"].id for h in res_lt} == {e.id for e in long_targets}

        # 空列表语义保持“不过滤”，不存在分类返回空列表不抛错
        assert len(st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0], top_k=3, categories=[])) == 3
        assert st.vector_search(query_vector=[1.0, 0.0, 0.0, 0.0], top_k=3, categories=["missing_cat"]) == []
    finally:
        st.close()


# ---------------------------------------------------------------- agent_shared_memories 加密与明文


def test_agent_shared_memories_encrypted_preserves_invariants(tmp_path, monkeypatch):
    st, eng, _ = _open_encrypted(tmp_path)
    try:
        monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
        shared_text = "跨 Agent 加密共享独特标记 ShareFalconSecret-7788 深度知识"
        dup_text = "双方已有的重复共享短语 CommonDup-99"
        m1 = st.add_memory(shared_text, category="tech", source_agent="agentA")
        st.add_memory(dup_text, category="tech", source_agent="agentA")
        st.add_memory("生活类不该按 tech 共享", category="life", source_agent="agentA")
        b_existing = st.add_memory(dup_text, category="tech", source_agent="agentB")
        _bulk_insert_encrypted(
            st, eng, [(f"share-fill-{i}", f"共享填充记忆 {i}", i) for i in range(15)])

        assert st.rebuild_blind_index()["success"] is True

        res = st.agent_shared_memories("agentA", "agentB", categories=["tech"])
        assert res["shared_count"] == 1  # dup_text 去重、life 分类过滤
        assert res["details"][0]["source_id"] == m1.id
        assert res["details"][0]["content_preview"] == shared_text[:60]
        assert res["details"][0]["category"] == "tech"

        conn = st._get_conn()
        b_rows = conn.execute(
            "SELECT rowid, * FROM memories WHERE source_agent = 'agentB' AND category != 'trash'"
        ).fetchall()
        assert len(b_rows) == 2  # 原有 1 + 新共享 1
        new_rows = [r for r in b_rows if r["id"] != b_existing.id]
        assert len(new_rows) == 1
        nrow = new_rows[0]
        assert nrow["encrypted"] == 1
        assert nrow["content"] == ""  # content 列不落明文
        assert nrow["ciphertext"] and nrow["nonce"] and nrow["salt"]
        assert shared_text.encode("utf-8") not in bytes(nrow["ciphertext"])

        # 加密库无新增明文 FTS 行（所有 agentB 行的 rowid 在 memory_fts 中均 0 条）
        fts_cnt = conn.execute(
            "SELECT COUNT(*) FROM memory_fts WHERE rowid IN "
            "(SELECT rowid FROM memories WHERE source_agent = 'agentB')"
        ).fetchone()[0]
        assert fts_cnt == 0

        # 全库加密不变量：非 trash 行全部 encrypted=1，enc_cnt == total
        total_cnt = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE category != 'trash'").fetchone()[0]
        enc_cnt = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE encrypted = 1 AND category != 'trash'").fetchone()[0]
        assert enc_cnt == total_cnt

        # get_memory + decrypt_content 读出正确明文
        got = st.get_memory(nrow["id"])
        assert got is not None and got.encrypted
        assert st.decrypt_content(got) == shared_text

        # 盲索引同事务同步（未重建仍 ready，直接盲查命中新共享行）
        blind_hashes = {r[0] for r in conn.execute(
            "SELECT token_hash FROM memory_blind_index WHERE memory_id = ?", (nrow["id"],)).fetchall()}
        assert blind_hashes == _expected_token_hashes(st, shared_text)
        monkeypatch.setattr(
            st, "rebuild_blind_index",
            lambda: (_ for _ in ()).throw(AssertionError("不应重建")))
        hits = st.fuzzy_search("ShareFalconSecret-7788", limit=5, threshold=0.3, candidate_limit=5)
        assert any(h["entry"].id == nrow["id"] for h in hits)
        assert st._last_fuzzy_meta["blind_index"] is True

        # 再次共享去重（加密库按解密后明文比对），不产生新行
        res2 = st.agent_shared_memories("agentA", "agentB", categories=["tech"])
        assert res2["shared_count"] == 0

        # dry_run 预览不实际插入、不破坏计数
        st.add_memory("A 的新内容供 dry_run 预览", category="tech", source_agent="agentA")
        before_total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        res_dry = st.agent_shared_memories("agentA", "agentB", categories=["tech"], dry_run=True)
        assert res_dry["shared_count"] == 1 and res_dry["dry_run"] is True
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == before_total
    finally:
        st.close()


def test_agent_shared_memories_plaintext_unchanged(tmp_path):
    st = StorageEngine(db_path=str(tmp_path / "plain.db"), encrypted=False)
    try:
        st.add_memory("明文共享知识 Alpha", category="tech", source_agent="agent1")
        st.add_memory("明文去重内容 Beta", category="tech", source_agent="agent1")
        st.add_memory("明文去重内容 Beta", category="tech", source_agent="agent2")

        res = st.agent_shared_memories("agent1", "agent2")
        assert res["shared_count"] == 1
        assert res["details"][0]["content_preview"] == "明文共享知识 Alpha"

        conn = st._get_conn()
        rows = conn.execute(
            "SELECT id, content, encrypted, rowid FROM memories WHERE source_agent = 'agent2'"
        ).fetchall()
        assert len(rows) == 2
        new_r = [r for r in rows if r[1] == "明文共享知识 Alpha"]
        assert len(new_r) == 1 and new_r[0][2] == 0
        fts_cnt = conn.execute(
            "SELECT COUNT(*) FROM memory_fts WHERE rowid = ?", (new_r[0][3],)).fetchone()[0]
        assert fts_cnt == 1  # 明文库照常写 FTS
        assert st.get_memory(new_r[0][0]).content == "明文共享知识 Alpha"
        assert st.agent_shared_memories("agent1", "agent2")["shared_count"] == 0
    finally:
        st.close()


# ---------------------------------------------------------------- rotate_backups 不变量（不改实现）


def test_rotate_backups_mixed_entries_dry_run_keep_and_actual(tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    outside = tmp_path / "outside_target.db"
    outside.write_bytes(b"external")

    now = time.time()
    normal_files = []
    for i in range(5):
        p = bdir / f"memory_backup_2026122{i}.db"
        p.write_bytes(b"backup")
        ts = now - (10 - i) * 3600  # i=4 最新，i=0 最旧
        os.utime(p, (ts, ts))
        normal_files.append(p)

    cold_hidden = bdir / ".memory_backup_hidden.db"
    cold_hidden.write_bytes(b"cold")
    cold_pre = bdir / "memory_backup_pre-restore-cold-2026.db"
    cold_pre.write_bytes(b"pre")
    sub_dir = bdir / "memory_backup_fake_dir.db"
    sub_dir.mkdir()
    inner_file = sub_dir / "keep.db"
    inner_file.write_bytes(b"inner")
    unrelated = bdir / "notes.txt"
    unrelated.write_text("do not touch", encoding="utf-8")

    link = bdir / "memory_backup_link.db"
    link_created = True
    try:
        link.symlink_to(outside)
    except OSError:
        link_created = False

    # dry_run=True 零删除，keep=2 精确保留最新 2 份
    dry = rotate_backups(bdir, keep=2, dry_run=True)
    expected_deleted = {str(p) for p in normal_files[:3]}
    assert dry["success"] and dry["dry_run"]
    assert set(dry["deleted"]) == expected_deleted
    assert dry["kept_count"] == 2 and dry["errors"] == []
    assert all(p.exists() for p in normal_files)

    # 真实轮转：仅删超出的 3 份旧备份；冷备/隐藏/目录/子文件/无关文件/symlink 目标全保留
    real = rotate_backups(bdir, keep=2, dry_run=False)
    assert real["success"] and not real["dry_run"]
    assert set(real["deleted"]) == expected_deleted and real["kept_count"] == 2
    assert normal_files[3].exists() and normal_files[4].exists()
    for p in normal_files[:3]:
        assert not p.exists()
    assert cold_hidden.exists() and cold_pre.exists()
    assert sub_dir.is_dir() and inner_file.exists() and unrelated.exists()
    assert outside.exists()
    if link_created:
        assert link.exists()


def test_rotate_backups_same_mtime_deterministic_tiebreak(tmp_path):
    now_fixed = 1_700_000_000
    names = [f"memory_backup_{suffix}.db" for suffix in ("a", "b", "c", "d")]
    for name in names:
        p = tmp_path / name
        p.write_bytes(b"same-mtime")
        os.utime(p, (now_fixed, now_fixed))

    # mtime 相同时按文件名降序 tie-break：d、c 最新保留，b、a 清理
    res = rotate_backups(tmp_path, keep=2, dry_run=True)
    expected = {str(tmp_path / "memory_backup_a.db"), str(tmp_path / "memory_backup_b.db")}
    assert res["success"] and set(res["deleted"]) == expected and res["kept_count"] == 2

    res_real = rotate_backups(tmp_path, keep=2, dry_run=False)
    assert res_real["success"] and set(res_real["deleted"]) == expected and res_real["kept_count"] == 2
    assert (tmp_path / "memory_backup_c.db").exists() and (tmp_path / "memory_backup_d.db").exists()
    assert not (tmp_path / "memory_backup_a.db").exists() and not (tmp_path / "memory_backup_b.db").exists()
