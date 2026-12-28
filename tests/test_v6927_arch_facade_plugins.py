# -*- coding: utf-8 -*-
"""v6.9.27 Wave 1 架构门面/插件/扩展点修复回归测试（Archi 负责项）。

覆盖：R5 / R7 / O7+O22 / O12 / O13 / Y4 / O9+O14 / O21 / O10 / O16。
全部离线运行（HTTP embedding 仅打本机 127.0.0.1 临时端口）。
"""

from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mindforge.core.encryption import SecurityError
from mindforge.core.filelock import exclusive_file_lock
from mindforge.core.mindforge import MindForge, ModuleRegistry
from mindforge.core.types import MemoryConfig, MemoryLayer, MemoryType
from mindforge.plugins import loader as plug_loader


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _open_encrypted(db: Path, key: Path, password: str = "pw-arch-1"):
    mf = MindForge(config=MemoryConfig(
        db_path=str(db), key_file=str(key), encrypted=True))
    mf.init_with_password(password)
    return mf


def _write_plugin(root: Path, name: str = "arch-pack",
                  term: str = "widget", syns=None) -> Path:
    pdir = root / name
    pdir.mkdir(parents=True, exist_ok=True)
    syns = syns or ["gadget", "gizmo"]
    (pdir / "manifest.json").write_text(json.dumps({
        "name": name, "version": "0.1.0", "api_version": 1,
        "description": "arch test plugin", "entry": "plugin.py",
    }), encoding="utf-8")
    # 每次模块 exec_module 时向计数文件追加一行（用于证明热路径不再 exec）
    (pdir / "plugin.py").write_text(
        "from pathlib import Path\n"
        f"_COUNT_FILE = Path({str(root / 'exec_count.txt')!r})\n"
        "with open(_COUNT_FILE, 'a', encoding='utf-8') as _f:\n"
        "    _f.write('exec\\n')\n"
        "def setup(ctx):\n"
        f"    ctx.add_synonym({term!r}, {syns!r})\n",
        encoding="utf-8")
    return pdir


def _exec_count(root: Path) -> int:
    p = root / "exec_count.txt"
    return len(p.read_text(encoding="utf-8").splitlines()) if p.exists() else 0


# ---------------------------------------------------------------------------
# R5 + R7：备份与恢复一致性、原子性、key 策略、回滚
# ---------------------------------------------------------------------------

