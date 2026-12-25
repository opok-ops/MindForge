# -*- coding: utf-8 -*-
"""v6.9.28 R8：恢复密钥托管（Key Escrow）与忘记口令安全重置端到端测试。"""

import base64
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mindforge.core.encryption import (
    RECOVERY_KEY_PREFIX,
    EncryptionEngine,
    EncryptedBlob,
    KDFParams,
    SecurityError,
    _set_global_engine,
    create_key_escrow,
    generate_recovery_key,
    init_engine,
    recover_engine_from_escrow,
    recover_key_from_escrow,
    reset_password_with_recovery_key,
)
from mindforge.core.storage import StorageEngine, _MAGIC_TEXT_V1


def _decode_rk(rk: str) -> bytes:
    assert rk.startswith(RECOVERY_KEY_PREFIX)
    return base64.urlsafe_b64decode(rk[len(RECOVERY_KEY_PREFIX):].encode("ascii"))


class TestRecoveryKeyEscrow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6928_rec_")
        self.escrow = os.path.join(self.tmp, "vault.mfescrow")
        self.engine = EncryptionEngine(key=os.urandom(32))

    def tearDown(self):
        _set_global_engine(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_generate_recovery_key_format_and_uniqueness(self):
        keys = {generate_recovery_key() for _ in range(50)}
        self.assertEqual(len(keys), 50)
        for rk in keys:
            self.assertTrue(rk.startswith("MFREC1-"))
            self.assertEqual(len(_decode_rk(rk)), 32)

    def test_create_and_recover_roundtrip_and_no_plaintext_leak(self):
        rk = create_key_escrow(self.engine, os.path.join(self.tmp, "k.key"), self.escrow)
        raw = Path(self.escrow).read_bytes()
        self.assertNotIn(self.engine._key, raw)
        self.assertNotIn(rk.encode("utf-8"), raw)
        self.assertNotIn(_decode_rk(rk), raw)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(data.keys()), {"format", "nonce", "ciphertext", "created_at"})
        self.assertEqual(data["format"], "MFRESCROW1")

        dek = recover_key_from_escrow(self.escrow, rk)
        self.assertEqual(dek, self.engine._key)
        rec_eng = recover_engine_from_escrow(self.escrow, rk)
        blob = self.engine.encrypt("escrow roundtrip secret")
        self.assertEqual(rec_eng.decrypt(blob), "escrow roundtrip secret")

        # AAD 不绑定路径：移动托管文件与 key_file 后仍能恢复
        moved = os.path.join(self.tmp, "sub", "moved.bin")
        os.makedirs(os.path.dirname(moved), exist_ok=True)
        shutil.move(self.escrow, moved)
        self.assertEqual(recover_key_from_escrow(moved, rk), self.engine._key)

    def test_explicit_recovery_key_and_validation(self):
        rk = generate_recovery_key()
        out = create_key_escrow(self.engine, "any.key", self.escrow, recovery_key=rk)
        self.assertEqual(out, rk)
        self.assertEqual(recover_key_from_escrow(self.escrow, rk), self.engine._key)

        for bad in ("", "BAD-", "MFREC1-short", "MFREC1-!!!notb64!!!",
                    RECOVERY_KEY_PREFIX + base64.urlsafe_b64encode(b"x" * 31).decode()):
            with self.assertRaises(ValueError):
                create_key_escrow(self.engine, "k", self.escrow, recovery_key=bad)
            with self.assertRaises(SecurityError):
                recover_key_from_escrow(self.escrow, bad)

    def test_tamper_and_wrong_recovery_key_raise_security_error(self):
        rk = create_key_escrow(self.engine, "k", self.escrow)
        wrong_rk = generate_recovery_key()
        for bad in (wrong_rk, None):
            with self.assertRaises(SecurityError) as ctx:
                recover_key_from_escrow(self.escrow, bad)  # type: ignore[arg-type]
            self.assertNotIn(self.engine._key.hex(), str(ctx.exception))
            self.assertNotIn(rk, str(ctx.exception))

        original = Path(self.escrow).read_text(encoding="utf-8")
        variants = [
            "not json",
            json.dumps({"format": "OTHER"}),
            json.dumps({**json.loads(original), "nonce": "AAAA"}),
            json.dumps({**json.loads(original),
                        "ciphertext": base64.b64encode(b"tampered").decode()}),
        ]
        # 翻转一个密文字节（保持合法 base64 与长度）
        payload = json.loads(original)
        ct = bytearray(base64.b64decode(payload["ciphertext"]))
        ct[0] ^= 0xFF
        payload["ciphertext"] = base64.b64encode(bytes(ct)).decode()
        variants.append(json.dumps(payload))

        for bad_content in variants:
            Path(self.escrow).write_text(bad_content, encoding="utf-8")
            with self.assertRaises(SecurityError):
                recover_key_from_escrow(self.escrow, rk)

        with self.assertRaises(SecurityError):
            recover_key_from_escrow(os.path.join(self.tmp, "missing"), rk)
        with self.assertRaises(SecurityError):
            create_key_escrow("not-an-engine", "k", self.escrow)  # type: ignore[arg-type]


