import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from mindforge import MindForge
from mindforge.core.types import PrivacyLevel
from mindforge.modules.share_conflict import SharedConflictResolver


class TestShareConflictSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mf_share_conflict_sec_")
        self.mf = MindForge(db_path=str(Path(self.tmp.name) / "memory.db"),
                            encrypted=False)

    def tearDown(self):
        self.mf.close()
        self.tmp.cleanup()

    def _conflict(self, entry, content="incoming full secret marker",
                  peer="peer-a", timestamp=None):
        incoming = {"memory_id": entry.id, "content": content,
                    "from_peer": peer}
        if timestamp is not None:
            incoming["timestamp"] = timestamp
        return self.mf.share_conflict.detect_incoming(incoming)["conflict_id"]

    def _status(self, conflict_id):
        row = self.mf.share_conflict._conn().execute(
            "SELECT status FROM share_conflicts WHERE id = ?",
            (conflict_id,)).fetchone()
        return row["status"] if row else None

    def test_list_hides_private_snapshots_and_full_incoming_content(self):
        entry = self.mf.add("alice local snapshot secret", privacy=PrivacyLevel.PRIVATE,
                            source_agent="alice")
        conflict_id = self._conflict(entry)

        hidden = self.mf.share_conflict.list_conflicts(actor="bob")
        self.assertEqual(hidden, [])
        rendered = json.dumps(hidden, ensure_ascii=False)
        self.assertNotIn("alice local snapshot secret", rendered)
        self.assertNotIn("incoming full secret marker", rendered)

        own = self.mf.share_conflict.list_conflicts(actor="alice")
        self.assertEqual([c["conflict_id"] for c in own], [conflict_id])
        self.assertIn("incoming full secret marker",
                      json.dumps(own, ensure_ascii=False))
        self.assertEqual(len(self.mf.share_conflict.list_conflicts()), 1)

    def test_session_read_access_does_not_grant_conflict_mutation(self):
        entry = self.mf.add("session shared internal note",
                            privacy=PrivacyLevel.INTERNAL,
                            source_agent="alice", source_session="s1")
        conflict_id = self._conflict(entry)
        self.assertEqual(len(self.mf.share_conflict.list_conflicts(
            actor="bob", session_id="s1")), 1)
        self.assertEqual(self.mf.share_conflict.list_conflicts(
            actor="bob", session_id="s2"), [])
        self.assertFalse(self.mf.share_conflict.resolve(
            conflict_id, "lww", actor="bob", session_id="s1")["success"])
        self.assertFalse(self.mf.share_conflict.dismiss(
            conflict_id, actor="bob", session_id="s1")["success"])
        self.assertEqual(self._status(conflict_id), "open")

    def test_public_read_access_does_not_grant_resolve_or_dismiss(self):
        entry = self.mf.add("public note owned by alice",
                            privacy=PrivacyLevel.PUBLIC, source_agent="alice")
        conflict_id = self._conflict(entry)
        self.assertEqual(len(self.mf.share_conflict.list_conflicts(actor="bob")), 1)
        self.assertFalse(self.mf.share_conflict.resolve(
            conflict_id, "lww", actor="bob")["success"])
        self.assertFalse(self.mf.share_conflict.dismiss(
            conflict_id, actor="bob")["success"])
        self.assertEqual(self._status(conflict_id), "open")
        self.assertEqual(self.mf.get(entry.id).content, "public note owned by alice")
        self.assertTrue(self.mf.share_conflict.dismiss(
            conflict_id, actor="alice")["success"])

    def test_owner_can_resolve_and_dismiss(self):
        entry = self.mf.add("private original", privacy=PrivacyLevel.PRIVATE,
                            source_agent="alice")
        conflict_id = self._conflict(entry, "private incoming", timestamp=9999999999.0)
        resolved = self.mf.share_conflict.resolve(
            conflict_id, "lww", actor="alice")
        self.assertTrue(resolved["success"])
        self.assertEqual(self.mf.get(entry.id, actor="alice").content,
                         "private incoming")

        entry2 = self.mf.add("another private note", privacy=PrivacyLevel.PRIVATE,
                             source_agent="alice")
        conflict_id2 = self._conflict(entry2, "another incoming")
        self.assertTrue(self.mf.share_conflict.dismiss(
            conflict_id2, actor="alice")["success"])

    def test_metadata_owner_can_manage_public_conflict(self):
        entry = self.mf.add("metadata owned public note",
                            privacy=PrivacyLevel.PUBLIC,
                            metadata={"owner": "alice"})
        conflict_id = self._conflict(entry)
        self.assertTrue(self.mf.share_conflict.dismiss(
            conflict_id, actor="alice")["success"])

    def test_acl_write_allows_but_read_only_denies_mutation(self):
        entry = self.mf.add("federated public note", privacy=PrivacyLevel.PUBLIC,
                            source_agent="alice")
        self.mf.federated.register_peer("reader", "Reader", trust_level=0.9)
        self.mf.federated.register_peer("writer", "Writer", trust_level=0.9)
        self.mf.federated_acl.add_rule(
            "reader", f"memory:{entry.id}", "read", effect="allow")
        self.mf.federated_acl.add_rule(
            "writer", f"memory:{entry.id}", "write", effect="allow",
            trust_min=0.8)
        conflict_id = self._conflict(entry, "writer incoming", timestamp=9999999999.0)

        self.assertEqual(len(self.mf.share_conflict.list_conflicts(actor="reader")), 1)
        self.assertFalse(self.mf.share_conflict.resolve(
            conflict_id, "lww", actor="reader")["success"])
        self.assertFalse(self.mf.share_conflict.dismiss(
            conflict_id, actor="reader")["success"])
        self.assertEqual(self._status(conflict_id), "open")
        self.assertTrue(self.mf.share_conflict.resolve(
            conflict_id, "lww", actor="writer")["success"])

    def test_privacy_write_grant_allows_but_read_grant_does_not(self):
        entry = self.mf.add("grant controlled private note",
                            privacy=PrivacyLevel.PRIVATE, source_agent="alice")
        self.mf.privacy_engine.grant_access(
            entry.id, "reader", granted_by="alice", access_level="read")
        self.mf.privacy_engine.grant_access(
            entry.id, "writer", granted_by="alice", access_level="write")
        conflict_id = self._conflict(entry)

        self.assertEqual(len(self.mf.share_conflict.list_conflicts(actor="reader")), 1)
        self.assertFalse(self.mf.share_conflict.dismiss(
            conflict_id, actor="reader")["success"])
        self.assertTrue(self.mf.share_conflict.dismiss(
            conflict_id, actor="writer")["success"])

    def test_empty_or_missing_authorization_sets_fail_closed(self):
        entry = self.mf.add("public fail closed note", privacy=PrivacyLevel.PUBLIC)
        conflict_id = self._conflict(entry)
        resolver = SharedConflictResolver(
            self.mf.storage,
            authorize=lambda *_: set(),
            authorize_change=lambda *_: set(),
        )
        self.assertEqual(resolver.list_conflicts(actor="bob"), [])
        self.assertFalse(resolver.resolve(conflict_id, "lww", actor="bob")["success"])
        self.assertFalse(resolver.dismiss(conflict_id, actor="bob")["success"])
        bare = SharedConflictResolver(self.mf.storage)
        self.assertEqual(bare.list_conflicts(actor="bob"), [])
        self.assertFalse(bare.resolve(conflict_id, "lww", actor="bob")["success"])
        self.assertEqual(self._status(conflict_id), "open")

    def test_deleted_local_memory_requires_local_trust_to_auto_close(self):
        entry = self.mf.add("deleted private note", privacy=PrivacyLevel.PRIVATE,
                            source_agent="alice")
        conflict_id = self._conflict(entry)
        self.assertTrue(self.mf.storage.delete_memory(entry.id))
        denied = self.mf.share_conflict.resolve(conflict_id, "lww", actor="alice")
        self.assertFalse(denied["success"])
        self.assertEqual(self._status(conflict_id), "open")
        trusted = self.mf.share_conflict.resolve(conflict_id, "lww")
        self.assertTrue(trusted["success"])
        self.assertEqual(trusted["resolution"], "lww_local_deleted")

    def test_resolved_branch_snapshot_is_hidden_without_branch_access(self):
        entry = self.mf.add("public parent note", privacy=PrivacyLevel.PUBLIC,
                            source_agent="alice")
        conflict_id = self._conflict(entry, "branch incoming secret", peer="peer-b")
        self.assertTrue(self.mf.share_conflict.resolve(
            conflict_id, "keep_both")["success"])
        self.assertIsNotNone(self.mf.get(entry.id, actor="bob"))
        self.assertEqual(self.mf.share_conflict.list_conflicts(
            status="resolved", actor="bob"), [])
        trusted = self.mf.share_conflict.list_conflicts(status="resolved")
        self.assertEqual(len(trusted), 1)
        self.assertIn("branch incoming secret",
                      json.dumps(trusted, ensure_ascii=False))

    def test_limit_is_applied_after_visibility_filtering(self):
        private = self.mf.add("newest private note", privacy=PrivacyLevel.PRIVATE,
                              source_agent="alice")
        public = self.mf.add("older public note", privacy=PrivacyLevel.PUBLIC)
        private_id = self._conflict(private, "newest private incoming")
        public_id = self._conflict(public, "older public incoming")
        conn = self.mf.share_conflict._conn()
        conn.execute("UPDATE share_conflicts SET created_at = 200 WHERE id = ?",
                     (private_id,))
        conn.execute("UPDATE share_conflicts SET created_at = 100 WHERE id = ?",
                     (public_id,))
        conn.commit()
        visible = self.mf.share_conflict.list_conflicts(actor="bob", limit=1)
        self.assertEqual([c["conflict_id"] for c in visible], [public_id])