class TestBackupRestoreR5R7:
    def test_encrypted_backup_restore_roundtrip(self, tmp_path):
        db = tmp_path / "src.db"
        key = tmp_path / ".key"
        mf = _open_encrypted(db, key)
        for i in range(5):
            mf.add(f"机密记忆条目-{i}", category="secret",
                   tags=["t1", f"n{i}"], valid_from=1700000000.0)
        mf.close()

        zip_path = tmp_path / "bk.zip"
        info = mf.backup(str(zip_path))
        for k in ("path", "size_bytes", "size_mb", "memory_count",
                  "encrypted", "created_at", "version"):
            assert k in info
        assert Path(info["path"]).exists()
        assert not list(tmp_path.glob("*.tmp"))

        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            assert "memory.db" in names and ".key" in names
            mf_obj = json.loads(zf.read("manifest.json"))
            assert mf_obj["files"]["key_file"] == ".key"

        out_db = tmp_path / "out" / "restored.db"
        out_key = tmp_path / "out" / "restored.key"
        res = MindForge.restore_backup(
            str(zip_path), str(out_db), key_file=str(out_key))
        assert res["encrypted"] is True and res["restored_key"]
        assert Path(res["restored_key"]).read_bytes() == key.read_bytes()

        mf2 = _open_encrypted(out_db, out_key, "pw-arch-1")
        try:
            texts = {mf2.storage.decrypt_content(e)
                     for e in mf2.storage.list_memories(limit=100)}
            assert texts == {f"机密记忆条目-{i}" for i in range(5)}
        finally:
            mf2.close()

    def test_backup_include_key_false_and_missing_key_restore_guard(self, tmp_path):
        db, key = tmp_path / "a.db", tmp_path / ".key"
        mf = _open_encrypted(db, key)
        mf.add("带密钥备份 vs 不带密钥备份")
        mf.close()

        z_nokey = tmp_path / "nokey.zip"
        mf.backup(str(z_nokey), include_key=False)
        with zipfile.ZipFile(z_nokey) as zf:
            assert ".key" not in zf.namelist()
            assert json.loads(zf.read("manifest.json"))["files"]["key_file"] is None

        with pytest.raises(ValueError):
            MindForge.restore_backup(
                str(z_nokey), str(tmp_path / "r.db"),
                key_file=str(tmp_path / "r.key"))

    def test_backup_allows_external_non_sensitive_key_and_blocks_dotssh(self, tmp_path):
        # key 与 db 分处不同非敏感目录：不再要求「项目根内」或环境变量
        db = tmp_path / "d" / "m.db"
        key = tmp_path / "keys" / "custom.key"
        db.parent.mkdir(parents=True, exist_ok=True)
        key.parent.mkdir(parents=True, exist_ok=True)
        mf = _open_encrypted(db, key)
        mf.add("外部合法 key 路径测试")
        mf.close()
        z = tmp_path / "external_key.zip"
        mf.backup(str(z))  # 不设置 MINDFORGE_ALLOW_EXTERNAL_KEY_FILE 也应通过
        with zipfile.ZipFile(z) as zf:
            assert ".key" in zf.namelist()

        # 明显敏感路径（.ssh 私钥）一律拒绝
        ssh_dir = tmp_path / ".ssh"
        ssh_dir.mkdir()
        fake_priv = ssh_dir / "id_rsa"
        fake_priv.write_text("PRIVATE", encoding="utf-8")
        mf.config.key_file = str(fake_priv)
        with pytest.raises(ValueError):
            mf.backup(str(tmp_path / "bad.zip"))

    def test_backup_snapshot_consistent_without_manual_checkpoint(self, tmp_path):
        db = tmp_path / "wal.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        for i in range(50):
            mf.add(f"WAL 在线写入 {i}")
        # 不调用 mf._storage.checkpoint()，直接备份（R5 不再裸写在线 db）
        z = tmp_path / "wal_bk.zip"
        mf.backup(str(z))
        target = tmp_path / "wal_restored.db"
        MindForge.restore_backup(str(z), str(target))
        chk = sqlite3.connect(str(target))
        try:
            assert chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            n = chk.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            assert n == 50
        finally:
            chk.close()
        mf.close()

    def test_restore_over_existing_db_closes_live_conns_and_cold_backs_up(self, tmp_path):
        db = tmp_path / "live.db"
        key = tmp_path / "live.key"
        mf = _open_encrypted(db, key)
        mf.add("旧库独有内容")
        mf.close()

        z = tmp_path / "backup_old.zip"
        mf.backup(str(z))

        # 重新向 live.db 写入新内容（模拟恢复前现库状态）并保持实例打开
        mf_live = _open_encrypted(db, key)
        mf_live.add("现库将被覆盖的新条目")
        mf_live.add("旧库独有内容")  # 让现库同时含备份条目与额外条目

        out = MindForge.restore_backup(
            str(z), str(db), key_file=str(key), force=True)
        cold_dir = Path(out["cold_backup_dir"])
        assert cold_dir.is_dir() and (cold_dir / "memory.db").exists()
        assert (cold_dir / ".key").exists()

        # 恢复后目标库恰为备份内容（不多不少），冷备份里能读到恢复前的额外条目
        mf_after = _open_encrypted(db, key)
        try:
            texts = {mf_after.storage.decrypt_content(e)
                     for e in mf_after.storage.list_memories(limit=100)}
            assert "现库将被覆盖的新条目" not in texts
            assert "旧库独有内容" in texts
        finally:
            mf_after.close()

        cold_conn = sqlite3.connect(str(cold_dir / "memory.db"))
        try:
            n = cold_conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            assert n >= 2  # 现库恢复前已有额外记忆落盘进冷备份
        finally:
            cold_conn.close()

    def test_restore_invalid_backup_leaves_existing_db_untouched(self, tmp_path):
        target_db = tmp_path / "keep.db"
        mf = MindForge(config=MemoryConfig(db_path=str(target_db), encrypted=False))
        mf.add("必须保留的原始内容")
        mf.close()

        # 伪造一个含非 SQLite memory.db 的 zip（无 integrity_check 可过）
        bad_zip = tmp_path / "corrupt.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("manifest.json", json.dumps(
                {"encrypted": False, "memory_count": 1}))
            zf.writestr("memory.db", b"this is not a sqlite database at all")
        with pytest.raises((ValueError, OSError, sqlite3.DatabaseError)):
            MindForge.restore_backup(str(bad_zip), str(target_db), force=True)

        check = MindForge(config=MemoryConfig(db_path=str(target_db), encrypted=False))
        try:
            assert any("必须保留的原始内容" == e.content
                       for e in check.storage.list_memories(limit=10))
        finally:
            check.close()

    def test_restore_rollback_restores_original_key_and_db(self, tmp_path, monkeypatch):
        db, key = tmp_path / "orig.db", tmp_path / "orig.key"
        mf = _open_encrypted(db, key)
        mf.add("原库秘密数据")
        mf.close()

        # 用另一个加密库生成备份（不同 key）
        db2, key2 = tmp_path / "other.db", tmp_path / "other.key"
        mf_other = _open_encrypted(db2, key2, "pw-other-2")
        mf_other.add("另一个库的秘密")
        mf_other.close()

        # 用 mf2 的原密码对应的 .key（key2）备份整库：直接给 mf_other 重建再 backup
        # 上面 mf_other.close() 已关连接但对象仍在，storage.close 后可再调用 backup
        z = tmp_path / "other_bk.zip"
        mf_other.backup(str(z))
        orig_key_bytes = Path(key).read_bytes()

        # 注入「替换后第二次解析 verify_blob 失败」，触发原子替换后的回滚分支
        import mindforge.core.encryption as enc_mod
        real_from_dict = enc_mod.EncryptedBlob.from_dict
        calls = {"n": 0}

        def _flaky_from_dict(d):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise SecurityError("simulated post-replace key mismatch")
            return real_from_dict(d)

        monkeypatch.setattr(enc_mod.EncryptedBlob, "from_dict", staticmethod(_flaky_from_dict))
        with pytest.raises(RuntimeError):
            MindForge.restore_backup(str(z), str(db), key_file=str(key), force=True)
        assert Path(key).read_bytes() == orig_key_bytes  # 原 key 字节已恢复
        monkeypatch.setattr(
            enc_mod.EncryptedBlob, "from_dict", staticmethod(real_from_dict))

        # 原引擎可正常重新打开并解密原库数据
        mf_re = _open_encrypted(db, key, "pw-arch-1")
        try:
            contents = [mf_re.storage.decrypt_content(e)
                        for e in mf_re.storage.list_memories(limit=10)]
            assert "原库秘密数据" in contents
        finally:
            mf_re.close()


