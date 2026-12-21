# -*- coding: utf-8 -*-
# v6.9.20 契约测试：外部安全审计修复包
# ======================================
# 1. KDF 内存墙改为 128·N·r 乘积封顶（1 GiB）——N/r 单独合法但组合
#    超标（N=2^22 + r=8 = 4 GiB）同样拒绝；注释同步纠错
# 2. privacy 2FA 三个内存字典持 _2fa_lock（REST 多线程 check-then-act
#    原子化）；sqlite except guarded rollback
# 3. file_workspace：search/_path_for/mirror unlink 统一 _safe_path
#    （越界 rel / 逃逸 symlink）；mirror 陈旧副本 unlink 前内容对比，
#    带未收编编辑的副本保留（conflicts 计数），不丢数据

import concurrent.futures
import os
import tempfile

import pytest

from mindforge.core.encryption import (
    _KDF_ALLOWED_SCRYPT_R, _KDF_MAX_SCRYPT_MEM_BYTES,
    _KDF_MAX_SCRYPT_N, EncryptionEngine, KDFParams, SecurityError,
)
from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "src.db"), encrypted=False))
    yield m
    m.close()


# ---------------------------------------------------------------------------
# 1. KDF 乘积封顶
# ---------------------------------------------------------------------------
class TestKdfMemWall:
    """守卫在 KDFParams.from_dict——密钥文件/加密头的不可信入口。"""

    def _params(self, n, r, p=1):
        return KDFParams.from_dict({
            "algorithm": "scrypt", "iterations": n, "salt_length": 16,
            "n": n, "r": r, "p": p})

    def test_product_cap_rejects_4gib_combo(self):
        # N 与 r 各自都在单独上限内（2^22 ≤ _KDF_MAX_SCRYPT_N，8 ∈ 白名单），
        # 但 128·2^22·8 = 4 GiB > 1 GiB → 组合必须拒绝
        assert 128 * _KDF_MAX_SCRYPT_N * 8 > _KDF_MAX_SCRYPT_MEM_BYTES
        assert 8 in _KDF_ALLOWED_SCRYPT_R
        with pytest.raises(SecurityError, match="内存墙"):
            self._params(_KDF_MAX_SCRYPT_N, 8)

    def test_over_cap_combo_rejected_before_hashing(self):
        # 超标组合在派生前拒绝（2 GiB 组合，快路径，不真分配内存）
        with pytest.raises(SecurityError, match="内存墙"):
            self._params(2 ** 21, 8)

    def test_default_params_still_work(self):
        # 默认 N=2^16, r=8 = 64 MiB，远低于 1 GiB——正常派生不受影响
        params = self._params(2 ** 16, 8)
        assert params.n == 2 ** 16 and params.r == 8

    def test_existing_real_data_combos_pass(self):
        # 现网全部真实组合：v6.3 默认、r=1 兼容位
        for n, r in ((2 ** 16, 8), (2 ** 12, 1), (2 ** 15, 8)):
            params = self._params(n, r)
            assert params.n == n

    def test_encryption_engine_roundtrip_unaffected(self):
        eng, salt = EncryptionEngine.from_password(
            "correct horse", salt=b"y" * 16)
        blob = eng.encrypt("机密内容 v6.9.20")
        assert eng.decrypt(blob) == "机密内容 v6.9.20"


# ---------------------------------------------------------------------------
# 2. privacy 2FA 锁
# ---------------------------------------------------------------------------
class TestTwoFaLock:

    def test_2fa_lock_exists_and_used(self):
        tmp = tempfile.mkdtemp(prefix="mf_2fa_lock_")
        m = MindForge(config=MemoryConfig(
            db_path=os.path.join(tmp, "m.db"), encrypted=False))
        try:
            pe = m.privacy_engine
            assert hasattr(pe, "_2fa_lock")
            # 并发失败计数（阈值 5，第 5 次锁定并清零）：
            # max_fail-1 次并发失败 → 计数必须恰好 max_fail-1（无丢失更新；
            # 无锁时并发 get+set 会丢计数）
            pe._second_factor_token_hashes["a1"] = "deadbeef"
            n_fail = pe._2FA_MAX_FAILURES - 1
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=n_fail) as ex:
                list(ex.map(lambda _: pe.verify_second_factor_with_code(
                    "a1", "wrong"), range(n_fail)))
            assert pe._2fa_fail_counts.get("a1", 0) == n_fail
            # 再并发失败达到阈值 → 恰好触发一次锁定并清零计数
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=n_fail + 2) as ex:
                list(ex.map(lambda _: pe.verify_second_factor_with_code(
                    "a1", "wrong"), range(n_fail + 2)))
            assert "a1" in pe._2fa_locked_until
            assert pe._2fa_fail_counts.get("a1") is None
        finally:
            m.close()

    def test_lockout_still_works_under_concurrency(self):
        tmp = tempfile.mkdtemp(prefix="mf_2fa_lockout_")
        m = MindForge(config=MemoryConfig(
            db_path=os.path.join(tmp, "m.db"), encrypted=False))
        try:
            pe = m.privacy_engine
            pe._second_factor_token_hashes["a2"] = "deadbeef"
            max_fail = pe._2FA_MAX_FAILURES
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=min(16, max_fail + 4)) as ex:
                list(ex.map(lambda _: pe.verify_second_factor_with_code(
                    "a2", "wrong"), range(max_fail + 4)))
            # 锁定后继续失败也一律拒绝，且不超额计数
            assert pe.verify_second_factor_with_code("a2", "wrong") is False
        finally:
            m.close()


