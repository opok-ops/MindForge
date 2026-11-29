import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mindforge import MindForge
from mindforge.core.types import PrivacyLevel


class TestV675PrivacyHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mf_v675_privacy_")
        self.root = Path(self.tmp.name)
        self.mf = MindForge(db_path=str(self.root / "memory.db"), encrypted=False)

    def tearDown(self):
        self.mf.close()
        self.tmp.cleanup()

    def _private(self, content="alice private secret", agent="alice"):
        return self.mf.add(content, privacy=PrivacyLevel.PRIVATE,
                           source_agent=agent)

    def _public(self, content="bob public note"):
        return self.mf.add(content, privacy=PrivacyLevel.PUBLIC,
                           source_agent="bob")

    def test_preview_derived_content_filters_private_memories(self):
        private = self._private()
        public = self._public()
        preview = self.mf.memory_preview
        channel = preview.open_preview_channel()
        try:
            self.assertFalse(preview.snapshot_memory(
                channel["channel_id"], private.id, actor="bob")["success"])
            self.assertFalse(preview.timeline(private.id, actor="bob")["success"])
            result = preview.distill_context(
                [private.id, public.id], actor="bob")
            rendered = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(private.content, rendered)
            self.assertIn(public.content, rendered)
        finally:
            preview.close_preview_channel(channel["channel_id"])

    def test_version_diff_and_rollback_require_parent_memory_access(self):
        private = self._private("alice original private text")
        evolved = self.mf.evolve_memory(
            private.id, content="alice updated private text", actor="alice")
        self.assertTrue(evolved["success"])
        version = self.mf.list_versions(private.id, actor="alice")[0]
        self.assertIsNone(self.mf.get_version(version["version_id"], actor="bob"))
        self.assertEqual(self.mf.list_versions(private.id, actor="bob"), [])
        self.assertIn("error", self.mf.memory_diff(
            version["version_id"], version["version_id"], actor="bob"))
        self.assertFalse(self.mf.rollback_to_version(
            version["version_id"], actor="bob")["success"])

    def test_evolution_history_and_stats_are_actor_scoped(self):
        private = self._private()
        public = self._public()
        self.mf.evolve_memory(private.id, content="alice changed", actor="alice")
        self.mf.evolve_memory(public.id, content="bob changed", actor="bob")
        self.assertEqual(self.mf.list_evolutions(private.id, actor="bob"), [])
        self.assertEqual(self.mf.evolution_stats(actor="bob")["total_evolutions"], 1)
        self.assertEqual(self.mf.evolution_stats(actor="alice")["total_evolutions"], 2)

    def test_scoped_compression_never_hydrates_invisible_memories(self):
        for content in ("alice private clustering alpha",
                        "alice private clustering beta",
                        "alice private clustering gamma"):
            self._private(content)
        result = self.mf.compress_memories(
            threshold=0.1, min_cluster_size=2, actor="bob")
        self.assertEqual(result["compressed_count"], 0)
        self.assertEqual(result["clusters"], [])
        self.assertEqual(self.mf.list_compressions(actor="bob"), [])
        self.assertEqual(self.mf.stats()["total"], 3)

    def test_compression_summary_inherits_private_and_owner(self):
        public = self.mf.add("alice public clustering note",
                             privacy=PrivacyLevel.PUBLIC, source_agent="alice")
        private = self._private("alice secret clustering note")
        result = self.mf._get_compressor().compress_group(
            [public.id, private.id], actor="alice")
        self.assertIsNotNone(result)
        cluster = self.mf.list_compressions(actor="alice")[0]
        summary = self.mf.get(cluster["summary_id"], actor="alice")
        self.assertEqual(summary.privacy, PrivacyLevel.PRIVATE)
        self.assertEqual(summary.source_agent, "alice")
        self.assertIn("secret clustering", summary.content)
        self.assertIsNone(self.mf.get(
            cluster["summary_id"], actor="bob", session_id="shared"))
        self.assertEqual(self.mf.list_compressions(
            actor="bob", session_id="shared"), [])
        self.assertFalse(any(c.memory_id == summary.id for c in
                             self.mf.search("secret clustering", agent_id="bob",
                                            session_id="shared").chunks))

    def test_compression_excludes_strict_and_cross_owner_groups(self):
        strict = self.mf.add("alice strict clustering secret",
                             privacy=PrivacyLevel.STRICT, source_agent="alice")
        own = [self.mf.add(f"alice internal clustering {i}",
                           privacy=PrivacyLevel.INTERNAL,
                           source_agent="alice").id for i in range(2)]
        compressor = self.mf._get_compressor()
        result = compressor.compress_group(own + [strict.id], actor="alice")
        self.assertIsNotNone(result)
        self.assertNotIn("strict clustering secret", result["summary"])
        strict_stored = self.mf._storage.get_memory(strict.id)
        self.assertFalse((strict_stored.metadata or {}).get("compressed_into"))
        other = self.mf.add("bob public clustering note",
                            privacy=PrivacyLevel.PUBLIC, source_agent="bob")
        self.assertIsNone(compressor.compress_group(
            own + [other.id], actor="alice"))

    def test_legacy_summary_cannot_bypass_source_ownership_via_session(self):
        source = self._private("legacy private source secret")
        summary = self.mf._storage.add_memory(
            "legacy summary contains private source secret",
            privacy=PrivacyLevel.INTERNAL, source_agent="alice",
            source_session="shared",
            metadata={"is_compression_summary": True,
                      "cluster_id": "legacy-cluster"})
        conn = self.mf._storage._get_conn()
        compressor = self.mf._get_compressor()
        compressor._ensure_table(conn)
        conn.execute(
            "INSERT INTO compressions "
            "(cluster_id, summary_id, source_ids, created_at) VALUES (?, ?, ?, ?)",
            ("legacy-cluster", summary.id, json.dumps([source.id]),
             "2026-01-01T00:00:00+00:00"))
        conn.commit()
        self.assertIsNone(self.mf.get(
            summary.id, actor="bob", session_id="shared"))
        self.assertEqual(self.mf.list_compressions(
            actor="bob", session_id="shared"), [])
        self.assertFalse(any(c.memory_id == summary.id for c in
                             self.mf.search("legacy summary", agent_id="bob",
                                            session_id="shared").chunks))
        self.assertFalse(any(e.id == summary.id for e in self.mf.valid_at(
            actor="bob", session_id="shared")))
        self.assertEqual(len(self.mf.list_compressions(
            actor="alice", session_id="shared")), 1)

    def test_mcp_compression_requires_and_forwards_actor(self):
        from mindforge.mcp.server import h_memory_compress, _handle_tools_call
        self.assertFalse(h_memory_compress(self.mf, {})["ok"])
        facade = Mock()
        facade.compress_memories.return_value = {
            "compressed_count": 0, "clusters": [], "skipped_strict": 0}
        request = {"params": {"name": "memory_compress", "arguments": {
            "actor": "bob", "session_id": "s1", "dry_run": True}}}
        envelope = _handle_tools_call(facade, request, actor="alice")
        self.assertFalse(envelope.get("isError", False))
        facade.compress_memories.assert_called_once_with(
            dry_run=True, actor="alice", session_id="s1")

    def test_rest_compression_forwards_trusted_actor_and_session(self):
        from mindforge.api.server import MindForgeAPIHandler
        facade = Mock()
        expected = {"compressed_count": 0, "clusters": [], "skipped_strict": 0}
        facade.compress_memories.return_value = expected
        handler = object.__new__(MindForgeAPIHandler)
        handler.mindforge = facade
        handler.path = "/api/compress"
        handler.headers = {"X-Agent-Id": "alice"}
        handler._check_rate_limit = Mock(return_value=True)
        handler._check_auth = Mock(return_value=True)
        handler._read_body = Mock(return_value={
            "threshold": 0.4, "min_cluster_size": 2,
            "dry_run": True, "session_id": "s1"})
        handler._send_json = Mock()
        with patch.dict("os.environ", {
                "MINDFORGE_API_KEY": "test-gateway-secret",
                "MINDFORGE_TRUST_AGENT_HEADER": "1"}):
            handler.do_POST()
        facade.compress_memories.assert_called_once_with(
            threshold=0.4, dry_run=True, categories=None,
            min_cluster_size=2, actor="alice", session_id="s1")
        handler._send_json.assert_called_once_with(expected)

    def test_outcome_mutation_and_stats_are_actor_scoped(self):
        private = self._private()
        public = self._public()
        self.mf.learn_from_outcome(private.id, outcome="success", actor="alice")
        self.mf.learn_from_outcome(public.id, outcome="failure", actor="bob")
        denied = self.mf.learn_from_outcome(private.id, outcome="failure", actor="bob")
        self.assertFalse(denied["success"])
        self.assertEqual(self.mf.outcome_stats(actor="alice"),
                         {"total_marked": 2,
                          "distribution": {"success": 1, "failure": 1},
                          "success_rate": 0.5})
        self.assertEqual(self.mf.outcome_stats(actor="bob")["distribution"],
                         {"failure": 1})

    def test_forget_explanation_requires_memory_access(self):
        private = self._private()
        denied = self.mf.forget_explain(private.id, actor="bob")
        self.assertFalse(denied["success"])
        self.assertNotIn(private.content, json.dumps(denied, ensure_ascii=False))
        self.assertTrue(self.mf.forget_explain(private.id, actor="alice")["success"])

    def test_follow_up_creation_listing_and_resolution_are_scoped(self):
        private = self._private()
        denied_create = self.mf.follow_up_create(private.id, actor="bob")
        self.assertFalse(denied_create["success"])
        created = self.mf.follow_up_create(
            private.id, due_at=time.time() - 60, note="alice follow up",
            actor="alice")
        self.assertTrue(created["success"])
        self.assertEqual(self.mf.follow_up_due(actor="bob"), [])
        self.assertEqual(self.mf.follow_up_list(actor="bob"), [])
        self.assertFalse(self.mf.follow_up_resolve(
            created["follow_up_id"], actor="bob")["success"])
        self.assertEqual(len(self.mf.follow_up_due(actor="alice")), 1)
        self.assertTrue(self.mf.follow_up_resolve(
            created["follow_up_id"], actor="alice")["success"])

    def test_analytics_and_enhanced_search_omit_private_previews(self):
        self._private("alice confidential analytics marker")
        self._public("bob public analytics marker")
        results = [
            self.mf.memory_importance("alice", actor="bob"),
            self.mf.memory_context("alice", "marker", actor="bob"),
            self.mf.memory_reflection("alice", actor="bob"),
            self.mf.memory_reinforce("alice", actor="bob"),
        ]
        for result in results:
            self.assertNotIn("alice confidential analytics marker",
                             json.dumps(result, ensure_ascii=False))
        search = self.mf.search_enhanced("marker", actor="bob", rerank=False)
        self.assertNotIn("alice confidential analytics marker",
                         json.dumps(search, ensure_ascii=False))

    def test_bulk_derivation_ignores_private_memories(self):
        self._private("alice confidential derivation marker")
        skills = self.mf.extract_skills(actor="bob")
        self.assertEqual(skills["memories_processed"], 0)
        self.assertNotIn("alice confidential derivation marker",
                         json.dumps(skills, ensure_ascii=False))
        conflicts = self.mf.scan_conflicts(actor="bob", apply_decay=True)
        self.assertEqual(conflicts["conflicts_found"], 0)
        self.assertEqual(conflicts["decay_applied"], 0)


    def test_experience_skills_and_cases_are_owner_scoped(self):
        from mindforge.modules.skill_extractor import SkillTemplate
        store = self.mf._skill_store
        alice = SkillTemplate(name="same-skill", description="alice only",
                              triggers=["alice-task"], confidence=0.9)
        bob = SkillTemplate(name="same-skill", description="bob only",
                            triggers=["bob-task"], confidence=0.8)
        store.save_skills([alice], actor="alice")
        store.save_skills([bob], actor="bob")
        self.assertEqual([s["description"] for s in store.list_skills(actor="alice")],
                         ["alice only"])
        self.assertEqual([s["description"] for s in store.list_skills(actor="bob")],
                         ["bob only"])
        self.assertIn("alice only", store.render_skill("same-skill", actor="alice"))
        self.assertIn("bob only", store.render_skill("same-skill", actor="bob"))
        self.assertNotIn("alice only", json.dumps(
            store.match_skills("alice-task", actor="bob")))
        self.assertFalse(store.delete_skill("same-skill", actor="bob-other"))
        alice_case = self.mf.record_experience("alice task", agent_id="alice")
        bob_case = self.mf.record_experience("bob task", agent_id="bob")
        self.assertEqual([c["id"] for c in self.mf.skill_cases(actor="alice")],
                         [alice_case["id"]])
        self.assertFalse(self.mf.skill_case_delete(bob_case["id"], actor="alice"))
        self.assertEqual(self.mf.skill_stats(actor="alice")["total_cases"], 1)
        self.assertEqual(self.mf.skill_stats(actor="bob")["total_skills"], 1)
        columns = {r[1]: r[5] for r in self.mf._storage._get_conn().execute(
            "PRAGMA table_info(experience_skills)")}
        self.assertEqual(columns["owner"], 1)
        self.assertEqual(columns["name"], 2)

    def test_skill_pack_export_and_replace_are_owner_scoped(self):
        from mindforge.modules.skill_extractor import SkillTemplate
        store = self.mf._skill_store
        store.save_skills([SkillTemplate(name="alice-skill", description="alice")],
                          actor="alice")
        store.save_skills([SkillTemplate(name="bob-skill", description="bob")],
                          actor="bob")
        self.mf.record_experience("alice case", content="alice case secret",
                                  agent_id="alice")
        exported = self.mf.skill_pack_export(actor="alice")
        self.assertEqual([s["name"] for s in exported["pack"]["skills"]],
                         ["alice-skill"])
        self.assertEqual(exported["case_count"], 1)
        self.assertNotIn("bob-skill", json.dumps(exported))
        replacement = {"format": "mindforge-skill-pack", "format_version": 1,
                       "skills": [{"name": "new-skill", "description": "new"}]}
        self.assertTrue(self.mf.skill_pack_import(
            replacement, mode="replace", actor="alice")["success"])
        self.assertEqual(self.mf.skill_list(actor="alice")[0]["name"], "new-skill")
        self.assertEqual(self.mf.skill_list(actor="bob")[0]["name"], "bob-skill")

    def test_graph_queries_and_timeline_are_actor_scoped(self):
        private = self._private("alice graph secret")
        public = self._public("bob graph public")
        self.mf.extract_graph(memory_id=private.id, actor="alice")
        self.mf.extract_graph(memory_id=public.id, actor="bob")
        self.assertNotIn("secret", json.dumps(self.mf.graph_stats(actor="bob")))
        self.assertNotIn("secret", json.dumps(self.mf.export_graph(actor="bob")))
        self.assertEqual(self.mf.timeline_visual(actor="alice")["total_memories"], 2)
        self.assertEqual(self.mf.timeline_visual(actor="bob")["total_memories"], 1)

    def test_trashed_memory_mutations_require_privacy_access(self):
        private = self._private("alice trash secret")
        self.assertTrue(self.mf.delete(private.id, actor="alice"))
        self.assertFalse(self.mf.restore(private.id, actor="bob"))
        self.assertFalse(self.mf.delete(private.id, actor="bob", hard_delete=True))
        self.assertTrue(self.mf._storage.is_in_trash(private.id))
        self.assertTrue(self.mf.restore(private.id, actor="alice"))
        self.assertFalse(self.mf.star(private.id, actor="bob"))
        self.assertFalse(self.mf.unstar(private.id, actor="bob"))

    def test_merge_requires_access_and_preserves_strongest_privacy(self):
        source = self._private("alice private source")
        target = self.mf.add("alice public target", privacy=PrivacyLevel.PUBLIC,
                             source_agent="alice")
        self.assertIsNone(self.mf.merge_memories(source.id, target.id, actor="bob"))
        merged = self.mf.merge_memories(source.id, target.id, actor="alice")
        self.assertIsNotNone(merged)
        self.assertEqual(merged.privacy, PrivacyLevel.PRIVATE)
        self.assertIn(source.content, merged.content)

    def test_space_share_checks_source_memory_ownership(self):
        source = self.mf.add("bob internal secret", privacy=PrivacyLevel.INTERNAL,
                             source_agent="bob")
        self.mf.multi_agent.create_space("alice-space", "alice")
        self.mf.multi_agent.add_member("alice-space", "alice", role="owner",
                                       actor="alice")
        denied = self.mf.multi_agent.share_memory("alice-space", source.id, "alice")
        self.assertFalse(denied["success"])
        own = self.mf.add("alice internal note", privacy=PrivacyLevel.INTERNAL,
                          source_agent="alice")
        self.assertTrue(self.mf.multi_agent.share_memory(
            "alice-space", own.id, "alice")["success"])

    def test_mcp_graph_lineage_and_space_identity_cannot_be_spoofed(self):
        from mindforge.mcp.server import (
            _handle_tools_call, h_graph_stats, h_memory_lineage)
        private = self._private()
        self.mf.extract_graph(memory_id=private.id, actor="alice")
        self.assertEqual(h_graph_stats(self.mf, {"actor": "bob"})["stats"]
                         ["total_relations"], 0)
        self.assertFalse(h_memory_lineage(
            self.mf, {"memory_id": private.id, "actor": "bob"})["ok"])
        facade = Mock()
        request = {"params": {"name": "space_share", "arguments": {
            "space": "s", "memory_id": "m", "actor": "bob"}}}
        _handle_tools_call(facade, request, actor="alice")
        facade.multi_agent.share_memory.assert_called_once_with(
            space_ref="s", memory_id="m", actor="alice")

    def test_mcp_global_gdpr_actions_require_trusted_local(self):
        from mindforge.mcp.server import h_gdpr_erase, h_gdpr_report
        self.assertFalse(h_gdpr_erase(
            self.mf, {"confirm": True, "actor": "alice"})["ok"])
        self.assertFalse(h_gdpr_report(self.mf, {"actor": "alice"})["ok"])
        self.assertTrue(self.mf._storage.is_in_trash("missing") is False)

    def test_conflict_reconcile_requires_write_permission(self):
        from mindforge.mcp.server import h_conflict_reconcile
        older = self.mf.add("预算上限是100万", privacy=PrivacyLevel.PRIVATE,
                            source_agent="alice", importance="HIGH")
        newer = self.mf.add("预算上限是200万", privacy=PrivacyLevel.PRIVATE,
                            source_agent="alice", importance="LOW")
        self.mf.privacy_engine.grant_access(
            older.id, "bob", granted_by="alice", access_level="read")
        self.mf.privacy_engine.grant_access(
            newer.id, "bob", granted_by="alice", access_level="read")
        denied = h_conflict_reconcile(self.mf, {
            "memory_ids": [older.id, newer.id], "actor": "bob"})
        self.assertEqual(denied["reconciled"], [])
        self.assertEqual(self.mf._storage.get_memory(older.id).valid_to, 0)
        self.assertEqual(self.mf._storage.get_memory(newer.id).valid_to, 0)
        self.assertFalse(h_conflict_reconcile(self.mf, {
            "memory_ids": [older.id, newer.id]})["ok"])
        allowed = h_conflict_reconcile(self.mf, {
            "memory_ids": [older.id, newer.id], "actor": "alice"})
        self.assertEqual(len(allowed["reconciled"]), 1)

    def test_conflict_decay_cannot_mutate_read_only_memories(self):
        older = self._private("服务启用", agent="alice")
        newer = self._private("服务禁用", agent="alice")
        self.mf.privacy_engine.grant_access(
            older.id, "bob", granted_by="alice", access_level="read")
        self.mf.privacy_engine.grant_access(
            newer.id, "bob", granted_by="alice", access_level="read")
        before = self.mf._storage.get_memory(older.id)
        result = self.mf.scan_conflicts(actor="bob", apply_decay=True)
        self.assertGreaterEqual(result["conflicts_found"], 1)
        self.assertEqual(result["decay_applied"], 0)
        after = self.mf._storage.get_memory(older.id)
        self.assertEqual(after.importance, before.importance)
        self.assertEqual(after.tags, before.tags)
        self.assertEqual(self.mf.scan_conflicts(
            actor="alice", apply_decay=True)["decay_applied"], 1)

    def test_mcp_stats_timeline_and_emotion_only_aggregate_visible_memories(self):
        from mindforge.mcp.server import (
            h_agent_emotion, h_memory_stats, h_timeline_viz)
        private = self._private("alice private success marker")
        private.tags = ["private-unique-theme"]
        self.mf._storage._get_conn().execute(
            "UPDATE memories SET tags = ? WHERE id = ?",
            (json.dumps(private.tags), private.id))
        self.mf._storage._get_conn().commit()
        strict = self.mf.add("alice strict failure marker",
                             privacy=PrivacyLevel.STRICT, source_agent="alice")
        public = self.mf.add("bob public calm marker", privacy=PrivacyLevel.PUBLIC,
                             source_agent="bob", tags=["public-theme"])
        stats = h_memory_stats(self.mf, {"actor": "bob"})
        self.assertEqual(stats["total"], 1)
        self.assertNotIn("private-unique-theme", json.dumps(stats))
        timeline = h_timeline_viz(self.mf, {"actor": "bob"})
        self.assertEqual(timeline["total_memories"], 1)
        self.assertNotIn("private-unique-theme", json.dumps(timeline))
        emotion = h_agent_emotion(self.mf, {
            "agent_id": "alice", "actor": "alice"})["result"]
        self.assertEqual(emotion["total_memories"], 1)
        self.assertNotIn(strict.content, json.dumps(emotion))
        self.assertEqual(self.mf.agent_emotion("alice")["total_memories"], 2)
        self.assertIsNotNone(self.mf.get(public.id, actor="bob"))

    def test_mcp_timeline_and_emotion_forward_server_bound_identity(self):
        from mindforge.mcp.server import _handle_tools_call
        facade = Mock()
        facade.timeline_visual.return_value = {}
        facade.agent_emotion.return_value = {}
        for name, arguments in (
                ("timeline_viz", {"actor": "mallory"}),
                ("agent_emotion", {"agent_id": "alice", "actor": "mallory"})):
            envelope = _handle_tools_call(facade, {"params": {
                "name": name, "arguments": arguments}}, actor="bob")
            self.assertFalse(envelope.get("isError", False))
        self.assertEqual(facade.timeline_visual.call_args.kwargs["actor"], "bob")
        self.assertEqual(facade.agent_emotion.call_args.args[0], "alice")
        self.assertEqual(facade.agent_emotion.call_args.kwargs["actor"], "bob")

    def test_rest_skill_graph_and_timeline_routes_forward_actor(self):
        from mindforge.api.server import MindForgeAPIHandler
        facade = Mock()
        facade.skill_list.return_value = []
        facade.graph_stats.return_value = {"total_entities": 0}
        facade.timeline_visual.return_value = {"total_memories": 0}
        handler = object.__new__(MindForgeAPIHandler)
        handler.mindforge = facade
        handler.headers = {"X-Agent-Id": "alice"}
        handler._check_auth = Mock(return_value=True)
        handler._check_rate_limit = Mock(return_value=True)
        handler._send_json = Mock()
        with patch.dict("os.environ", {
                "MINDFORGE_API_KEY": "test-gateway-secret",
                "MINDFORGE_TRUST_AGENT_HEADER": "1"}):
            for path in ("/api/skills", "/api/graph/stats", "/api/timeline"):
                handler.path = path
                handler.do_GET()
        self.assertEqual(facade.skill_list.call_args.kwargs["actor"], "alice")
        self.assertEqual(facade.graph_stats.call_args.kwargs["actor"], "alice")
        self.assertEqual(facade.timeline_visual.call_args.kwargs["actor"], "alice")


if __name__ == "__main__":
    unittest.main()