# ---------------------------------------------------------------------------
# O7 + O22：插件安装安全与热路径零 exec
# ---------------------------------------------------------------------------

class TestPluginsO7O22:
    def test_install_rejects_symlink(self, tmp_path):
        src = _write_plugin(tmp_path / "pkgs", "sym-pack")
        secret = tmp_path / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        link = src / "leak.txt"
        try:
            os.symlink(str(secret), str(link))
        except (OSError, NotImplementedError):
            pytest.skip("当前平台/权限不支持创建 symlink")
        with pytest.raises(ValueError):
            plug_loader.install_plugin(src, tmp_path / "installed")
        # 目录符号链接同样拒绝
        link.unlink()
        ext_dir = tmp_path / "ext"
        ext_dir.mkdir()
        dir_link = src / "dirlink"
        try:
            os.symlink(str(ext_dir), str(dir_link), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("当前平台/权限不支持目录 symlink")
        with pytest.raises(ValueError):
            plug_loader.install_plugin(src, tmp_path / "installed")

    def test_install_enforces_file_count_and_size_limits(self, tmp_path):
        src = _write_plugin(tmp_path / "pkgs", "size-pack")
        (src / "extra.txt").write_bytes(b"x" * 2000)
        with pytest.raises(ValueError):
            plug_loader.install_plugin(src, tmp_path / "dest1", max_bytes=500)
        with pytest.raises(ValueError):
            plug_loader.install_plugin(src, tmp_path / "dest2", max_files=1)
        # 参数放宽后正常安装
        dest = plug_loader.install_plugin(
            src, tmp_path / "dest_ok", max_bytes=1024 * 1024, max_files=20)
        assert dest.is_dir()

    def test_plugin_hotpath_does_not_exec_and_enhanced_vocab(self, tmp_path, monkeypatch):
        plugin_root = tmp_path / "plugins"
        plugin_root.mkdir()
        _write_plugin(plugin_root, "alpha-pack", term="alpha", syns=["beta"])
        monkeypatch.setenv("MINDFORGE_PLUGINS_DIR", str(plugin_root))
        monkeypatch.delenv("MINDFORGE_PLUGIN_AUTOLOAD", raising=False)

        # auto_load_plugins=False：初始化不加载，search_broad/search_enhanced 均不 exec
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "m.db"), encrypted=False,
            auto_load_plugins=False))
        try:
            mf.add("beta 相关记忆内容")
            _ = mf.search_broad("alpha")
            _ = mf.search_enhanced("alpha", rerank=False)
            assert _exec_count(plugin_root) == 0, "检索热路径不得 exec_module"
            assert mf._plugin_expansion_vocab() == (None, None)

            # 显式 load_plugins 后只加载一次，检索只读缓存
            reg = mf.load_plugins()
            assert isinstance(reg.loaded, list)
            assert _exec_count(plugin_root) == 1
            syn, _ab = mf._plugin_expansion_vocab()
            assert "alpha" in syn
            v1 = mf._plugin_expansion_vocab()
            v2 = mf._plugin_expansion_vocab()
            assert v1 is v2
            mf.search_broad("alpha")
            mf.search_enhanced("alpha", rerank=False)
            mf.load_plugins()  # 非 force 幂等
            assert _exec_count(plugin_root) == 1

            # search_enhanced 传入与 search_broad 相同的扩展词表
            from mindforge.modules import hybrid_search as hs
            captured = {}
            orig_init = hs.QueryExpander.__init__

            def _spy_init(self, *args, **kwargs):
                captured["extra_synonyms"] = kwargs.get("extra_synonyms")
                captured["extra_abbr"] = kwargs.get("extra_abbr")
                orig_init(self, *args, **kwargs)

            monkeypatch.setattr(hs.QueryExpander, "__init__", _spy_init)
            mf.search_enhanced("alpha", rerank=False)
            assert captured["extra_synonyms"] and "alpha" in captured["extra_synonyms"]
        finally:
            mf.close()

    def test_plugin_autoload_env_and_default_init(self, tmp_path, monkeypatch):
        plugin_root = tmp_path / "plugins2"
        plugin_root.mkdir()
        _write_plugin(plugin_root, "beta-pack", term="c", syns=["d"])
        monkeypatch.setenv("MINDFORGE_PLUGINS_DIR", str(plugin_root))
        monkeypatch.delenv("MINDFORGE_PLUGIN_AUTOLOAD", raising=False)

        mf1 = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "m1.db"), encrypted=False))
        try:
            assert _exec_count(plugin_root) == 1  # 默认 init 阶段自动加载一次
            assert mf1._plugin_expansion_vocab()[0].get("c") == ["d"]
        finally:
            mf1.close()

        monkeypatch.setenv("MINDFORGE_PLUGIN_AUTOLOAD", "0")
        mf2 = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "m2.db"), encrypted=False))
        try:
            assert _exec_count(plugin_root) == 1  # env=0 关闭 autoload，未新增 exec
            assert mf2._plugin_expansion_vocab() == (None, None)
        finally:
            mf2.close()


