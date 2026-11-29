# -*- coding: utf-8 -*-
"""v6.7.5 联邦 MCP 身份、授权与隐私过滤回归测试。"""

import json
import os
import tempfile
import unittest
from unittest import mock

from mindforge import MindForge
from mindforge.core.types import MemoryConfig, PrivacyLevel
from mindforge.mcp.server import HANDLERS, _handle_tools_call
from mindforge.modules.federated import PeerStatus


class TestFederatedSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mf_v675_fed_")
        self.mf = MindForge(config=MemoryConfig(
            db_path=os.path.join(self.tmp.name, "memory.db"),
            encrypted=False,
            auto_extract_graph=False,
        ))

    def tearDown(self):
        self.mf.close()
        self.tmp.cleanup()

    def _peer(self, peer_id="peer-a", trust=0.9, status=PeerStatus.ONLINE):
        peer = self.mf.federated.register_peer(peer_id, peer_id, trust_level=trust)
        peer.status = status
        return peer

    def _allow(self, peer_id, memory_id):
        return self.mf.federated_acl.add_rule(
            peer_id, f"memory:{memory_id}", "read", effect="allow")

    @staticmethod
    def _text(envelope):
        return json.loads(envelope["content"][0]["text"])

    def test_dispatcher_uses_only_server_derived_federated_actor(self):
        captured = {}

        def fake_handler(_mf, args):
            captured.update(args)
            return {"ok": True}

        with mock.patch.dict(HANDLERS, {"fed_peer_list": fake_handler}):
            _handle_tools_call(self.mf, {"params": {
                "name": "fed_peer_list",
                "arguments": {"actor": "alice", "agent_id": "alice"},
            }}, actor="bob")
            self.assertEqual(captured["actor"], "bob")
            self.assertEqual(captured["agent_id"], "bob")

            captured.clear()
            _handle_tools_call(self.mf, {"params": {
                "name": "fed_peer_list",
                "arguments": {"actor": "alice", "agent_id": "alice"},
            }})
            self.assertNotIn("actor", captured)
            self.assertNotIn("agent_id", captured)

    def test_peer_and_acl_administration_requires_trusted_cli(self):
        self.assertFalse(HANDLERS["fed_peer_register"](
            self.mf, {"actor": "bob", "peer_id": "p", "name": "P"})["ok"])
        self.assertFalse(HANDLERS["fed_peer_remove"](
            self.mf, {"actor": "bob", "peer_id": "p"})["ok"])
        self.assertFalse(HANDLERS["fed_acl_add"](
            self.mf, {"actor": "bob", "principal": "p", "resource": "all"})["ok"])
        self.assertFalse(HANDLERS["fed_acl_list"](self.mf, {"actor": "bob"})["ok"])
        self.assertFalse(HANDLERS["fed_acl_stats"](self.mf, {"actor": "bob"})["ok"])
        self.assertNotIn("p", self.mf.federated.peers)

    def test_ordinary_peer_list_and_search_hide_untrusted_nodes(self):
        self._peer("trusted")
        self._peer("low", trust=0.1)
        self._peer("untrusted", status=PeerStatus.UNTRUSTED)
        peers = HANDLERS["fed_peer_list"](self.mf, {"actor": "bob"})
        self.assertEqual([p["peer_id"] for p in peers], ["trusted"])
        results = HANDLERS["fed_search"](self.mf, {
            "actor": "bob", "query": "anything",
            "peer_ids": ["trusted", "low", "untrusted", "unknown"],
        })
        self.assertEqual(set(results), {"trusted"})

        memory = self.mf.add("share target", privacy=PrivacyLevel.PUBLIC,
                             source_agent="alice")
        self._allow("untrusted", memory.id)
        self.assertIsNone(HANDLERS["fed_memory_share"](self.mf, {
            "actor": "alice", "memory_id": memory.id,
            "peer_ids": ["untrusted"],
        }))

    def test_share_and_revoke_require_owner_even_with_read_grant(self):
        memory = self.mf.add("alice private", privacy=PrivacyLevel.PRIVATE,
                             source_agent="alice")
        self._peer()
        self._allow("peer-a", memory.id)
        self.mf.privacy_engine.grant_access(
            memory.id, "bob", granted_by="alice", access_level="read")

        self.assertIsNone(HANDLERS["fed_memory_share"](self.mf, {
            "actor": "bob", "memory_id": memory.id, "peer_ids": ["peer-a"],
        }))
        shared = HANDLERS["fed_memory_share"](self.mf, {
            "actor": "alice", "memory_id": memory.id, "peer_ids": ["peer-a"],
        })
        self.assertIsNotNone(shared)
        self.assertFalse(HANDLERS["fed_memory_revoke"](self.mf, {
            "actor": "bob", "memory_id": memory.id,
        }))
        self.assertIn(memory.id, self.mf.federated.shared_memories)
        self.assertTrue(HANDLERS["fed_memory_revoke"](self.mf, {
            "actor": "alice", "memory_id": memory.id,
        }))

    def test_private_strict_search_filtered_and_top_k_backfilled(self):
        for i in range(25):
            self.mf.add(f"needle private {i}", privacy=PrivacyLevel.PRIVATE,
                        source_agent="alice")
        self.mf.add("needle strict", privacy=PrivacyLevel.STRICT,
                    source_agent="alice")
        public = self.mf.add("needle public", privacy=PrivacyLevel.PUBLIC)
        self._peer()

        bob = HANDLERS["fed_search"](self.mf, {
            "actor": "bob", "query": "needle", "max_per_peer": 1,
        })
        hits = bob["peer-a"]
        self.assertEqual([h["entry"].id for h in hits], [public.id])

        alice = HANDLERS["fed_search"](self.mf, {
            "actor": "alice", "query": "needle", "max_per_peer": 30,
        })
        ids = {h["entry"].id for h in alice["peer-a"]}
        self.assertIn(public.id, ids)
        self.assertEqual(len(ids), 26)  # PUBLIC + 25 PRIVATE；STRICT 仍不可见

    def test_shared_list_is_scoped_to_managed_memories(self):
        alice_memory = self.mf.add("alice note", privacy=PrivacyLevel.PRIVATE,
                                   source_agent="alice")
        bob_memory = self.mf.add("bob note", privacy=PrivacyLevel.PUBLIC,
                                 source_agent="bob")
        self._peer()
        self._allow("peer-a", alice_memory.id)
        self._allow("peer-a", bob_memory.id)
        self.mf.federated.share_memory(alice_memory.id, ["peer-a"])
        self.mf.federated.share_memory(bob_memory.id, ["peer-a"])

        bob = HANDLERS["fed_memory_list_shared"](self.mf, {"actor": "bob"})
        self.assertEqual([r["memory_id"] for r in bob], [bob_memory.id])
        self.assertEqual(HANDLERS["fed_memory_list_shared"](self.mf, {
            "actor": "bob", "peer_id": "unknown",
        }), [])

        self.mf.federated.peers["peer-a"].status = PeerStatus.UNTRUSTED
        bob = HANDLERS["fed_memory_list_shared"](self.mf, {"actor": "bob"})
        self.assertEqual([r["memory_id"] for r in bob], [bob_memory.id])
        self.assertEqual(bob[0]["shared_with"], [])

    def test_acl_check_ignores_client_trust_and_memory_metadata(self):
        memory = self.mf.add("classified", category="public", tags=["open"],
                             privacy=PrivacyLevel.PUBLIC, source_agent="alice")
        self._peer(trust=0.2)
        self.mf.federated_acl.add_rule(
            "peer-a", "category:secret", "read", effect="allow", trust_min=0.7)
        denied = HANDLERS["fed_acl_check"](self.mf, {
            "peer_id": "peer-a", "memory_id": memory.id,
            "peer_trust": 1.0, "memory_category": "secret", "memory_tags": ["secret"],
        })
        self.assertFalse(denied["allowed"])

        self.mf.federated.update_trust_level("peer-a", 0.9)
        self.mf.federated_acl.add_rule(
            "peer-a", "category:public", "read", effect="allow", priority=200)
        allowed = HANDLERS["fed_acl_check"](self.mf, {
            "peer_id": "peer-a", "memory_id": memory.id,
            "memory_category": "secret", "memory_tags": ["secret"],
        })
        self.assertTrue(allowed["allowed"])

    def test_conflict_snapshots_and_resolution_are_owner_scoped(self):
        memory = self.mf.add("local version", privacy=PrivacyLevel.PRIVATE,
                             source_agent="alice")
        conflict = self.mf.share_conflict.detect_incoming({
            "memory_id": memory.id, "content": "incoming version", "from_peer": "peer-a",
        })
        self.assertTrue(conflict["conflict"])
        conflict_id = conflict["conflict_id"]

        self.assertEqual(HANDLERS["share_conflict_list"](
            self.mf, {"actor": "bob"})["conflicts"], [])
        visible = HANDLERS["share_conflict_list"](self.mf, {"actor": "alice"})
        self.assertEqual(len(visible["conflicts"]), 1)
        self.assertIn("incoming version", str(visible["conflicts"][0]))

        self.assertFalse(HANDLERS["share_conflict_dismiss"](
            self.mf, {"actor": "bob", "conflict_id": conflict_id})["success"])
        self.assertFalse(HANDLERS["share_conflict_resolve"](
            self.mf, {"actor": "bob", "conflict_id": conflict_id,
                      "strategy": "lww"})["success"])
        self.assertTrue(HANDLERS["share_conflict_dismiss"](
            self.mf, {"actor": "alice", "conflict_id": conflict_id})["success"])

    def test_stats_do_not_expose_global_peer_or_conflict_counts(self):
        self._peer("trusted")
        self._peer("low", trust=0.1)
        stats = HANDLERS["fed_stats"](self.mf, {"actor": "bob"})
        self.assertEqual(stats["total_peers"], 1)
        self.assertFalse(HANDLERS["share_conflict_stats"](
            self.mf, {"actor": "bob"})["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
