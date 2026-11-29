import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mindforge import MindForge
from mindforge.core.paths import database_is_encrypted, encryption_config
from mindforge.core.types import PrivacyLevel
from mindforge.mcp.server import (
    h_memory_list, h_memory_search, h_timeline_viz, h_memory_valid_at,
)


class _ConnectionProxy:
    def __init__(self, conn, fail_fts=False):
        self.conn = conn
        self.fail_fts = fail_fts

    def execute(self, sql, *args):
        if self.fail_fts and "INSERT INTO memory_fts" in sql:
            raise sqlite3.OperationalError("simulated FTS failure")
        return self.conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.conn, name)


class TestV575Hardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mf_v575_")
        self.root = Path(self.tmp.name)
        self.mf = MindForge(db_path=str(self.root / "memory.db"), encrypted=False)

    def tearDown(self):
        self.mf.close()
        self.tmp.cleanup()

    def test_mcp_list_requires_actor_and_filters_private(self):
        self.mf.add("private secret", privacy=PrivacyLevel.PRIVATE,
                    source_agent="alice")
        self.mf.add("public note", privacy=PrivacyLevel.PUBLIC)
        self.assertFalse(h_memory_list(self.mf, {})["ok"])
        result = h_memory_list(self.mf, {"actor": "bob"})
        self.assertEqual([r["content"] for r in result["results"]], ["public note"])
        self.assertFalse(h_memory_valid_at(self.mf, {})["ok"])
        self.assertFalse(h_memory_search(self.mf, {"query": "secret"})["ok"])
        self.assertEqual(h_memory_search(
            self.mf, {"query": "note", "actor": "bob"})["count"], 1)
        self.assertEqual(h_memory_search(self.mf, {
            "query": "secret", "actor": "bob", "agent_id": "alice"})["count"], 0)

    def test_mcp_timeline_rejects_unbounded_days(self):
        for days in (0, -1, 3651, 10**9, "bad"):
            with self.subTest(days=days):
                self.assertFalse(h_timeline_viz(self.mf, {"days": days})["ok"])
        self.assertTrue(h_timeline_viz(self.mf, {"days": 3650})["ok"])

    def test_timeline_core_rejects_unbounded_days(self):
        with self.assertRaises(ValueError):
            self.mf.timeline_visual(days=10**9)

    def test_connector_rejects_path_outside_database_directory(self):
        outside = self.root.parent / (self.root.name + "-outside.txt")
        outside.write_text("host secret that must not be imported", encoding="utf-8")
        try:
            with self.assertRaises(ValueError):
                self.mf.connector_ingest("markdown", str(outside))
            self.assertEqual(self.mf.stats()["total"], 0)
        finally:
            outside.unlink(missing_ok=True)

    def test_connector_allows_database_sibling(self):
        source = self.root / "notes.md"
        source.write_text("allowed note paragraph", encoding="utf-8")
        stats = self.mf.connector_ingest("markdown", str(source))
        self.assertEqual(stats["imported"], 1)

    def test_passport_filters_actor_and_omits_strict(self):
        self.mf.add("alice private", privacy=PrivacyLevel.PRIVATE,
                    source_agent="alice")
        self.mf.add("strict secret", privacy=PrivacyLevel.STRICT,
                    source_agent="alice")
        self.mf.add("public note", privacy=PrivacyLevel.PUBLIC)
        own = self.mf.passport_export(actor="alice", include_skills=False)
        self.assertEqual({m["content"] for m in own["passport"]["memories"]},
                         {"alice private", "public note"})
        other = self.mf.passport_export(actor="bob", include_skills=False)
        self.assertEqual([m["content"] for m in other["passport"]["memories"]],
                         ["public note"])

    def test_encryption_detection_is_read_only_and_explicit_path_does_not_fall_back(self):
        db = self.root / "memory.db"
        legacy = self.root / "data" / ".key"
        legacy.parent.mkdir()
        legacy.write_text("key", encoding="utf-8")
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            resolved, encrypted = encryption_config(str(db))
            self.assertEqual(resolved, str(legacy))
            self.assertTrue(encrypted)
            explicit = str(self.root / "missing.key")
            resolved, encrypted = encryption_config(str(db), explicit)
            self.assertEqual(resolved, explicit)
            self.assertFalse(encrypted)
            self.assertFalse(database_is_encrypted(str(self.root / "absent.db")))
            self.assertFalse((self.root / "absent.db").exists())
        finally:
            os.chdir(previous)

    def test_explicit_missing_key_does_not_fall_back(self):
        legacy = self.root / "data" / ".key"
        legacy.parent.mkdir()
        legacy.write_text("not a real key", encoding="utf-8")
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            explicit = str(self.root / "missing.key")
            mf = MindForge(db_path=str(self.root / "other.db"),
                           key_file=explicit, encrypted=True)
            self.assertEqual(mf.config.key_file, explicit)
            self.assertTrue(mf._pending_encryption)
        finally:
            os.chdir(previous)

    def test_batch_add_rolls_back_row_when_fts_fails(self):
        proxy = _ConnectionProxy(self.mf._storage._get_conn(), fail_fts=True)
        with mock.patch.object(self.mf._storage, "_get_conn", return_value=proxy):
            count = self.mf._storage.batch_add([{"content": "must rollback"}])
        self.assertEqual(count, 0)
        self.assertEqual(self.mf._storage.get_detailed_stats()["total"], 0)
        self.assertEqual(self.mf._storage.get_detailed_stats()["by_category"], {})

    def test_batch_add_continues_after_invalid_entry(self):
        count = self.mf._storage.batch_add([
            {"content": "valid entry"}, {"content": "x" * 1000001},
            {"content": "another valid"}])
        self.assertEqual(count, 2)
        self.assertEqual(self.mf._storage.get_detailed_stats()["total"], 2)

    def test_key_lock_excludes_other_processes(self):
        from mindforge.core.filelock import exclusive_file_lock
        lock = self.root / "key.lock"
        code = (
            "from pathlib import Path; "
            "from mindforge.core.filelock import exclusive_file_lock; "
            f"exclusive_file_lock(Path({str(lock)!r}), timeout=0.05).__enter__()"
        )
        with exclusive_file_lock(lock):
            proc = subprocess.run([sys.executable, "-c", code],
                                  capture_output=True, text=True, timeout=20)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("TimeoutError", proc.stderr)

    def test_passport_export_of_encrypted_database_has_plaintext(self):
        password = "correct horse battery staple"
        enc = MindForge(db_path=str(self.root / "encrypted.db"), encrypted=True)
        try:
            enc.init_with_password(password)
            enc.add("encrypted portable note", privacy=PrivacyLevel.PUBLIC)
            exported = enc.passport_export(include_skills=False)
            self.assertEqual(exported["passport"]["memories"][0]["content"],
                             "encrypted portable note")
        finally:
            enc.close()


if __name__ == "__main__":
    unittest.main()