# ---------------------------------------------------------------------------
# O12 + O13：密钥代际保护、close 幂等
# ---------------------------------------------------------------------------

class TestKeyGenerationAndClose:
    def test_evolution_stats_actor_branch_decrypts_mfenc1_reason(self, tmp_path):
        db, key = tmp_path / "evo.db", tmp_path / "evo.key"
        mf = _open_encrypted(db, key)
        try:
            entry = mf.add("原始内容", source_agent="alice")
            res = mf._storage.evolve_memory(
                entry.id, content="更新后内容", reason="用户偏好修正原因",
                actor="alice")
            assert res.get("success"), f"evolve_memory 失败: {res}"
            raw_reason = mf._storage._get_conn().execute(
                "SELECT reason FROM memory_evolutions WHERE memory_id = ?",
                (entry.id,)).fetchone()[0]
            assert str(raw_reason).startswith("MFENC1:")  # O1 密文落盘前置确认

            out = mf.evolution_stats(actor="alice")
            assert out["total_evolutions"] == 1
            labels = [r["reason"] for r in out["top_reasons"]]
            assert "用户偏好修正原因" in labels
            assert not any(x.startswith("MFENC1:") for x in labels)
        finally:
            mf.close()

    def test_key_generation_mismatch_blocks_add_and_rekey(self, tmp_path):
        db, key = tmp_path / "gen.db", tmp_path / "gen.key"
        mf = _open_encrypted(db, key)
        mf.add("代际 1 记忆")

        # 模拟另一进程完成 rekey：直接递增 DB key_generation（或真实 rekey）
        conn = mf._storage._get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO mindforge_meta(key, value) "
            "VALUES('key_generation', '2')")
        conn.commit()

        with pytest.raises((SecurityError, RuntimeError)):
            mf.add("旧密钥进程试图写入的内容")
        with pytest.raises((SecurityError, RuntimeError)):
            mf.rekey("pw-arch-1", "pw-arch-new")

        # 本进程缓存同步新代际后（或重开引擎）恢复正常写入
        mf.close()
        mf2 = _open_encrypted(db, key, "pw-arch-1")
        try:
            mf2.add("重开引擎后的正常写入")
        finally:
            mf2.close()

    def test_own_rekey_updates_generation_cache_and_still_works(self, tmp_path):
        db, key = tmp_path / "rk.db", tmp_path / "rk.key"
        mf = _open_encrypted(db, key)
        mf.add("切钥前的记忆")
        try:
            mf.rekey("pw-arch-1", "pw-arch-2")
            # 本进程 rekey 成功后 key_generation 若已递增，必须已同步缓存
            mf.add("切钥后的新记忆")
            assert mf._key_generation == mf._read_db_key_generation()
        finally:
            mf.close()

        mf2 = _open_encrypted(db, key, "pw-arch-2")
        try:
            assert len(mf2.storage.list_memories(limit=100)) >= 2
        finally:
            mf2.close()

    def test_close_idempotent_and_thread_safe(self, tmp_path):
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "c.db"), encrypted=False))
        mf.add("close 测试")
        errors = []

        def _do_close():
            try:
                for _ in range(5):
                    mf.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_do_close) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