class TestShareConflictMCPForwarding(unittest.TestCase):
    def test_handlers_forward_caller_and_session(self):
        from mindforge.mcp.server import (
            h_share_conflict_dismiss, h_share_conflict_list, h_share_conflict_resolve,
        )
        facade = Mock()
        facade.share_conflict.list_conflicts.return_value = []
        facade.share_conflict.resolve.return_value = {"success": True}
        facade.share_conflict.dismiss.return_value = {"success": True}

        h_share_conflict_list(facade, {
            "agent_id": "bob", "session_id": "s1", "status": "open", "limit": 7})
        facade.share_conflict.list_conflicts.assert_called_once_with(
            status="open", limit=7, actor="bob", session_id="s1")
        h_share_conflict_resolve(facade, {
            "conflict_id": "cfl_1", "strategy": "lww", "actor": "bob",
            "session_id": "s1"})
        facade.share_conflict.resolve.assert_called_once_with(
            "cfl_1", "lww", actor="bob", session_id="s1")
        h_share_conflict_dismiss(facade, {
            "conflict_id": "cfl_2", "agent_id": "bob", "session_id": "s1"})
        facade.share_conflict.dismiss.assert_called_once_with(
            "cfl_2", actor="bob", session_id="s1")

    def test_server_actor_overrides_client_identity(self):
        from mindforge.mcp.server import _handle_tools_call
        facade = Mock()
        facade.share_conflict.resolve.return_value = {"success": True}
        request = {"params": {"name": "share_conflict_resolve", "arguments": {
            "conflict_id": "cfl_1", "strategy": "lww", "actor": "mallory",
            "session_id": "s1"}}}
        envelope = _handle_tools_call(facade, request, actor="alice")
        self.assertFalse(envelope.get("isError", False))
        facade.share_conflict.resolve.assert_called_once_with(
            "cfl_1", "lww", actor="alice", session_id="s1")


if __name__ == "__main__":
    unittest.main()