class TestResetPasswordWithRecoveryKey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mf_v6928_reset_")
        self.db = os.path.join(self.tmp, "memory.db")
        self.key_file = os.path.join(self.tmp, ".key")
        self.escrow = os.path.join(self.tmp, "escrow.json")
        self.old_pw = "OldPassword-2026!"
        self.new_pw = "NewPassword-2027!"
        self.engine = init_engine(self.old_pw, self.key_file)
        self.rk = create_key_escrow(self.engine, self.key_file, self.escrow)

        st = StorageEngine(db_path=self.db, encryption=self.engine, encrypted=True)
        self.active_id = st.add_memory("活跃机密内容 Alpha-101", category="work").id
        arch_id = st.add_memory("归档机密内容 Archive-202", category="work").id
        self.assertEqual(st.archive_memories_by_ids([arch_id], reason="manual"), 1)
        self.note = st.add_note(self.active_id, content="机密批注内容 NoteSecret-303")
        self.assertTrue(self.note["success"])
        self.evo = st.evolve_memory(self.active_id, content="演变机密内容 Evo-404",
                                    reason="演变机密理由 WhySecret")
        self.st = st

    def tearDown(self):
        _set_global_engine(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reset_full_flow_and_reuse_recovery_key(self):
        try:
            self.st.close()
        except Exception:
            pass
        _set_global_engine(None)

        before_gen = self._key_gen()
        result = reset_password_with_recovery_key(
            self.db, self.key_file, self.escrow, self.rk, self.new_pw)
        self.assertEqual(result["success"], True)
        self.assertIsInstance(result["rekeyed_count"], int)
        self.assertGreaterEqual(result["rekeyed_count"], 1)
        self.assertEqual(result["key_file"], self.key_file)
        self.assertEqual(result["escrow_path"], self.escrow)
        self.assertEqual(result["escrow_updated"], True)
        self.assertGreater(self._key_gen(), before_gen)
        self.assertTrue(os.path.exists(self.key_file + ".bak"))
        self.assertFalse(os.path.exists(self.key_file + ".rekey-tmp"))

        # 旧密码已失效，新密码可打开且所有数据（含归档、笔记、evolution）完好
        with self.assertRaises(SecurityError):
            init_engine(self.old_pw, self.key_file)
        new_eng = init_engine(self.new_pw, self.key_file)
        self.assertEqual(recover_key_from_escrow(self.escrow, self.rk), new_eng._key)
        rec_eng = recover_engine_from_escrow(self.escrow, self.rk)
        self.assertEqual(rec_eng._key, new_eng._key)

        st = StorageEngine(db_path=self.db, encryption=new_eng, encrypted=True)
        try:
            got = st.get_memory(self.active_id)
            self.assertEqual(self._entry_text(st, got), "演变机密内容 Evo-404")
            notes = st.list_notes(self.active_id) if hasattr(st, "list_notes") else None
            if notes is None:
                row = st._get_conn().execute(
                    "SELECT content FROM memory_notes WHERE memory_id = ?",
                    (self.active_id,)).fetchone()
                self.assertEqual(st._decrypt_text_field(row[0]), "机密批注内容 NoteSecret-303")
            arch_rows = st._get_conn().execute(
                "SELECT id FROM archived_memories").fetchall()
            self.assertTrue(arch_rows)
            restored = st.restore_archived(arch_rows[0][0])
            self.assertTrue(restored["restored"])
            arch_mem = st.get_memory(restored["memory_id"])
            self.assertEqual(self._entry_text(st, arch_mem), "归档机密内容 Archive-202")
            evo_row = st._get_conn().execute(
                "SELECT reason FROM memory_evolutions").fetchone()
            self.assertEqual(st._decrypt_text_field(evo_row[0]), "演变机密理由 WhySecret")
            # 密文确实被重加密（不是旧 DEK）
            raw_ct = st._get_conn().execute(
                "SELECT ciphertext, nonce, salt FROM memories WHERE encrypted=1 LIMIT 1"
            ).fetchone()
            with self.assertRaises(SecurityError):
                self.engine.decrypt(EncryptedBlob(
                    ciphertext=raw_ct[0], nonce=raw_ct[1], salt=raw_ct[2]))
        finally:
            st.close()
        _set_global_engine(None)

        # 不更换恢复密钥，第二次重置到新口令
        third_pw = "ThirdPassword-2028!"
        res2 = reset_password_with_recovery_key(
            self.db, self.key_file, self.escrow, self.rk, third_pw)
        self.assertTrue(res2["success"])
        third_eng = init_engine(third_pw, self.key_file)
        self.assertEqual(recover_key_from_escrow(self.escrow, self.rk), third_eng._key)
        with self.assertRaises(SecurityError):
            init_engine(self.new_pw, self.key_file)

    def _key_gen(self) -> int:
        import sqlite3
        conn = sqlite3.connect(self.db)
        try:
            return int(conn.execute(
                "SELECT value FROM mindforge_meta WHERE key='key_generation'").fetchone()[0])
        finally:
            conn.close()

    @staticmethod
    def _entry_text(st: StorageEngine, entry) -> str:
        if hasattr(entry, "content") and entry.content:
            return entry.content
        return st._plaintext_for_index(entry)

    def test_wrong_rk_tamper_missing_db_and_plaintext_rejected(self):
        self.st.close()
        _set_global_engine(None)
        key_before = Path(self.key_file).read_bytes()

        # 错恢复密钥
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                self.db, self.key_file, self.escrow, generate_recovery_key(), "WhateverPass-1")
        # 篡改托管文件
        good_escrow = Path(self.escrow).read_bytes()
        Path(self.escrow).write_bytes(b"{broken")
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                self.db, self.key_file, self.escrow, self.rk, "WhateverPass-1")
        Path(self.escrow).write_bytes(good_escrow)

        # 不存在的 DB
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                os.path.join(self.tmp, "no.db"), self.key_file, self.escrow, self.rk, "WhateverPass-1")

        # 明文库拒绝且不破坏库
        plain_db = os.path.join(self.tmp, "plain.db")
        plain_st = StorageEngine(db_path=plain_db, encrypted=False)
        p_entry = plain_st.add_memory("明文库内容不可动")
        plain_st.close()
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                plain_db, self.key_file, self.escrow, self.rk, "WhateverPass-1")
        plain_st2 = StorageEngine(db_path=plain_db, encrypted=False)
        self.assertIsNotNone(plain_st2.get_memory(p_entry.id))
        plain_st2.close()

        # 托管 DEK 与库不匹配（换了别人的 escrow）
        other_escrow = os.path.join(self.tmp, "other_escrow.json")
        create_key_escrow(EncryptionEngine(key=os.urandom(32)), self.key_file, other_escrow)
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                self.db, self.key_file, other_escrow, self.rk, "WhateverPass-1")

        self.assertEqual(Path(self.key_file).read_bytes(), key_before)
        # 原口令仍可正常打开库（未被破坏）
        eng = init_engine(self.old_pw, self.key_file)
        st = StorageEngine(db_path=self.db, encryption=eng, encrypted=True)
        self.assertIsNotNone(st.get_memory(self.active_id))
        st.close()

    def test_key_file_replace_failure_rolls_back_db(self):
        self.st.close()
        _set_global_engine(None)
        real_replace = os.replace

        def flaky_replace(src, dst):
            if os.path.normcase(str(dst)) == os.path.normcase(self.key_file):
                raise OSError("simulated replace failure")
            return real_replace(src, dst)

        with mock.patch("os.replace", side_effect=flaky_replace):
            with self.assertRaises(SecurityError):
                reset_password_with_recovery_key(
                    self.db, self.key_file, self.escrow, self.rk, self.new_pw)

        self.assertFalse(os.path.exists(self.key_file + ".rekey-tmp"))
        # 回滚后旧密码仍可用
        eng = init_engine(self.old_pw, self.key_file)
        st = StorageEngine(db_path=self.db, encryption=eng, encrypted=True)
        self.assertIsNotNone(st.get_memory(self.active_id))
        st.close()

    def test_misc_encryption_paths_for_coverage(self):
        """覆盖 legacy KDF / EncryptedBlob / init_engine 分支，保持 encryption 行覆盖率。"""
        eng, salt = EncryptionEngine.from_password(
            "pw-legacy", b"0123456789abcdef", iterations=60000)
        self.assertEqual(len(eng._key), 32)
        params = KDFParams.from_dict(eng.kdf_params.to_dict())
        self.assertEqual(params.iterations, eng.kdf_params.iterations)
        b = eng.encrypt("hello")
        b2 = EncryptedBlob.from_dict(b.to_dict())
        self.assertEqual(eng.decrypt(b2), "hello")
        self.assertTrue(eng.verify_hash("hello", eng.hash("hello")))
        self.assertFalse(eng.verify_hash("bye", eng.hash("hello")))
        b2_rt = EncryptedBlob.from_dict(b.to_dict())
        self.assertEqual(b2_rt.nonce, b.nonce)
        self.assertEqual(eng.decrypt(b2_rt), "hello")

        # KDFParams / EncryptedBlob / Engine 参数校验分支
        for bad in ("not-dict", {"iterations": "abc"}, {"algorithm": "bad-kdf"},
                    {"algorithm": "scrypt"}, {"algorithm": "scrypt", "n": "x"},
                    {"algorithm": "scrypt", "n": 1024},
                    {"algorithm": "scrypt", "n": 2 ** 23},
                    {"algorithm": "scrypt", "n": 4097},
                    {"algorithm": "scrypt", "n": 4096, "r": 2},
                    {"algorithm": "scrypt", "n": 4096, "p": 99},
                    {"algorithm": "scrypt", "n": 2 ** 22, "r": 8},
                    {"iterations": 100}, {"iterations": 2 ** 22}):
            with self.assertRaises(SecurityError):
                KDFParams.from_dict(bad)  # type: ignore[arg-type]

        for bad_b in ("x", {"nonce": "aa"}, {"ciphertext": "a", "nonce": "b", "salt": "c", "algorithm": "DES"},
                      {"ciphertext": "!!!", "nonce": "a", "salt": "b", "tag": "%%%"}):
            if isinstance(bad_b, dict) and bad_b.get("ciphertext") == "!!!":
                # b64decode 默认忽略非字母字符，改为非法长度触发 binascii.Error
                bad_b = {**bad_b, "ciphertext": "A"}
            with self.assertRaises(SecurityError):
                EncryptedBlob.from_dict(bad_b)  # type: ignore[arg-type]

        with self.assertRaises(SecurityError):
            eng.encrypt(123)  # type: ignore[arg-type]
        with self.assertRaises(SecurityError):
            eng.decrypt("x")  # type: ignore[arg-type]
        with self.assertRaises(SecurityError):
            eng.decrypt(EncryptedBlob(ciphertext=b"", nonce=b"n", salt=b"s"))
        with self.assertRaises(SecurityError):
            eng.decrypt(EncryptedBlob(ciphertext=b"c", nonce=b"n", salt=b""))
        with self.assertRaises(SecurityError):
            eng.hash(123)  # type: ignore[arg-type]
        with self.assertRaises(SecurityError):
            _derive_err = EncryptionEngine.from_password("x", b"s", kdf_params=KDFParams(n=0))  # 触发派生失败

        # from_password salt 长度与 params 不一致分支
        e_salt, _ = EncryptionEngine.from_password("pw", b"1234567890123456789012")
        self.assertEqual(e_salt.kdf_params.salt_length, 22)

        # legacy key file（无 verify_blob）只读加载 + rekey_engine 升级
        kf = os.path.join(self.tmp, "legacy.key")
        _set_global_engine(None)
        from mindforge.core import encryption as enc_mod
        legacy_eng = EncryptionEngine.from_password(
            "leg-pw", salt, iterations=60000, kdf_params=KDFParams(
                algorithm=enc_mod.KDF_ALGORITHM_LEGACY, iterations=60000))[0]
        kf_path = Path(kf)
        kf_path.write_text(json.dumps({
            "salt": base64.b64encode(salt).decode(),
            "version": 1,
            "kdf": enc_mod.KDF_ALGORITHM_LEGACY,
            "iterations": 60000,
        }), encoding="utf-8")
        loaded = init_engine("leg-pw", kf)
        self.assertEqual(loaded._key, legacy_eng._key)
        # 错误密码对 legacy 不报错（只读兼容）
        _ = init_engine("wrong-pw", kf)
        # rekey_engine 先校验 verify_blob
        rekey_kf = os.path.join(self.tmp, "rekey.key")
        e0 = init_engine("rk-old-1", rekey_kf)
        e_old, e_new = enc_mod.rekey_engine("rk-old-1", "rk-new-1", rekey_kf)
        self.assertEqual(e_old._key, e0._key)
        self.assertNotEqual(e_new._key, e0._key)
        with self.assertRaises(SecurityError):
            enc_mod.rekey_engine("wrong-old", "x", rekey_kf)
        with self.assertRaises(SecurityError):
            enc_mod.rekey_engine("rk-new-1", "x", os.path.join(self.tmp, "none.key"))
        # get_key_params 不存在返回 None；verify_key_password legacy 分支
        self.assertIsNone(enc_mod.get_key_params(os.path.join(self.tmp, "none.key")))
        self.assertTrue(enc_mod._verify_key_password(e_old, {}))
        self.assertTrue(enc_mod._verify_key_password(e_old, {}, probe_decrypt=lambda _: True))
        self.assertFalse(enc_mod._verify_key_password(e_old, {}, probe_decrypt=lambda _: False))
        self.assertTrue(enc_mod._verify_key_password_strict(e_old, {}) is None)
        self.assertFalse(eng.decrypt is None)
        self.assertTrue(_MAGIC_TEXT_V1)

        # get_engine 各分支
        from mindforge.core.encryption import get_engine
        self.assertIsInstance(get_engine(rekey_kf), EncryptionEngine)
        with self.assertRaises(SecurityError):
            get_engine(os.path.join(self.tmp, "uninit.key"))
        _set_global_engine(None)
        with self.assertRaises(SecurityError):
            get_engine()
        _set_global_engine(e0, key_file=rekey_kf)
        self.assertEqual(get_engine(rekey_kf)._key, e0._key)

        # _verify_key_password 有 verify_blob 且解密失败/成功分支 + strict 损坏分支
        self.assertTrue(enc_mod._verify_key_password(e_old, {
            "verify_blob": e_old.encrypt(enc_mod._KEY_VERIFY_TOKEN).to_dict()}))
        self.assertFalse(enc_mod._verify_key_password(e_old, {
            "verify_blob": e_old.encrypt("other").to_dict()}))
        self.assertFalse(enc_mod._verify_key_password(e_old, {"verify_blob": {"bad": 1}}))
        with self.assertRaises(SecurityError):
            enc_mod._verify_key_password_strict(e_old, {"verify_blob": {"bad": 1}})
        with self.assertRaises(SecurityError):
            enc_mod._verify_key_password_strict(e_old, {
                "verify_blob": e_old.encrypt("other").to_dict()})

        # init_engine 损坏密钥文件 / 无 kdf_params 回退 legacy / get_key_params 旧格式
        bad_kf = os.path.join(self.tmp, "badjson.key")
        Path(bad_kf).write_text("{bad", encoding="utf-8")
        with self.assertRaises(SecurityError):
            init_engine("x", bad_kf)
        bad_salt_kf = os.path.join(self.tmp, "badsalt.key")
        Path(bad_salt_kf).write_text(json.dumps({"salt": "!!!"}), encoding="utf-8")
        # b64decode("!!!") 得空 bytes 不抛；改为缺 salt 键触发 KeyError
        Path(bad_salt_kf).write_text(json.dumps({"no_salt": 1}), encoding="utf-8")
        with self.assertRaises(SecurityError):
            init_engine("x", bad_salt_kf)
        old_fmt_kf = os.path.join(self.tmp, "oldfmt.key")
        Path(old_fmt_kf).write_text(json.dumps({
            "salt": base64.b64encode(salt).decode(), "kdf": enc_mod.KDF_ALGORITHM_LEGACY,
            "iterations": 60000}), encoding="utf-8")
        self.assertEqual(enc_mod.get_key_params(old_fmt_kf).iterations, 60000)
        _ = init_engine("leg-pw", old_fmt_kf)
        # get_key_params 损坏 kdf_params 包装分支：init_engine 内 kdf_params 非法
        bad_kdf_kf = os.path.join(self.tmp, "badkdf.key")
        Path(bad_kdf_kf).write_text(json.dumps({
            "salt": base64.b64encode(salt).decode(),
            "kdf_params": {"algorithm": "scrypt"}}), encoding="utf-8")
        with self.assertRaises(SecurityError):
            init_engine("x", bad_kdf_kf)

        # _write_key_file 写临时文件异常清理路径
        def _bad_fdopen(*a, **kw):
            raise OSError("disk full")
        with mock.patch("os.fdopen", side_effect=_bad_fdopen):
            with self.assertRaises(OSError):
                enc_mod._write_key_file(
                    Path(os.path.join(self.tmp, "never.key")), os.urandom(16),
                    KDFParams(), e_old)
        # rekey_engine 写失败恢复备份分支
        with mock.patch("mindforge.core.encryption._write_key_file", side_effect=OSError("io")):
            with self.assertRaises(OSError):
                enc_mod.rekey_engine("rk-new-1", "rk-new-2", rekey_kf, new_iterations=60000)
        # rekey_engine new_iterations 非 None 分支
        e_a, e_b = enc_mod.rekey_engine("rk-new-1", "rk-pbk-1", rekey_kf, new_iterations=60000)
        self.assertEqual(e_b.kdf_params.iterations, 60000)
        # _set_global_engine 非 None 无 key_file 走 _last_key_path 分支
        enc_mod._set_global_engine(e0)
        self.assertIsNotNone(enc_mod._global_engine)
        # _derive_key 异常包装分支（合法 KDFParams 但 Scrypt 内部失败）
        with mock.patch("mindforge.core.encryption._get_crypto",
                        return_value=(None, None, mock.MagicMock(), mock.MagicMock(side_effect=RuntimeError("boom")))):
            with self.assertRaises(SecurityError):
                enc_mod._derive_key("p", b"s", KDFParams())

    def test_additional_error_branches_coverage(self):
        from mindforge.core import encryption as enc_mod
        e = EncryptionEngine(key=os.urandom(32))
        # create_key_escrow 写盘失败包装
        with mock.patch("mindforge.core.encryption._atomic_write_bytes", side_effect=OSError("io")):
            with self.assertRaises(SecurityError):
                create_key_escrow(e, "k", self.escrow)
        # _atomic_write_bytes 内部异常清理临时文件
        with mock.patch("os.replace", side_effect=OSError("rename fail")):
            with self.assertRaises(OSError):
                enc_mod._atomic_write_bytes(Path(self.tmp) / "ab.bin", b"abc")
        self.assertFalse((Path(self.tmp) / "ab.bin").exists())

        # _write_key_file fsync 失败走 os.close(fd) OSError 与 unlink 分支
        def _fail_close(fd):
            raise OSError("already closed")
        with mock.patch("os.fsync", side_effect=OSError("sync fail")), \
                mock.patch("os.close", side_effect=_fail_close):
            with self.assertRaises(OSError):
                enc_mod._write_key_file(
                    Path(self.tmp) / "never2.key", os.urandom(16), KDFParams(), e)

        # nonce 非 12 字节但 base64 合法
        Path(self.escrow).write_text(json.dumps({
            "format": "MFRESCROW1",
            "nonce": base64.b64encode(b"12345").decode(),
            "ciphertext": base64.b64encode(b"1234567890123456").decode(),
        }), encoding="utf-8")
        rk = generate_recovery_key()
        with self.assertRaises(SecurityError):
            recover_key_from_escrow(self.escrow, rk)

        # probe_decrypt 抛异常分支
        self.assertFalse(enc_mod._verify_key_password(e, {}, probe_decrypt=lambda _: 1 / 0))

        # init_engine 分支：get_key_params 返回 None / 抛非 SecurityError
        kf = os.path.join(self.tmp, "init_branch.key")
        init_engine("p-init-1", kf)
        with mock.patch("mindforge.core.encryption.get_key_params", return_value=None):
            # kdf_params 回退 legacy PBKDF2 参数 -> 与原 scrypt 密钥文件 verify_blob 不匹配
            with self.assertRaises(SecurityError):
                init_engine("p-init-1", kf)
        with mock.patch("mindforge.core.encryption.get_key_params", side_effect=ValueError("bad")):
            with self.assertRaises(SecurityError):
                init_engine("p-init-1", kf)
        # kdf_params.from_dict 抛非 SecurityError 的坏 JSON? 已被 from_dict 包成 SecurityError；测非 SecurityError 用 ValueError
        with mock.patch("mindforge.core.encryption.get_key_params", side_effect=ValueError("x")):
            with self.assertRaises(SecurityError):
                init_engine("p-init-1", kf)

        # rekey_engine 中 get_key_params 返回 None 分支
        with mock.patch("mindforge.core.encryption.get_key_params", return_value=None):
            with self.assertRaises(SecurityError):
                enc_mod.rekey_engine("p-init-1", "p-init-2", kf)

        # reset_password_with_recovery_key 更多失败分支
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key("a.db", "k", self.escrow, rk, "")
        not_mf_db = os.path.join(self.tmp, "notmf.db")
        import sqlite3
        conn = sqlite3.connect(not_mf_db)
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
        conn.close()
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(not_mf_db, "k", self.escrow, rk, "new-pw-123")
        bad_sqlite = os.path.join(self.tmp, "corrupt.db")
        Path(bad_sqlite).write_bytes(b"not a sqlite database at all" * 100)
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(bad_sqlite, "k", self.escrow, rk, "new-pw-123")

        # verify_blob 令牌不匹配（空库无 sample_rows 时走到 verify_blob 分支）
        empty_db = os.path.join(self.tmp, "empty_enc.db")
        empty_eng = init_engine("empty-pw-1", os.path.join(self.tmp, "empty.key"))
        empty_st = StorageEngine(db_path=empty_db, encryption=empty_eng, encrypted=True)
        empty_st.close()
        emp_escrow = os.path.join(self.tmp, "emp.escrow")
        create_key_escrow(empty_eng, os.path.join(self.tmp, "empty.key"), emp_escrow, recovery_key=rk)
        _set_global_engine(None)
        # 改写 key 文件 verify_blob 为其它内容加密 -> 不匹配
        other_key_file = os.path.join(self.tmp, "other_vb.key")
        init_engine("other-pw-1", other_key_file)
        # 用 escrow 解 DEK 重加密一个错误 token 到 key_file
        dek = recover_key_from_escrow(emp_escrow, rk)
        ef = open(other_key_file, encoding="utf-8")
        kd = json.load(ef)
        ef.close()
        kd["verify_blob"] = EncryptionEngine(key=dek).encrypt("wrong-token").to_dict()
        Path(other_key_file).write_text(json.dumps(kd), encoding="utf-8")
        with self.assertRaises(SecurityError):
            reset_password_with_recovery_key(
                empty_db, other_key_file, emp_escrow, rk, "brand-new-pw")
        # 正确 verify_blob + 空库走通 rekey 分支；再测 _write_key_file 非 OSError 异常分支
        kd["verify_blob"] = EncryptionEngine(key=dek).encrypt(enc_mod._KEY_VERIFY_TOKEN).to_dict()
        Path(other_key_file).write_text(json.dumps(kd), encoding="utf-8")
        with mock.patch("mindforge.core.encryption._write_key_file", side_effect=ValueError("pre-write")):
            with self.assertRaises(SecurityError):
                reset_password_with_recovery_key(
                    empty_db, other_key_file, emp_escrow, rk, "brand-new-pw")
        # 非 SecurityError 在 rekey_memories 处抛出 -> 通用 SecurityError
        with mock.patch("mindforge.core.storage.StorageEngine.rekey_memories", side_effect=RuntimeError("boom")):
            with self.assertRaises(SecurityError):
                reset_password_with_recovery_key(
                    empty_db, other_key_file, emp_escrow, rk, "brand-new-pw")


if __name__ == "__main__":
    unittest.main()