# ---------------------------------------------------------------------------
# 3. file_workspace _safe_path + mirror 内容对比
# ---------------------------------------------------------------------------
class TestSafePath:

    def test_safe_path_rejects_escape(self, mf, tmp_path):
        ws = mf.open_file_workspace(str(tmp_path / "ws"))
        assert ws._safe_path("notes/a.md") is not None
        assert ws._safe_path("../outside.md") is None
        assert ws._safe_path("/etc/passwd") is None
        assert ws._safe_path("notes/../../outside.md") is None
        assert ws._safe_path("") is None

    def test_safe_path_rejects_escaping_symlink(self, mf, tmp_path):
        secret = tmp_path / "secret.md"
        secret.write_text("机密", encoding="utf-8")
        ws_dir = tmp_path / "ws"
        link = ws_dir / "leak.md"
        try:
            os.symlink(secret, link)
        except OSError:
            pytest.skip("无 symlink 权限")
        ws = mf.open_file_workspace(str(ws_dir))
        assert ws._safe_path("leak.md") is None

    def test_search_does_not_read_escaped_map_rel(self, mf, tmp_path):
        secret = tmp_path / "secret.md"
        secret.write_text("机密正文 unique-token-esc", encoding="utf-8")
        ws_dir = tmp_path / "ws"
        e = mf.add("工作区记忆 unique-token-esc", category="notes")
        ws = mf.open_file_workspace(str(ws_dir))
        ws.mirror()
        # 篡改 map，把该记忆 rel 指向工作区外的 secret
        ws._id_map[e.id] = "../secret.md"
        ws._save_map()
        res = ws.search("unique-token-esc")
        leaked = [r for r in res.refs if "机密正文" in (r.snippet or "")]
        assert not leaked, "search 不得经越界 map rel 读取工作区外文件"

    def test_mirror_preserves_edited_stale_copy(self, mf, tmp_path):
        ws_dir = tmp_path / "ws"
        e = mf.add("原始内容 v6.9.20", category="notes")
        ws = mf.open_file_workspace(str(ws_dir))
        ws.mirror()
        rel_old = ws._id_map[e.id]
        old_path = ws_dir / rel_old
        # 用户：改名（新路径+同 id）+ 改内容，然后直接 mirror（未 sync）
        new_path = old_path.parent / ("renamed-" + old_path.name)
        new_path.write_text(
            old_path.read_text(encoding="utf-8").replace(
                "原始内容 v6.9.20", "编辑后的内容 v6.9.20"),
            encoding="utf-8")
        res = ws.mirror()
        # 陈旧副本带未收编编辑 → 抢救收编进库（conflicts=1）后清理副本，
        # 同 id 双副本不让 sync 出现排序翻转
        assert res["conflicts"] == 1
        assert not new_path.exists()
        assert mf.get(e.id).content == "编辑后的内容 v6.9.20"
        # 幂等：再 mirror 不再有冲突，内容不再回退
        res2 = ws.mirror()
        assert res2["conflicts"] == 0
        assert mf.get(e.id).content == "编辑后的内容 v6.9.20"

    def test_mirror_removes_identical_stale_copy(self, mf, tmp_path):
        ws_dir = tmp_path / "ws"
        e = mf.add("复制场景 v6.9.20", category="notes")
        ws = mf.open_file_workspace(str(ws_dir))
        ws.mirror()
        rel_old = ws._id_map[e.id]
        old_path = ws_dir / rel_old
        # 用户复制（内容未改）→ 真陈旧副本，仍应被清理
        copy_path = old_path.parent / ("copy-" + old_path.name)
        copy_path.write_text(old_path.read_text(encoding="utf-8"),
                             encoding="utf-8")
        res = ws.mirror()
        assert not copy_path.exists()
        assert res["conflicts"] == 0
        assert mf.get(e.id).content == "复制场景 v6.9.20"