# ---------------------------------------------------------------------------
# Y4：filelock release OSError 不掩盖原始异常
# ---------------------------------------------------------------------------

class TestFileLockY4:
    def test_release_oserror_does_not_mask_original_exception(
            self, tmp_path, monkeypatch, caplog):
        lock_path = tmp_path / "k.lock"
        if os.name == "nt":
            import msvcrt
            real_lock = msvcrt.locking

            def fake_lock(fd, mode, nbytes):
                if mode == msvcrt.LK_UNLCK:
                    raise OSError("simulated unlock failure")
                return real_lock(fd, mode, nbytes)

            monkeypatch.setattr(msvcrt, "locking", fake_lock)
        else:
            import fcntl
            real_flock = fcntl.flock

            def fake_flock(fd, op):
                if op & fcntl.LOCK_UN:
                    raise OSError("simulated flock unlock failure")
                return real_flock(fd, op)

            monkeypatch.setattr(fcntl, "flock", fake_flock)

        with caplog.at_level(logging.WARNING):
            with pytest.raises(RuntimeError, match="critical original error"):
                with exclusive_file_lock(lock_path, timeout=1.0):
                    raise RuntimeError("critical original error")
        assert any("release" in r.message.lower() for r in caplog.records)

    def test_filelock_timeout_still_enforced(self, tmp_path, monkeypatch):
        lock_path = tmp_path / "t.lock"
        if os.name == "nt":
            import msvcrt

            def always_busy(*a, **kw):
                raise OSError("busy")

            monkeypatch.setattr(msvcrt, "locking", always_busy)
        else:
            import fcntl

            def always_busy(*a, **kw):
                raise OSError("busy")

            monkeypatch.setattr(fcntl, "flock", always_busy)
        with pytest.raises(TimeoutError):
            with exclusive_file_lock(lock_path, timeout=0.15):
                pass


