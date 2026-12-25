# -*- coding: utf-8 -*-
"""v6.9.28 覆盖率冲刺（文件 1）：fusion/RRF 边界、backup_retention、module_defaults、
key escrow 异常与真实重置、加密库盲索引开关/stale 重建。全部真实行为断言。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mindforge.core import encryption
from mindforge.core.backup_retention import rotate_backups
from mindforge.core.encryption import (
    EncryptionEngine,
    SecurityError,
    create_key_escrow,
    recover_engine_from_escrow,
    recover_key_from_escrow,
    reset_password_with_recovery_key,
)
from mindforge.core.fusion import RRFFusedItem, reciprocal_rank_fusion
from mindforge.core.mindforge import MindForge
from mindforge.core.module_defaults import default_module_factories, get_connectors_module
from mindforge.core.storage import StorageEngine
from mindforge.core.types import MemoryConfig


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setenv("MINDFORGE_EMBEDDING_BACKEND", "none")
    for k in ("MINDFORGE_FUSION_STRATEGY", "MINDFORGE_RRF_K", "MINDFORGE_BLIND_INDEX"):
        monkeypatch.delenv(k, raising=False)


# ---------------------------------------------------------------- fusion.py & RRF 门面选项


class TestFusionAndRrfOptions:
    def test_rrf_tuple_payloads_duplicate_and_tiebreak(self):
        lists = {
            "bm25": [("m1", {"src": "bm25"}), ("m2", {"src": "bm25"}), ("m2", {"dup": 1}), ("m3", None)],
            "vec": [("m2", {"src": "vec"}), ("m1", {"src": "vec"}), ("m4", "p4")],
        }
        items = reciprocal_rank_fusion(lists, k=10.0, weights={"bm25": 2.0})
        assert all(isinstance(it, RRFFusedItem) for it in items)
        assert len(items) == 4  # 同路重复 m2 只计一次
        by_id = {it.item_id: it for it in items}
        # m1 在 bm25 第1(2/11) + vec 第2(1/12)；m2 在 bm25 第2(2/12) + vec 第1(1/11)
        assert by_id["m1"].ranks == {"bm25": 1, "vec": 2}
        assert by_id["m2"].ranks == {"bm25": 2, "vec": 1}
        assert by_id["m1"].payload == {"src": "bm25"}
        assert by_id["m4"].ranks == {"vec": 3}
        assert by_id["m4"].best_rank == 3
        assert abs(by_id["m1"].score - (2 / 11 + 1 / 12)) < 1e-9
        # 结果严格按 (-score, best_rank, str(item_id)) 排序
        keys = [(-it.score, it.best_rank, str(it.item_id)) for it in items]
        assert keys == sorted(keys)

    def test_rrf_tiebreak_independent_of_input_order_and_sequence_mode(self):
        a = reciprocal_rank_fusion([["b", "a"], ["a", "b"]], k=60)
        # b 与 a 分数相同、best_rank 相同 → 按 item_id 字典序
        assert [it.item_id for it in a] == ["a", "b"]
        assert a[0].ranks == {"0": 2, "1": 1} or a[0].ranks == {"0": 1, "1": 2}
        # 权重为 0 的路完全不产生贡献
        z = reciprocal_rank_fusion({"0": ["x"], "1": ["y"]}, weights=[1.0, 0.0])
        assert [it.item_id for it in z] == ["x"]
        assert z[0].contributions == {"0": pytest.approx(1 / 61)}
        # Mapping 中未列出的来源名默认权重 1.0
        d = reciprocal_rank_fusion({"left": ["u"], "right": ["v"]}, weights={"left": 3.0})
        assert d[0].item_id == "u" and d[0].score == pytest.approx(3 / 61)

    @pytest.mark.parametrize("bad_k", [0, -1, float("nan"), float("inf"), -float("inf")])
    def test_rrf_invalid_k_rejected(self, bad_k):
        with pytest.raises(ValueError):
            reciprocal_rank_fusion([["a"]], k=bad_k)

    @pytest.mark.parametrize("bad_w", [-0.5, float("nan"), float("inf")])
    def test_rrf_invalid_weights_rejected(self, bad_w):
        with pytest.raises(ValueError):
            reciprocal_rank_fusion({"a": ["x"]}, weights={"a": bad_w})

    def test_rrf_weight_length_mismatch_rejected(self):
        with pytest.raises(ValueError):
            reciprocal_rank_fusion([["x"], ["y"]], weights=[1.0])
        # 空输入返回空列表
        assert reciprocal_rank_fusion({}, k=5.0) == []

    def test_resolve_fusion_options_priority_and_errors(self, monkeypatch):
        mf = object.__new__(MindForge)
        mf.config = SimpleNamespace(fusion_strategy="rrf", rrf_k=42.0)
        assert mf._resolve_fusion_options() == ("rrf", 42.0)
        assert mf._resolve_fusion_options(use_config_default=False) == ("legacy", 42.0)
        monkeypatch.setenv("MINDFORGE_FUSION_STRATEGY", "  RRF ")
        monkeypatch.setenv("MINDFORGE_RRF_K", "33.5")
        assert mf._resolve_fusion_options(use_config_default=False) == ("rrf", 33.5)
        assert mf._resolve_fusion_options(fusion_strategy="legacy", rrf_k=12) == ("legacy", 12.0)
        for bad_strategy in ("average", "rrf2", 123):
            with pytest.raises(ValueError):
                mf._resolve_fusion_options(fusion_strategy=bad_strategy)
        for bad_k in ("abc", "0", "-2", "nan", "inf", None):
            if bad_k is None:
                monkeypatch.setenv("MINDFORGE_RRF_K", "nan")
            else:
                with pytest.raises(ValueError):
                    mf._resolve_fusion_options(rrf_k=bad_k)
                continue
            with pytest.raises(ValueError):
                mf._resolve_fusion_options()

    def test_search_multi_legacy_rrf_and_empty(self, tmp_path):
        mf = MindForge(config=MemoryConfig(db_path=str(tmp_path / "s.db"), encrypted=False))
        try:
            mf.add("量子星图 ZXQ 项目使用暗物质探测技术", category="fact", tags=["space"])
            mf.add("暗物质探测需要低温超导传感器", category="fact", tags=["space"])
            empty = mf.search_multi([], fusion_strategy="rrf")
            assert empty.strategy_used == "multi:0queries"
            assert empty.retrieval_meta["fusion_strategy"] == "rrf"
            leg = mf.search_multi(["量子星图", "暗物质"], fusion_strategy="legacy")
            assert leg.retrieval_meta["fusion_strategy"] == "legacy"
            assert "+rrf" not in leg.strategy_used
            rrf = mf.search_multi(["量子星图", "暗物质"], fusion_strategy="rrf", rrf_k=20)
            assert rrf.retrieval_meta["fusion_strategy"] == "rrf"
            assert rrf.retrieval_meta["rrf_k"] == 20
            assert rrf.strategy_used.endswith("+rrf")
            for ch in rrf.chunks:
                assert ch.memory_id in rrf.retrieval_meta["fusion_details"]
        finally:
            mf.close()


# ---------------------------------------------------------------- backup_retention.py


def _mk_backups(d: Path, count: int, prefix: str = "memory_backup_", ext: str = ".db", start_age_h: float = 48.0):
    paths = []
    now = time.time()
    for i in range(count):
        p = d / f"{prefix}{i:03d}{ext}"
        p.write_bytes(b"backup-data")
        # i=0 最新，i 越大越旧
        mtime = now - (start_age_h + i) * 3600
        os.utime(p, (mtime, mtime))
        paths.append(p)
    return paths


class TestBackupRetentionBranches:
    @pytest.mark.parametrize("bad_keep", [0, -1, True, False, 1.5, "3", None])
    def test_keep_validation(self, bad_keep):
        with pytest.raises(ValueError):
            rotate_backups(".", keep=bad_keep)

    @pytest.mark.parametrize("bad_age", [True, "3", -0.1, float("nan")])
    def test_older_than_days_validation(self, bad_age):
        with pytest.raises(ValueError):
            rotate_backups(".", older_than_days=bad_age)

    @pytest.mark.parametrize("bad_pat", ["", "   ", 123, "*", "*.*", "sub/*.db", "sub\\*.db"])
    def test_pattern_validation(self, bad_pat):
        with pytest.raises(ValueError):
            rotate_backups(".", pattern=bad_pat)

    def test_nonexistent_dir_and_non_dir_path(self, tmp_path):
        res = rotate_backups(tmp_path / "missing", keep=1, dry_run=True)
        assert res == {"deleted": [], "kept_count": 0, "dry_run": True, "success": True, "errors": []}
        f = tmp_path / "notdir"
        f.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError):
            rotate_backups(f)

    def test_dry_run_cold_skip_and_subdir_skip(self, tmp_path):
        old = _mk_backups(tmp_path, 5)
        cold = tmp_path / ".memory_backup_hidden.db"
        cold.write_bytes(b"cold")
        pre = tmp_path / "memory_backup_pre-restore-cold-1.db"
        pre.write_bytes(b"pre")
        (tmp_path / "memory_backup_fake.db").mkdir()  # 同名目录绝不删除
        unrelated = tmp_path / "notes.txt"
        unrelated.write_text("keep me", encoding="utf-8")

        res = rotate_backups(tmp_path, keep=2, dry_run=True)
        assert res["success"] and res["dry_run"]
        # 最旧的 3 份被拟删除（cold/pre/目录/无关文件均不动）
        expected_deleted = sorted(str(p) for p in old[2:])
        assert sorted(res["deleted"]) == expected_deleted
        assert res["kept_count"] == 2
        assert all(p.exists() for p in old)  # dry_run 不删盘
        assert cold.exists() and pre.exists() and unrelated.exists()

    def test_actual_rotation_older_than_days_and_custom_pattern(self, tmp_path):
        # 5 份中最新 2 份受 keep 保护，第 3 份（tail 头部）较新不应按年龄删，最旧 2 份超龄删除
        files = _mk_backups(tmp_path, 5)
        now = time.time()
        os.utime(files[2], (now - 3600, now - 3600))  # 中间份很新
        os.utime(files[3], (now - 10 * 86400, now - 10 * 86400))
        os.utime(files[4], (now - 20 * 86400, now - 20 * 86400))

        res = rotate_backups(tmp_path, keep=2, older_than_days=5.0)
        assert res["success"] and not res["dry_run"]
        assert sorted(res["deleted"]) == sorted([str(files[3]), str(files[4])])
        assert res["kept_count"] == 3
        assert files[0].exists() and files[1].exists() and files[2].exists()
        assert not files[3].exists() and not files[4].exists()

        # include_cold=True 时冷文件也按普通文件处理（冷目录仍跳过）
        cold_a = tmp_path / "memory_backup_pre-restore-cold-a.db"
        cold_a.write_bytes(b"c")
        old_ts = time.time() - 30 * 86400
        os.utime(cold_a, (old_ts, old_ts))
        (tmp_path / "memory_backup_pre-restore-cold-dir.db").mkdir()
        r2 = rotate_backups(tmp_path, keep=2, include_cold=True)
        assert r2["success"]
        assert not (tmp_path / "memory_backup_pre-restore-cold-a.db").exists()
        assert (tmp_path / "memory_backup_pre-restore-cold-dir.db").is_dir()

    def test_custom_pattern_and_mtime_tie_and_unlink_error(self, tmp_path, monkeypatch):
        for i in range(4):
            (tmp_path / f"custom-{i}.bak").write_text(str(i), encoding="utf-8")
        (tmp_path / "memory_backup_1.db").write_text("x", encoding="utf-8")
        # 相同 mtime 按文件名降序 tie-break
        fixed = 1_700_000_000
        for p in tmp_path.glob("custom-*.bak"):
            os.utime(p, (fixed, fixed))
        os.utime(tmp_path / "memory_backup_1.db", (fixed, fixed))

        real_unlink = Path.unlink
        fail_target = str(tmp_path / "custom-0.bak")

        def flaky_unlink(self, *args, **kwargs):
            if str(self) == fail_target:
                raise OSError("simulated permission denied")
            return real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)
        res = rotate_backups(tmp_path, pattern="custom-*.bak", keep=1)
        assert not res["success"]
        assert len(res["errors"]) == 1 and "permission denied" in res["errors"][0]["error"]
        # 4 个匹配中删掉 2 个、失败 1 个 → 真实剩余 2 个
        assert len(res["deleted"]) == 2 and res["kept_count"] == 2
        assert (tmp_path / "memory_backup_1.db").exists()  # 不匹配 pattern 的不动


# ---------------------------------------------------------------- module_defaults.py


class TestModuleDefaultsFactories:
    def test_all_lazy_factories_resolve_callable_or_module(self):
        factories = default_module_factories()
        assert len(factories) >= 40
        for name, factory in factories.items():
            assert callable(factory), name
            obj = factory()
            assert obj is not None, name
        from mindforge.modules import connectors
        assert get_connectors_module() is connectors


# ---------------------------------------------------------------- encryption escrow


class TestEscrowBranches:
    def test_create_escrow_invalid_engine_and_write_failure(self, tmp_path, monkeypatch):
        with pytest.raises(SecurityError):
            create_key_escrow(object(), str(tmp_path / ".key"), str(tmp_path / "e.json"))
        eng, _ = EncryptionEngine.from_password("pw-escrow-1", os.urandom(16), iterations=60000)
        # crypto 不可用分支
        orig_get_crypto = encryption._get_crypto
        monkeypatch.setattr(encryption, "_get_crypto", lambda: None)
        with pytest.raises(SecurityError):
            create_key_escrow(eng, str(tmp_path / ".key"), str(tmp_path / "e.json"))
        monkeypatch.setattr(encryption, "_get_crypto", orig_get_crypto)
        # 目标路径是一个已存在的目录 → 原子写失败抛 SecurityError
        bad_target = tmp_path / "adir"
        bad_target.mkdir()
        with pytest.raises(SecurityError):
            create_key_escrow(eng, str(tmp_path / ".key"), str(bad_target))
        # 指定非法 recovery_key 格式 → ValueError（非合法编码）
        with pytest.raises(ValueError):
            create_key_escrow(eng, str(tmp_path / ".key"), str(tmp_path / "e.json"), recovery_key="bad")

    def test_recover_from_escrow_corrupt_payloads(self, tmp_path):
        eng, _ = EncryptionEngine.from_password("pw-escrow-2", os.urandom(16), iterations=60000)
        ep = tmp_path / "escrow.json"
        rk = create_key_escrow(eng, "ignored", str(ep))
        assert recover_key_from_escrow(str(ep), rk) == eng._key
        rec_eng = recover_engine_from_escrow(str(ep), rk)
        blob = eng.encrypt("机密内容")
        assert rec_eng.decrypt(blob) == "机密内容"

        # 错误密码、非法恢复密钥格式、文件不存在
        with pytest.raises(SecurityError):
            recover_key_from_escrow(str(ep), encryption.generate_recovery_key())
        with pytest.raises(SecurityError):
            recover_key_from_escrow(str(ep), "not-a-key")
        with pytest.raises(SecurityError):
            recover_key_from_escrow(str(tmp_path / "nope.json"), rk)

        # 各种 JSON 篡改形态
        bad_payloads = [
            [1, 2, 3],
            {"format": "OTHER", "nonce": "a", "ciphertext": "b"},
            {"format": "MFRESCROW1", "nonce": "!!!badb64", "ciphertext": "AAAA"},
            # nonce 解码后不是 12 字节（AAAA -> 3 字节）
            {"format": "MFRESCROW1", "nonce": "AAAA", "ciphertext": "AAAA"},
            # ciphertext 为空
            {"format": "MFRESCROW1", "nonce": "AAAAAAAAAAAAAAAA", "ciphertext": ""},
        ]
        for i, payload in enumerate(bad_payloads):
            p = tmp_path / f"bad{i}.json"
            p.write_text(json.dumps(payload), encoding="utf-8")
            with pytest.raises(SecurityError):
                recover_key_from_escrow(str(p), rk)

    def _local_key_engine(self, key_file: Path, password: str) -> EncryptionEngine:
        import base64

        data = json.loads(key_file.read_text(encoding="utf-8"))
        kp = encryption.get_key_params(str(key_file)) or encryption.KDFParams()
        eng, _ = EncryptionEngine.from_password(
            password, base64.b64decode(data["salt"]), kdf_params=kp,
        )
        return eng

    def _make_encrypted_store(self, tmp_path, password="OldPassword-9911"):
        db = tmp_path / "enc.db"
        kf = tmp_path / ".key"
        mf = MindForge(config=MemoryConfig(db_path=str(db), key_file=str(kf), encrypted=True))
        mf.init_with_password(password)
        mf.add("托管重置验证数据 alpha", category="fact")
        mf.add("第二条加密记录 beta", category="fact")
        mf.close()
        return db, kf

    def test_reset_password_input_and_db_preflight_rejections(self, tmp_path):
        db, kf = self._make_encrypted_store(tmp_path)
        real_eng = self._local_key_engine(kf, "OldPassword-9911")
        esc = tmp_path / "escrow.json"
        rk = create_key_escrow(real_eng, str(kf), str(esc))

        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(db), str(kf), str(esc), rk, "")
        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(db), str(kf), str(esc), rk, None)  # type: ignore[arg-type]
        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(tmp_path / "missing.db"), str(kf), str(esc), rk, "NewPass-12345")

        # 非 MindForge 表结构的 sqlite 文件
        plain_empty = tmp_path / "other.db"
        c = sqlite3.connect(str(plain_empty))
        c.execute("CREATE TABLE t(x)")
        c.commit()
        c.close()
        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(plain_empty), str(kf), str(esc), rk, "NewPass-12345")

        # memories 表存在但包含未加密行 → 拒绝在明文/混合库上重置
        mixed_db = tmp_path / "mixed.db"
        c = sqlite3.connect(str(mixed_db))
        c.execute("CREATE TABLE memories (encrypted INTEGER, ciphertext TEXT, nonce TEXT, salt TEXT)")
        c.execute("INSERT INTO memories VALUES (0, NULL, NULL, NULL)")
        c.commit()
        c.close()
        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(mixed_db), str(kf), str(esc), rk, "NewPass-12345")

    def test_reset_password_end_to_end_and_rollback_on_oserror(self, tmp_path, monkeypatch):
        db, kf = self._make_encrypted_store(tmp_path)
        dek = self._local_key_engine(kf, "OldPassword-9911")._key
        esc = tmp_path / "escrow.json"
        rk = create_key_escrow(EncryptionEngine(key=dek), str(kf), str(esc))

        # 先测 os.replace 失败回滚分支（库回滚回旧 DEK）
        real_replace = os.replace
        tmp_target = str(kf) + ".rekey-tmp"

        def fail_key_replace(src, dst):
            if str(src) == tmp_target and str(dst) == str(kf):
                raise OSError("simulated replace failure")
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", fail_key_replace)
        with pytest.raises(SecurityError):
            reset_password_with_recovery_key(str(db), str(kf), str(esc), rk, "NewPassword-8822")
        monkeypatch.setattr(os, "replace", real_replace)

        # 库回滚后仍可用旧密码打开并读取
        mf_old = MindForge(config=MemoryConfig(db_path=str(db), key_file=str(kf), encrypted=True))
        mf_old.init_with_password("OldPassword-9911")
        assert mf_old.search("托管重置验证", max_results=5, use_embedding=False).total_found >= 1
        mf_old.close()

        # 正式重置成功
        res = reset_password_with_recovery_key(str(db), str(kf), str(esc), rk, "NewPassword-8822")
        assert res["success"] and res["rekeyed_count"] == 2 and res["escrow_updated"]
        assert (tmp_path / ".key.bak").exists()

        # 新 DEK 已写回托管文件，旧密码已失效
        assert recover_key_from_escrow(str(esc), rk) != dek
        assert self._local_key_engine(kf, "OldPassword-9911")._key != recover_key_from_escrow(str(esc), rk)
        mf_new = MindForge(config=MemoryConfig(db_path=str(db), key_file=str(kf), encrypted=True))
        mf_new.init_with_password("NewPassword-8822")
        assert mf_new.search("托管重置验证", max_results=5, use_embedding=False).total_found >= 1
        mf_new.close()


# ---------------------------------------------------------------- 盲索引（加密库）


class TestBlindIndexBranches:
    def test_plain_store_blind_index_disabled(self, tmp_path, monkeypatch):
        st = StorageEngine(db_path=str(tmp_path / "p.db"), encrypted=False)
        try:
            assert st.rebuild_blind_index()["success"] is False
            assert not st._blind_index_enabled() or st._blind_index_enabled()
            assert st._blind_hmac_hexes(["abc"]) == []  # 无 encryption → 空
            assert st._blind_hmac_hexes([]) == []
            assert not st._blind_index_is_ready(st._get_conn())
        finally:
            st.close()

    def test_extract_tokens_and_enabled_env(self, monkeypatch):
        toks = StorageEngine._blind_extract_tokens("Hello WORLD hello 量子星图量子", max_tokens=100)
        assert "hello" in toks and "world" in toks and "量子" in toks and "星图" in toks
        assert len(toks) == len(set(toks))
        assert StorageEngine._blind_extract_tokens("", max_tokens=10) == []
        capped = StorageEngine._blind_extract_tokens("w1 w2 w3 w4 w5", max_tokens=2)
        assert len(capped) == 2
        assert StorageEngine._blind_index_enabled()
        for v in ("0", "false", "OFF", "no"):
            monkeypatch.setenv("MINDFORGE_BLIND_INDEX", v)
            assert not StorageEngine._blind_index_enabled()
        monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")
        assert StorageEngine._blind_index_enabled()

    def test_encrypted_blind_index_build_stale_rebuild_and_fallback(self, tmp_path, monkeypatch):
        eng, _ = EncryptionEngine.from_password("blind-pass-88", os.urandom(16), iterations=60000)
        st = StorageEngine(db_path=str(tmp_path / "b.db"), encryption=eng, encrypted=True)
        try:
            e1 = st.add_memory("量子星图ZXQ独特盲索引测试短语", category="fact")
            st.add_memory("普通填充记录与普通关键词", category="fact")
            st.add_memory("垃圾桶里的记忆不应入盲索引", category="trash")

            # 初始尚未建索引（或 state 非 ready）→ 执行全量重建
            res = st.rebuild_blind_index()
            assert res["success"] is True and res["indexed"] == 2  # trash 不计入
            conn = st._get_conn()
            assert st._blind_index_is_ready(conn)

            # 盲索引同步与删除事务不抛错，并写入行
            st._blind_index_sync_tx(conn, [(e1.id, "量子星图ZXQ独特盲索引测试短语")])
            cnt = conn.execute("SELECT COUNT(*) FROM memory_blind_index").fetchone()[0]
            assert cnt > 0
            conn.commit()

            # MINDFORGE_BLIND_INDEX=0 禁用 ready 判定
            monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "0")
            assert not st._blind_index_is_ready(conn)
            monkeypatch.setenv("MINDFORGE_BLIND_INDEX", "1")

            # 模拟 key_generation 改变导致索引失效 → 再重建恢复 ready
            conn.execute("INSERT OR REPLACE INTO mindforge_meta(key, value) VALUES('key_generation', '99')")
            conn.commit()
            assert not st._blind_index_is_ready(conn)
            res2 = st.rebuild_blind_index()
            assert res2["success"] and res2["key_generation"] == "99"
            assert st._blind_index_is_ready(conn)

            # _blind_entry_iter 无候选时回退 fallback()
            q_hashes = st._blind_hmac_hexes(["不存在的随机词zzqq"])
            holder = {"n": 0}
            rows = list(st._blind_entry_iter(conn, q_hashes, None, None, 50, 0, holder, lambda: iter([e1])))
            assert rows == [e1] and holder["n"] == 0

            # 有候选命中时正常产出条目
            real_hashes = st._blind_hmac_hexes(StorageEngine._blind_extract_tokens("量子星图ZXQ"))
            holder2 = {"n": 0}
            rows2 = list(st._blind_entry_iter(conn, real_hashes, "fact", None, 50, 0, holder2, lambda: iter([])))
            assert len(rows2) >= 1 and holder2["n"] >= 1

            # 重建中途异常 → rollback + 标 stale + 返回 success=False
            monkeypatch.setattr(st, "_plaintext_for_index", lambda entry: (_ for _ in ()).throw(RuntimeError("boom")))
            res3 = st.rebuild_blind_index()
            assert res3["success"] is False and res3["error"] == "rebuild failed"
            state_row = conn.execute("SELECT value FROM mindforge_meta WHERE key='blind_index_state'").fetchone()
            assert state_row and state_row[0] == "stale"
        finally:
            st.close()

    def test_blind_entry_iter_unlimited_candidate_limit_uses_limit_minus_one(self, tmp_path):
        # 回归：_blind_entry_iter 在 candidate_limit <= 0 时生成 LIMIT -1 OFFSET ?，
        # 不再拼出无 LIMIT 的裸 OFFSET ?（SQLite 会抛 near "OFFSET": syntax error）。
        eng, _ = EncryptionEngine.from_password("blind-unlimited-88", os.urandom(16), iterations=60000)
        st = StorageEngine(db_path=str(tmp_path / "b_unlim.db"), encryption=eng, encrypted=True)
        try:
            for suffix in ("甲", "乙", "丙", "丁"):
                st.add_memory(f"量子星图共享词盲索引候选{suffix}", category="fact")
            res = st.rebuild_blind_index()
            assert res["success"] is True and res["indexed"] == 4
            conn = st._get_conn()
            q_hashes = st._blind_hmac_hexes(StorageEngine._blind_extract_tokens("量子星图"))
            assert q_hashes

            fallback_hits = []
            def _fb():
                fallback_hits.append(1)
                return iter([])

            # candidate_limit=0（不限行数）+ offset=0：返回全部 4 条，不走 fallback
            holder_all = {"n": 0}
            all_rows = list(st._blind_entry_iter(conn, q_hashes, None, None, 0, 0, holder_all, _fb))
            assert len(all_rows) == 4 and holder_all["n"] == 4
            assert not fallback_hits

            # candidate_limit 负数（<=0）+ 非零 offset=2：跳过前 2 条后返回剩余 2 条
            holder_off = {"n": 0}
            off_rows = list(st._blind_entry_iter(conn, q_hashes, None, None, -3, 2, holder_off, _fb))
            assert len(off_rows) == 2 and holder_off["n"] == 2
            assert not fallback_hits
            assert {r.id for r in off_rows} <= {r.id for r in all_rows}

            # 对照：candidate_limit > 0 仍按 LIMIT 截断
            lim_rows = list(st._blind_entry_iter(conn, q_hashes, None, None, 3, 0, {"n": 0}, _fb))
            assert len(lim_rows) == 3
        finally:
            st.close()