# ---------------------------------------------------------------------------
# O9 + O14：none 后端、HTTPBackend SSRF 与响应上限
# ---------------------------------------------------------------------------

class TestEmbeddingO9O14:
    def test_none_backend_registered_and_silent(self, caplog):
        from mindforge.core.embedding import create_backend
        b = create_backend("none")
        assert b.is_available is False
        with caplog.at_level(logging.WARNING, logger="mindforge.core.embedding"):
            assert b.encode("hello") is None
            assert b.encode_batch(["hello"]) is None
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_http_backend_blocks_metadata_and_private_by_default(self, monkeypatch):
        from mindforge.core.embedding import HTTPBackend
        monkeypatch.delenv("MINDFORGE_HTTP_EMBEDDING_ALLOW_PRIVATE", raising=False)
        for bad in ("http://169.254.169.254/latest/meta-data/",
                    "http://169.254.10.10/v1",
                    "http://10.1.2.3/embed",
                    "http://192.168.1.10/embed"):
            h = HTTPBackend(api_url=bad)
            with pytest.raises(ValueError):
                h._validate_endpoint(bad)
            # _call_api 不抛栈，降级返回 None
            assert h._call_api(["secret text"]) is None

        # 本机回环默认允许
        h_loop = HTTPBackend(api_url="http://127.0.0.1:11434/embed")
        h_loop._validate_endpoint(h_loop._api_url)
        assert h_loop._allow_loopback is True

        # 私网经环境变量或参数放行（链路本地即使放行私网也仍硬拦）
        monkeypatch.setenv("MINDFORGE_HTTP_EMBEDDING_ALLOW_PRIVATE", "1")
        HTTPBackend(api_url="http://10.1.2.3/embed")._validate_endpoint(
            "http://10.1.2.3/embed")
        with pytest.raises(ValueError):
            HTTPBackend(api_url="http://169.254.169.254/")._validate_endpoint(
                "http://169.254.169.254/")

    def test_http_backend_localhost_call_and_response_cap(self):
        from mindforge.core.embedding import HTTPBackend
        body = json.dumps({"embeddings": [[0.1, 0.2, 0.3]]}).encode("utf-8")
        big_body = json.dumps({"embeddings": [[0.123456] * 1000]}).encode("utf-8")

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                payload = body if self.path == "/ok" else big_body
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            ok = HTTPBackend(api_url=f"http://127.0.0.1:{port}/ok")
            assert ok._call_api(["hello"]) == [[0.1, 0.2, 0.3]]

            capped = HTTPBackend(api_url=f"http://127.0.0.1:{port}/big",
                                 max_response_bytes=128)
            assert capped._call_api(["hello"]) is None
        finally:
            srv.shutdown()
            srv.server_close()

    def test_connectors_read_limited_guard(self):
        from mindforge.modules.connectors import _read_limited
        with pytest.raises(ValueError):
            _read_limited(io.BytesIO(b"x" * 2048), max_bytes=1024)
        assert _read_limited(io.BytesIO(b"ok"), max_bytes=1024) == b"ok"


# ---------------------------------------------------------------------------
# O21 + O10：types 死旋钮标注与 ports / ModuleRegistry
# ---------------------------------------------------------------------------

class TestTypesAndPortsO21O10:
    def test_dead_knobs_deprecated_warn_on_nondefault_defaults_kept(self):
        # v7.0 政策 §2.2 第 2 步：7.0 主线早期对显式非默认值传入发
        # DeprecationWarning；默认实例化仍不告警，字段与默认值在 7.0.0 前保留。
        import warnings
        with warnings.catch_warnings(record=True) as wlist:
            warnings.simplefilter("always")
            cfg = MemoryConfig(
                auto_consolidate=False, consolidate_interval_hours=5,
                forget_curve_enabled=False, event_bus_enabled=False)
        assert len([w for w in wlist if issubclass(w.category, DeprecationWarning)]) == 4
        default_cfg = MemoryConfig(db_path="/tmp/x/m.db")
        assert default_cfg.auto_consolidate is True
        assert default_cfg.consolidate_interval_hours == 24
        assert default_cfg.forget_curve_enabled is True
        assert default_cfg.event_bus_enabled is True
        assert "deprecated" in MemoryConfig.__doc__
        assert "未接线" in MemoryConfig.__doc__
        assert cfg.default_layer == MemoryLayer.SHORT_TERM

    def test_ports_protocols_not_runtime_checkable(self, tmp_path):
        from mindforge.core import ports
        for proto in (ports.StoragePort, ports.PluginRegistryPort,
                      ports.EventBusPort):
            assert not getattr(proto, "_is_runtime_protocol", False)
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "never.db"), key_file=str(tmp_path / "never.key"),
            encrypted=True, auto_load_plugins=False))
        # 加密 pending 实例的 ModuleRegistry 已装配工厂但未触发实例化
        assert isinstance(mf._module_registry, ModuleRegistry)
        mf.close()


# ---------------------------------------------------------------------------
# O10 + O16：ModuleRegistry 收口与 import_json 分批
# ---------------------------------------------------------------------------

class TestModuleRegistryAndImportO16:
    def test_module_registry_lazy_factories_and_facade_integration(self, tmp_path):
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "mod.db"), encrypted=False, auto_load_plugins=False))
        try:
            c1 = mf._get_compressor()
            c2 = mf._get_compressor()
            assert c1 is c2  # 缓存一致
            assert mf._knowledge_graph is mf._knowledge_graph
            assert mf.classify_intent("记得买牛奶")["intent"] is not None
            assert isinstance(mf.scan_conflicts(limit=10), dict)
        finally:
            mf.close()

    def test_import_json_batched_writes_fields_progress_and_idempotency(self, tmp_path):
        src = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "src.db"), encrypted=False))
        for i in range(1205):
            src.add(f"批量导入条目 {i}", tags=["batch"], memory_type=MemoryType.CODE,
                    source_session="sess-a", source_agent="agent-a",
                    valid_from=1700000000.0 + i, valid_to=1800000000.0,
                    metadata={"idx": i, "tag_name": f"n{i}"})
        exp_path = tmp_path / "exp.json"
        src.export_json(str(exp_path))
        src.close()

        dst = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "dst.db"), encrypted=False))
        try:
            calls = []
            s1 = dst.import_json(str(exp_path), progress_interval=400,
                                 progress_callback=lambda d, t: calls.append((d, t)))
            assert s1["imported"] == 1205 and s1["failed"] == 0
            assert calls[-1] == (1205, 1205)
            assert all(calls[i][0] < calls[i + 1][0] for i in range(len(calls) - 1))

            sample = dst.storage.list_memories(limit=2000)
            assert len(sample) == 1205
            code_sample = next(e for e in sample if e.metadata.get("idx") == 7)
            assert code_sample.valid_from == pytest.approx(1700000007.0)
            assert code_sample.valid_to == pytest.approx(1800000000.0)
            assert code_sample.memory_type == MemoryType.CODE
            assert code_sample.source_session == "sess-a"
            assert code_sample.metadata["tag_name"] == "n7"

            # 跨库幂等：第二次导入全 skipped
            s2 = dst.import_json(str(exp_path))
            assert s2["imported"] == 0 and s2["skipped"] == 1205
        finally:
            dst.close()

    def test_import_json_preencode_batched(self, tmp_path):
        mf = MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "pe.db"), encrypted=False))
        try:
            # 1100 条已有记忆，mock embedding_engine 为记录批大小的假引擎
            for i in range(1100):
                mf.storage.add_memory(content=f"已有记忆 {i}", category="pre")
            batch_sizes = []

            class _FakeEng:
                is_available = True

                def encode_batch(self, texts):
                    batch_sizes.append(len(texts))
                    return [[float(len(t)), 1.0] for t in texts]

                def encode(self, text):
                    batch_sizes.append(1)
                    return [float(len(text)), 1.0]

            mf._storage._embedding_eng = _FakeEng()
            p = tmp_path / "small.json"
            p.write_text(json.dumps({"memories": [
                {"content": "全新的一条不同内容记忆 xyz"}]}), encoding="utf-8")
            mf.import_json(str(p), dedup_threshold=0.99)
            assert batch_sizes, "应调用了预编码"
            assert max(batch_sizes) <= 1000
        finally:
            mf.close()


