# -*- coding: utf-8 -*-
"""v6.9.28 O11：storage.py 物理拆分一致性快照与结构约束测试。

快照在拆分前从单体 storage.py（含本 Wave R3 改动）通过 inspect 真实采集，
拆分后要求方法集合与签名 100% 一致、模块级可导入符号不减少、源码锚点可用。
"""

import inspect
import unittest
from pathlib import Path

import mindforge.core.storage as storage_mod
from mindforge.core import version as version_mod
from mindforge.core.storage import StorageEngine

_REPO_ROOT = Path(storage_mod.__file__).resolve().parents[2]

_EXPECTED_METHOD_SIGS = {'__init__': "(self, db_path: str = './data/memory.db', encryption: "
             'Optional[mindforge.core.encryption.EncryptionEngine] = None, encrypted: bool = True, '
             'encrypt_derived: bool = False)',
 '_add_audit': '(self, action: str, memory_id: str, actor: str, session_id: str, privacy_level: '
               'str, details: Optional[dict] = None, commit: bool = True)',
 '_apply_migration_batch': '(self, scripts: List[Dict[str, Any]], direction: str, target_version: '
                           'int) -> Dict[str, Any]',
 '_archived_crypto_columns_available': '(self) -> bool',
 '_archived_memory_columns': 'staticmethod: (conn: sqlite3.Connection) -> set',
 '_blind_entry_iter': '(self, conn, q_hashes: List[str], category: Optional[str], layer: '
                      'Optional[mindforge.core.types.MemoryLayer], candidate_limit: int, '
                      'safe_offset: int, scanned_holder: Dict[str, int], fallback)',
 '_blind_extract_tokens': 'staticmethod: (text: str, max_tokens: int = 256) -> List[str]',
 '_blind_hmac_hexes': '(self, tokens: List[str]) -> List[str]',
 '_blind_index_enabled': 'staticmethod: () -> bool',
 '_blind_index_is_ready': '(self, conn) -> bool',
 '_blind_index_remove_tx': '(self, conn, memory_ids: List[str]) -> None',
 '_blind_index_sync_tx': '(self, conn, items: List[Tuple[str, str]]) -> None',
 '_blind_mark_stale': '(self, conn) -> None',
 '_calculate_similarity': '(self, text1: str, text2: str) -> float',
 '_close_conns': '(self)',
 '_cosine_similarity_batch_fallback': 'staticmethod: (query_vec: List[float], candidates: '
                                      'List[Tuple[str, List[float]]], top_k: int = 20) -> '
                                      'List[Tuple[str, float]]',
 '_count_sealed_embeddings': '(self) -> int',
 '_decrypt_text_field': "(self, value: Any, engine: Optional[ForwardRef('EncryptionEngine')] = "
                        'None) -> Any',
 '_delete_embedding': '(self, memory_id: str)',
 '_delete_memory_cascade': '(self, conn: sqlite3.Connection, memory_id: str)',
 '_deserialize_vector_fallback': 'staticmethod: (blob: bytes, expected_dim: int) -> '
                                 'Optional[List[float]]',
 '_discover_migration_scripts': 'classmethod: (cls) -> List[Dict[str, Any]]',
 '_downgrade_enum': 'staticmethod: (value: Any, enum_cls: type, default: Any) -> Any',
 '_downgrade_enum_slow': 'staticmethod: (value: Any, enum_cls: type, default: Any) -> Any',
 '_encrypt_text_field': "(self, value: Any, engine: Optional[ForwardRef('EncryptionEngine')] = "
                        'None) -> str',
 '_ensure_snapshots_table': '(self)',
 '_execute_sql_resource': "(self, conn: sqlite3.Connection, filename: str, direction: str = 'up') "
                          '-> None',
 '_flush_access': '(self, memory_id: str, now: Optional[float] = None) -> None',
 '_flush_access_locked': '(self, memory_id: str, now: float) -> None',
 '_flush_all_access': '(self) -> None',
 '_get_all_embeddings': '(self, limit: int = 100000) -> list',
 '_get_conn': '(self) -> sqlite3.Connection',
 '_get_encrypt_derived_meta': '(self) -> bool',
 '_init_db': '(self)',
 '_maybe_prune_access_locked': '(self, now: float) -> None',
 '_migration_text': 'classmethod: (cls, filename: str) -> str',
 '_online_backup_to': '(self, dest_path: pathlib.Path) -> pathlib.Path',
 '_plaintext_for_index': '(self, entry: mindforge.core.storage.MemoryEntry) -> str',
 '_purge_graph_relations': '(self, conn: sqlite3.Connection, memory_ids: List[str]) -> int',
 '_row_to_character': '(self, row) -> mindforge.core.types.DramaCharacter',
 '_row_to_drama': '(self, row) -> mindforge.core.types.DramaSeries',
 '_row_to_entry': '(self, row: sqlite3.Row) -> mindforge.core.storage.MemoryEntry',
 '_row_to_line': '(self, row) -> mindforge.core.types.DramaLine',
 '_row_to_scene': '(self, row) -> mindforge.core.types.DramaScene',
 '_safe_json_loads': 'staticmethod: (data: Optional[str], default: Any = None) -> Any',
 '_sanitize_metadata': 'staticmethod: (metadata: Optional[Dict[str, Any]], max_depth: int = 5, '
                       'max_string_len: int = 2000) -> Dict[str, Any]',
 '_sanitize_tags': 'staticmethod: (tags: Optional[List[Any]], max_tag_len: int = 64, max_tags: int '
                   '= 64) -> List[str]',
 '_schema_version': '(self) -> int',
 '_score_to_grade': '(self, score: float) -> str',
 '_score_vector_chunk': '(self, vec, chunk, engine, heap, pool)',
 '_seal_blob': '(self, raw: bytes) -> bytes',
 '_set_encrypt_derived_meta': '(self, enabled: bool) -> None',
 '_set_encryption': '(self, engine: Optional[mindforge.core.encryption.EncryptionEngine]) -> None',
 '_split_sql_statements': 'staticmethod: (sql: str) -> List[str]',
 '_store_embedding': '(self, memory_id: str, text_content: str, commit: bool = True)',
 '_strip_control': 'staticmethod: (text: Optional[str]) -> str',
 '_sync_fts': "(self, conn: sqlite3.Connection, entry_id: str, content: str = '', category: str = "
              "'', tags: Any = None, mode: str = 'insert', old_fts_row: Optional[Any] = None) -> "
              'None',
 '_unseal_blob': '(self, blob)',
 '_update_access': '(self, entry: mindforge.core.storage.MemoryEntry, actor: str, session_id: str, '
                   '_batch: bool = False)',
 '_validate_float': 'staticmethod: (value: float, name: str, min_val: float = 0.0, max_val: float '
                    '= 100.0) -> float',
 '_validate_int': 'staticmethod: (value: int, name: str, min_val: int = 0, max_val: int = 100000) '
                  '-> int',
 '_validate_str': 'staticmethod: (value: str, name: str, max_len: int = 1000) -> str',
 'adapt_retrieval_params': '(self, base_limit: int = 20) -> Dict[str, Any]',
 'add_character': "(self, drama_id: str, name: str, role: str = 'supporting', actor: str = '', "
                  "description: str = '', personality: str = '', avatar_url: str = '', tags: "
                  'Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = None) -> '
                  'mindforge.core.types.DramaCharacter',
 'add_drama': '(self, title: str, genre: mindforge.core.types.DramaGenre = <DramaGenre.OTHER: '
              "'other'>, total_episodes: int = 0, status: mindforge.core.types.DramaStatus = "
              "<DramaStatus.PLANNED: 'planned'>, platform: str = '', rating: float = 0.0, "
              "description: str = '', tags: Optional[List[str]] = None, cover_url: str = '', "
              'metadata: Optional[Dict[str, Any]] = None, current_episode: Optional[int] = None) '
              '-> mindforge.core.types.DramaSeries',
 'add_line': "(self, drama_id: str, line_text: str, scene_id: str = '', character_id: str = '', "
             "character_name: str = '', context: str = '', episode: int = 0, timestamp: str = '', "
             'is_classic: bool = False, tags: Optional[List[str]] = None, metadata: '
             'Optional[Dict[str, Any]] = None) -> mindforge.core.types.DramaLine',
 'add_memory': "(self, content: str, category: str = 'general', tags: Optional[List[str]] = None, "
               "privacy: mindforge.core.types.PrivacyLevel = <PrivacyLevel.INTERNAL: 'INTERNAL'>, "
               "importance: mindforge.core.types.Importance = <Importance.MEDIUM: 'MEDIUM'>, "
               "memory_type: mindforge.core.types.MemoryType = <MemoryType.TEXT: 'text'>, layer: "
               "mindforge.core.types.MemoryLayer = <MemoryLayer.SHORT_TERM: 'short_term'>, "
               "source_session: str = '', source_agent: str = '', starred: bool = False, pinned: "
               'bool = False, expires_at: float = 0.0, valid_from: float = 0.0, valid_to: float = '
               '0.0, metadata: Optional[Dict[str, Any]] = None, created_at: Optional[float] = None) '
               "-> mindforge.core.storage.MemoryEntry",
 'add_note': "(self, memory_id: str, content: str, author: str = '', tags: Optional[List[str]] = "
             'None) -> Dict[str, Any]',
 'add_scene': '(self, drama_id: str, episode: int, scene_number: int, title: str, content: str = '
              "'', location: str = '', time_of_day: str = '', tags: Optional[List[str]] = None, "
              'metadata: Optional[Dict[str, Any]] = None) -> mindforge.core.types.DramaScene',
 'add_tags_by_category': "(self, category: str, tags: List[str], actor: str = '', session_id: str "
                         "= '') -> int",
 'add_tags_to_ids': "(self, memory_ids: List[str], tags: List[str], actor: str = '', session_id: "
                    "str = '') -> int",
 'add_template': "(self, name: str, content_template: str, category: str = 'general', tags: "
                 "Optional[List[str]] = None, importance: str = 'MEDIUM', layer: str = "
                 "'short_term', description: str = '') -> Dict[str, Any]",
 'adjust_importance': "(self, entry_id: str, delta: float, actor: str = '', session_id: str = '') "
                      '-> bool',
 'agent_diff_memories': '(self, agent_id: str, days_a: int = 7, days_b: int = 1) -> Dict[str, Any]',
 'agent_emotion': "(self, agent_id: str, days: int = 30, actor: str = '', session_id: str = '', "
                  'authorizer=None) -> Dict[str, Any]',
 'agent_forget': "(self, entry_id: str, reason: str = '', actor: str = '', session_id: str = '') "
                 '-> bool',
 'agent_heatmap': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'agent_influence_map': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'agent_insight': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'agent_knowledge_domains': '(self, agent_id: str, top_n: int = 10) -> Dict[str, Any]',
 'agent_memory_deduplicate': '(self, agent_id: str, similarity_threshold: float = 0.85, dry_run: '
                             'bool = False) -> Dict[str, Any]',
 'agent_memory_health_check': '(self, agent_id: str) -> Dict[str, Any]',
 'agent_memory_importance_recalibrate': '(self, agent_id: str, dry_run: bool = False) -> Dict[str, '
                                        'Any]',
 'agent_memory_reinforce': '(self, agent_id: str, min_access_count: int = 3, boost_importance: '
                           'bool = True, dry_run: bool = False) -> Dict[str, Any]',
 'agent_memory_snapshot': "(self, agent_id: str, label: str = '') -> Dict[str, Any]",
 'agent_pin': "(self, entry_id: str, importance: Optional[str] = None, actor: str = '', "
              "session_id: str = '') -> bool",
 'agent_profile': '(self, agent_id: str) -> Dict[str, Any]',
 'agent_purge': "(self, agent_id: str, actor: str = 'system', session_id: str = '', dry_run: bool "
                '= True) -> Dict[str, Any]',
 'agent_sentiment': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'agent_shared_memories': '(self, from_agent: str, to_agent: str, categories: Optional[List[str]] '
                          '= None, max_count: int = 50, dry_run: bool = False) -> Dict[str, Any]',
 'agent_stats': '(self, agent_id: Optional[str] = None) -> Dict[str, Any]',
 'agent_timeline': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'analyze_similarity': '(self, memory_id: str, limit: int = 10, min_similarity: float = 0.3) -> '
                       'List[Dict[str, Any]]',
 'append_tags': "(self, entry_id: str, tags: List[str], actor: str = '', session_id: str = '') -> "
                'bool',
 'archive_memories_by_ids': "(self, memory_ids: List[str], reason: str = 'decayed', actor: str = "
                            "'system') -> int",
 'auto_archive': "(self, max_age_hours: int = 24, layer: str = 'sensory', actor: str = 'system') "
                 '-> Dict[str, Any]',
 'auto_layer_consolidate': '(self, dry_run: bool = False) -> Dict[str, Any]',
 'backup': '(self, backup_dir: str) -> pathlib.Path',
 'batch_add': '(self, entries: List[Dict[str, Any]], chunk_size: Optional[int] = None) -> int',
 'batch_add_tags': "(self, entry_ids: List[str], tags: List[str], actor: str = '', session_id: str "
                   "= '') -> int",
 'batch_delete': '(self, category: Optional[str] = None, layer: '
                 'Optional[mindforge.core.types.MemoryLayer] = None, starred: Optional[bool] = '
                 'None, created_after: Optional[float] = None, created_before: Optional[float] = '
                 "None, hard_delete: bool = False, actor: str = '', session_id: str = '') -> int",
 'batch_delete_by_category': "(self, category: str, actor: str = '', session_id: str = '', "
                             'permanent: bool = False) -> int',
 'batch_delete_by_tag': "(self, tag: str, actor: str = '', session_id: str = '', permanent: bool = "
                        'False) -> int',
 'batch_get_memories': "(self, memory_ids: List[str], actor: str = '', session_id: str = '') -> "
                       'List[mindforge.core.storage.MemoryEntry]',
 'batch_quality_score': '(self, category: Optional[str] = None, limit: int = 100) -> Dict[str, '
                        'Any]',
 'batch_remove_tags': "(self, entry_ids: List[str], tags: List[str], actor: str = '', session_id: "
                      "str = '') -> int",
 'batch_update': '(self, memory_ids: Optional[List[str]] = None, category: Optional[str] = None, '
                 'tags: Optional[List[str]] = None, importance: Optional[str] = None, layer: '
                 "Optional[str] = None, starred: Optional[bool] = None, actor: str = '', "
                 "session_id: str = '') -> Dict[str, Any]",
 'boost_forgetting': "(self, entry_id: str, amount: float = 1.0, actor: str = '', session_id: str "
                     "= '') -> bool",
 'bulk_update_by_filter': '(self, category: Optional[str] = None, tag: Optional[str] = None, '
                          "updates: Optional[Dict[str, Any]] = None, actor: str = '', session_id: "
                          "str = '') -> int",
 'bulk_update_memory_fields': '(self, updates: List[Dict[str, Any]], fields: List[str]) -> int',
 'char_interaction': '(self, drama_id: str, top_k: int = 15) -> Dict[str, Any]',
 'char_relationship': '(self, drama_id: str, char1_id: str, char2_id: str) -> Dict[str, Any]',
 'character_arc': '(self, drama_id: str, character_id: str) -> Dict[str, Any]',
 'character_growth': '(self, drama_id: str, character_id: str) -> Dict[str, Any]',
 'character_network': '(self, drama_id: str) -> Dict[str, Any]',
 'character_profile': '(self, character_id: str, drama_id: Optional[str] = None) -> '
                      'Optional[Dict[str, Any]]',
 'character_ranking': "(self, drama_id: Optional[str] = None, sort_by: str = 'lines', limit: int = "
                      '20) -> List[Dict[str, Any]]',
 'check_duplicates': '(self, content: str, similarity_threshold: float = 0.85, category: '
                     'Optional[str] = None, limit: int = 5) -> List[Dict[str, Any]]',
 'check_fts_consistency': '(self, repair: bool = False) -> Dict[str, Any]',
 'check_index_consistency': '(self) -> Dict[str, Any]',
 'checkpoint': '(self)',
 'classic_lines': '(self, drama_id: Optional[str] = None, limit: int = 20) -> '
                  'List[mindforge.core.types.DramaLine]',
 'clean_agent_memories': '(self, agent_id: str, older_than_days: int = 90, max_importance: '
                         "Optional[str] = None, dry_run: bool = False, actor: str = 'system', "
                         "session_id: str = 'clean') -> Dict[str, Any]",
 'cleanup_expired': "(self, max_age_hours: int = 24, layer: str = 'sensory') -> int",
 'close': '(self)',
 'close_thread_conn': '(self) -> None',
 'compare_agents': '(self, agent_a: str, agent_b: str) -> Dict[str, Any]',
 'complete_review': '(self, schedule_id: str) -> Dict[str, Any]',
 'conflict_graph': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'copy_memory': "(self, entry_id: str, new_category: str, actor: str = '', session_id: str = '') "
                '-> bool',
 'count_memories': '(self, category: Optional[str] = None, layer: '
                   'Optional[mindforge.core.types.MemoryLayer] = None) -> int',
 'create_backup': "(self, backup_dir: str = './data/backups', auto_rotate: bool = True, "
                  'keep_count: int = 10) -> Dict[str, Any]',
 'create_review_schedule': "(self, memory_id: str, interval_days: float = 1.0, actor: str = '') -> "
                           'Dict[str, Any]',
 'decrypt_content': '(self, entry: mindforge.core.storage.MemoryEntry) -> str',
 'deduplicate': '(self, category: Optional[str] = None, similarity_threshold: float = 0.95, '
                "dry_run: bool = True, actor: str = 'system', session_id: str = '') -> dict",
 'delete_character': '(self, char_id: str) -> bool',
 'delete_drama': '(self, drama_id: str) -> bool',
 'delete_line': '(self, line_id: str) -> bool',
 'delete_memory': "(self, entry_id: str, actor: str = '', session_id: str = '', hard_delete: bool "
                  '= False) -> bool',
 'delete_note': '(self, note_id: str) -> Dict[str, Any]',
 'delete_old_backups': "(self, backup_dir: str = './data/backups', keep_count: int = 10) -> int",
 'delete_scene': '(self, scene_id: str) -> bool',
 'delete_template': '(self, template_id: str) -> Dict[str, Any]',
 'detect_conflicts': '(self, memory_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]',
 'drama_binge_score': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_binge_stats': '(self, drama_id: Optional[str] = None) -> Dict[str, Any]',
 'drama_character_dialogue': "(self, drama_id: str, character_name: str, context: str = '', "
                             "emotion: str = 'neutral', num_lines: int = 3) -> Dict[str, Any]",
 'drama_compare': '(self, drama_ids: List[str]) -> Dict[str, Any]',
 'drama_detail_stats': '(self, drama_id: str) -> Optional[Dict[str, Any]]',
 'drama_emotion_timeline': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_episode_curve': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_generate_episode': "(self, drama_id: str, episode_number: int, theme: str = '', "
                           "num_scenes: int = 3, mood: str = 'neutral') -> Dict[str, Any]",
 'drama_generate_scene': '(self, drama_id: str, scene_title: str, characters: Optional[List[str]] '
                         "= None, mood: str = 'neutral', setting: str = '') -> Dict[str, Any]",
 'drama_genre_trend': '(self, days: int = 90) -> Dict[str, Any]',
 'drama_pacing': '(self, drama_id: str, window: int = 3) -> Dict[str, Any]',
 'drama_plot_thread': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_plot_twist_suggest': '(self, drama_id: str, num_suggestions: int = 3) -> Dict[str, Any]',
 'drama_quote_map': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_recommend_v2': '(self, genre: Optional[str] = None, min_rating: float = 0.0, mode: str = '
                       "'unwatched', limit: int = 20) -> List[Dict[str, Any]]",
 'drama_screen_time': '(self, drama_id: str) -> Dict[str, Any]',
 'drama_script_export': "(self, drama_id: str, format: str = 'standard') -> Dict[str, Any]",
 'drama_stats': '(self) -> Dict[str, Any]',
 'drama_summary': '(self, drama_id: str, max_length: int = 500) -> Dict[str, Any]',
 'drama_update_progress': '(self, drama_id: str, current_episode: int, status: Optional[str] = '
                          "None, user_rating: Optional[float] = None, actor: str = 'system') -> "
                          'Dict[str, Any]',
 'embedding_engine': 'property: fget=(self)',
 'encryption': 'property: fget=(self) -> Optional[mindforge.core.encryption.EncryptionEngine] '
               'fset=(self, engine: Optional[mindforge.core.encryption.EncryptionEngine]) -> None',
 'evolution_stats': '(self) -> Dict[str, Any]',
 'evolve_memories': "(self, dry_run: bool = False, actor: str = 'system', session_id: str = "
                    "'evolve') -> Dict[str, Any]",
 'evolve_memory': '(self, memory_id: str, content: str = None, category: str = None, tags=None, '
                  "importance=None, layer=None, reason: str = '', actor: str = '', session_id: str "
                  "= '') -> Dict[str, Any]",
 'expire_memory': "(self, entry_id: str, actor: str = '', session_id: str = '') -> bool",
 'export_agent_memories': '(self, agent_id: str, output_path: str, include_audit: bool = False) -> '
                          'Dict[str, Any]',
 'export_as_excel': '(self, output_path: str, category: Optional[str] = None, layer: '
                    'Optional[mindforge.core.types.MemoryLayer] = None, starred_only: bool = '
                    'False) -> pathlib.Path',
 'export_as_markdown': '(self, output_path: str, category: Optional[str] = None, layer: '
                       'Optional[mindforge.core.types.MemoryLayer] = None, starred_only: bool = '
                       'False) -> pathlib.Path',
 'export_audit': "(self, limit: int = 1000, since: float = 0.0, actor: str = '') -> List[Dict[str, "
                 'Any]]',
 'find_similar': '(self, content: str, limit: int = 5, threshold: float = 0.3, scan_limit: int = '
                 '1000) -> List[mindforge.core.storage.MemoryEntry]',
 'flush_access': '(self) -> None',
 'forget_agent_memories': '(self, agent_id: str, min_quality_score: int = 30, older_than_days: int '
                          "= 30, dry_run: bool = False, actor: str = 'cli', session_id: str = "
                          "'forget') -> Dict[str, Any]",
 'fuzzy_search': '(self, query: str, category: Optional[str] = None, layer: '
                 'Optional[mindforge.core.types.MemoryLayer] = None, limit: int = 20, threshold: '
                 'float = 0.3, candidate_limit: Optional[int] = None, offset: int = 0) -> '
                 'List[Dict[str, Any]]',
 'gdpr_erase_all': "(self, backup: bool = True, actor: str = 'gdpr_erase', key_file: Optional[str] "
                   '= None, force: bool = False) -> Dict[str, Any]',
 'gdpr_export_all': '(self) -> Dict[str, Any]',
 'gdpr_report': '(self) -> Dict[str, Any]',
 'get_audit_log': '(self, memory_id: Optional[str] = None, actor: Optional[str] = None, limit: int '
                  '= 100) -> List[mindforge.core.storage.AuditRecord]',
 'get_cache_stats': '(self) -> Dict[str, Any]',
 'get_character': '(self, char_id: str) -> Optional[mindforge.core.types.DramaCharacter]',
 'get_config_summary': '(self) -> Dict[str, Any]',
 'get_conflict_stats': '(self) -> Dict[str, Any]',
 'get_db_version': '(self) -> int',
 'get_db_version_detail': '(self) -> Dict[str, Any]',
 'get_detailed_stats': '(self) -> Dict[str, Any]',
 'get_drama': '(self, drama_id: str) -> Optional[mindforge.core.types.DramaSeries]',
 'get_hardware_profile': '(self) -> Dict[str, Any]',
 'get_ids_by_tag': '(self, tag: str) -> List[str]',
 'get_indexable_documents': '(self, limit: int = 100000, offset: int = 0) -> Dict[str, str]',
 'get_latest_db_version': '(self) -> int',
 'get_line': '(self, line_id: str) -> Optional[mindforge.core.types.DramaLine]',
 'get_memories_by_ids': '(self, memory_ids: List[str]) -> '
                        'List[Optional[mindforge.core.storage.MemoryEntry]]',
 'get_memory': "(self, memory_id: str, actor: str = '', session_id: str = '', _batch_access: bool "
               '= False, _auto_expire: bool = True) -> '
               'Optional[mindforge.core.storage.MemoryEntry]',
 'get_memory_layers_stats': '(self) -> Dict[str, Any]',
 'get_random_memories': '(self, count: int = 1, category: Optional[str] = None, layer: '
                        'Optional[mindforge.core.types.MemoryLayer] = None, min_strength: '
                        'Optional[float] = None) -> List[mindforge.core.storage.MemoryEntry]',
 'get_review_stats': '(self) -> Dict[str, Any]',
 'get_scene': '(self, scene_id: str) -> Optional[mindforge.core.types.DramaScene]',
 'get_search_history': '(self, limit: int = 20) -> List[Dict[str, Any]]',
 'get_stats': '(self) -> dict',
 'get_version': '(self, version_id: str) -> Optional[Dict[str, Any]]',
 'health_check': '(self) -> dict',
 'highlight_text': "(self, text: str, query: str, before_tag: str = '<mark>', after_tag: str = "
                   "'</mark>') -> str",
 'import_dramas_from_json': '(self, input_path: str, skip_existing: bool = True) -> Dict[str, int]',
 'import_from_excel': '(self, input_path: str, target_category: Optional[str] = None, '
                      'target_layer: Optional[mindforge.core.types.MemoryLayer] = None) -> '
                      'Dict[str, int]',
 'is_hydration_truncated': '(self) -> bool',
 'is_in_trash': '(self, entry_id: str) -> bool',
 'layered_retrieval': '(self, query: str, limit: int = 20, min_score: float = 0.1) -> '
                      'List[mindforge.core.storage.MemoryEntry]',
 'link_memories': "(self, source_id: str, target_id: str, link_type: str = 'related', note: str = "
                  "'') -> Dict[str, Any]",
 'list_archived': '(self, layer: Optional[str] = None, category: Optional[str] = None, limit: int '
                  '= 50, offset: int = 0) -> List[Dict[str, Any]]',
 'list_backups': "(self, backup_dir: str = './data/backups') -> List[Dict[str, Any]]",
 'list_by_agent': '(self, agent_id: str, limit: int = 100, offset: int = 0) -> '
                  'List[mindforge.core.storage.MemoryEntry]',
 'list_characters': '(self, drama_id: Optional[str] = None, role: Optional[str] = None, limit: int '
                    '= 100, offset: int = 0) -> List[mindforge.core.types.DramaCharacter]',
 'list_dramas': '(self, genre: Optional[mindforge.core.types.DramaGenre] = None, status: '
                'Optional[mindforge.core.types.DramaStatus] = None, platform: Optional[str] = '
                'None, min_rating: float = 0.0, limit: int = 50, offset: int = 0, sort_by: str = '
                "'updated_at', sort_order: str = 'desc') -> List[mindforge.core.types.DramaSeries]",
 'list_due_reviews': '(self, limit: int = 20) -> List[Dict[str, Any]]',
 'list_evolutions': '(self, memory_id: str, limit: int = 50) -> List[Dict[str, Any]]',
 'list_expired': '(self, limit: int = 1000) -> List[mindforge.core.storage.MemoryEntry]',
 'list_lines': '(self, drama_id: Optional[str] = None, scene_id: Optional[str] = None, '
               'character_id: Optional[str] = None, is_classic: Optional[bool] = None, episode: '
               'Optional[int] = None, limit: int = 100, offset: int = 0) -> '
               'List[mindforge.core.types.DramaLine]',
 'list_lines_by_character': '(self, character_id: str, drama_id: Optional[str] = None, limit: int '
                            '= 500, offset: int = 0) -> List[mindforge.core.types.DramaLine]',
 'list_lines_by_scene': '(self, scene_id: str, limit: int = 500, offset: int = 0) -> '
                        'List[mindforge.core.types.DramaLine]',
 'list_links': '(self, memory_id: str) -> List[Dict[str, Any]]',
 'list_memories': '(self, category: Optional[str] = None, layer: '
                  'Optional[mindforge.core.types.MemoryLayer] = None, privacy: '
                  'Optional[mindforge.core.types.PrivacyLevel] = None, starred: Optional[bool] = '
                  'None, pinned: Optional[bool] = None, created_after: Optional[float] = None, '
                  'created_before: Optional[float] = None, limit: int = 50, offset: int = 0, '
                  "sort_by: str = 'created_at', sort_order: str = 'desc') -> "
                  'List[mindforge.core.storage.MemoryEntry]',
 'list_notes': '(self, memory_id: str, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]',
 'list_pinned': '(self, limit: int = 50) -> List[mindforge.core.storage.MemoryEntry]',
 'list_scenes': '(self, drama_id: Optional[str] = None, episode: Optional[int] = None, limit: int '
                '= 100, offset: int = 0) -> List[mindforge.core.types.DramaScene]',
 'list_templates': '(self, category: Optional[str] = None, limit: int = 50, offset: int = 0) -> '
                   'List[Dict[str, Any]]',
 'list_versions': '(self, memory_id: str, limit: int = 50) -> List[Dict[str, Any]]',
 'memory_cluster': '(self, agent_id: str, days: int = 30, max_clusters: int = 10) -> Dict[str, '
                   'Any]',
 'memory_context': '(self, agent_id: str, query: str, max_tokens: int = 4000, allowed_ids: '
                   'Optional[set] = None) -> Dict[str, Any]',
 'memory_decay': '(self, agent_id: str, days: int = 30) -> Dict[str, Any]',
 'memory_decay_weights': '(self, memory_id: str) -> Dict[str, float]',
 'memory_health_dashboard': '(self) -> Dict[str, Any]',
 'memory_importance': '(self, agent_id: str, days: int = 30, allowed_ids: Optional[set] = None) -> '
                      'Dict[str, Any]',
 'memory_lineage': '(self, memory_id: str) -> Dict[str, Any]',
 'memory_link': '(self, agent_id: str, memory_id: str, top_k: int = 10, days: int = 90) -> '
                'Dict[str, Any]',
 'memory_overlap': '(self, agent_id_a: str, agent_id_b: str, days: int = 30) -> Dict[str, Any]',
 'memory_privacy_map': '(self, memory_ids) -> Dict[str, str]',
 'memory_recall': '(self, agent_id: str, query: str, top_k: int = 10, days: int = 180) -> '
                  'Dict[str, Any]',
 'memory_reflection': '(self, agent_id: str, days: int = 30, allowed_ids: Optional[set] = None) -> '
                      'Dict[str, Any]',
 'memory_reinforce': '(self, agent_id: str, days: int = 90, limit: int = 10, allowed_ids: '
                     'Optional[set] = None) -> Dict[str, Any]',
 'memory_report': '(self) -> Dict[str, Any]',
 'merge_agent_memories': "(self, from_agent: str, to_agent: str, dedup: str = 'exact', dry_run: "
                         "bool = False, actor: str = 'cli', session_id: str = 'merge') -> "
                         'Dict[str, Any]',
 'merge_memories': "(self, source_id: str, target_id: str, actor: str = '', session_id: str = '') "
                   '-> Optional[mindforge.core.storage.MemoryEntry]',
 'merge_tags': "(self, source_tags: List[str], target_tag: str, actor: str = '', session_id: str = "
               "'') -> int",
 'migrate_down_to': '(self, target_version: int) -> Dict[str, Any]',
 'migrate_to_latest': '(self, dry_run: bool = False) -> Dict[str, Any]',
 'most_accessed': '(self, limit: int = 10, category: Optional[str] = None, layer: '
                  'Optional[mindforge.core.types.MemoryLayer] = None) -> '
                  'List[mindforge.core.storage.MemoryEntry]',
 'move_memory': "(self, entry_id: str, new_category: str, actor: str = '', session_id: str = '') "
                '-> bool',
 'pin_memory': '(self, memory_id: str) -> bool',
 'prefilter_memories': "(self, memory_ids: List[str], query: str = '') -> Dict[str, Any]",
 'privacy_report': '(self) -> Dict[str, Any]',
 'prune_audit_log': '(self, keep_days: float = 90.0, actions: Optional[List[str]] = None) -> '
                    'Dict[str, Any]',
 'purge_archived': "(self, older_than_days: int = 90, actor: str = 'system') -> int",
 'purge_expired': "(self, actor: str = '', session_id: str = '') -> int",
 'purge_trash': "(self, actor: str = 'system', session_id: str = '') -> int",
 'quality_score': '(self, memory_id: str) -> Optional[Dict[str, Any]]',
 'random_lines': '(self, drama_id: Optional[str] = None, character_id: Optional[str] = None, '
                 'is_classic: Optional[bool] = None, count: int = 1) -> '
                 'List[mindforge.core.types.DramaLine]',
 'rank_agents': "(self, by: str = 'count', limit: int = 20) -> List[Dict[str, Any]]",
 'rebuild_blind_index': '(self) -> Dict[str, Any]',
 'rebuild_embeddings': '(self, batch_size: int = 100, incremental: bool = True) -> Dict[str, Any]',
 'rebuild_fts': '(self) -> dict',
 'recently_accessed': '(self, limit: int = 10, category: Optional[str] = None, layer: '
                      'Optional[mindforge.core.types.MemoryLayer] = None) -> '
                      'List[mindforge.core.storage.MemoryEntry]',
 'reconcile_conflicts': '(self, memory_ids: Optional[List[str]] = None, auto: bool = True) -> '
                        'Dict[str, Any]',
 'record_search': '(self, query: str) -> None',
 'rekey_memories': "(self, old_engine: 'EncryptionEngine', new_engine: 'EncryptionEngine') -> int",
 'remove_tags_from_ids': "(self, memory_ids: List[str], tags: List[str], actor: str = '', "
                         "session_id: str = '') -> int",
 'rename_category': '(self, old_cat: str, new_cat: str) -> int',
 'rename_tag': '(self, old_tag: str, new_tag: str) -> int',
 'repair_orphaned_data': '(self, dry_run: bool = True) -> Dict[str, Any]',
 'resolve_conflict': "(self, conflict: Dict[str, Any], strategy: str = 'auto') -> Optional[str]",
 'restore_archived': "(self, archive_id: str, actor: str = 'system') -> Dict[str, Any]",
 'restore_backup': '(self, backup_path: str, create_backup_before: bool = True) -> Dict[str, Any]',
 'restore_memory': "(self, entry_id: str, actor: str = '', session_id: str = '') -> bool",
 'rollback_to_version': "(self, version_id: str, actor: str = '') -> Dict[str, Any]",
 'save_evolution': '(self, memory_id: str, from_version: int = 0, to_version: int = 0, '
                   "from_preview: str = '', to_preview: str = '', reason: str = '', category: str "
                   "= '', actor: str = '') -> Dict[str, Any]",
 'save_version': '(self, memory_id: str, content: str, category: str, tags, importance, actor: str '
                 "= '') -> Dict[str, Any]",
 'scene_rhythm': '(self, drama_id: str) -> Dict[str, Any]',
 'scene_tension': '(self, drama_id: str, top_k: int = 10) -> Dict[str, Any]',
 'search_agent_memories': '(self, agent_id: str, keyword: str, limit: int = 50, offset: int = 0) '
                          '-> List[Any]',
 'search_by_tag': '(self, tag: str, category: Optional[str] = None, layer: '
                  'Optional[mindforge.core.types.MemoryLayer] = None, limit: int = 50, offset: int '
                  '= 0) -> List[mindforge.core.storage.MemoryEntry]',
 'search_dramas': '(self, keyword: str, genre: Optional[str] = None, min_rating: float = 0.0, '
                  'limit: int = 50, offset: int = 0) -> List[Any]',
 'search_encrypted_fallback': '(self, query: str, category: Optional[str] = None, layer: '
                              'Optional[mindforge.core.types.MemoryLayer] = None, limit: int = 20, '
                              'threshold: float = 0.1) -> List[Dict[str, Any]]',
 'search_lines': '(self, query: str, drama_id: Optional[str] = None, is_classic_only: bool = '
                 'False, limit: int = 20) -> List[mindforge.core.types.DramaLine]',
 'search_suggestions': '(self, prefix: str, limit: int = 10, category: Optional[str] = None) -> '
                       'Dict[str, List[str]]',
 'set_ttl': "(self, memory_id: str, ttl_seconds: float, actor: str = '', session_id: str = '') -> "
            'bool',
 'summarize': "(self, category: Optional[str] = None, group_by: str = 'category') -> dict",
 'supersede': '(self, entry_id: str, content: str, category: Optional[str] = None, tags: '
              'Optional[List[str]] = None, privacy: Optional[mindforge.core.types.PrivacyLevel] = '
              'None, importance: Optional[mindforge.core.types.Importance] = None, layer: '
              'Optional[mindforge.core.types.MemoryLayer] = None, metadata: Optional[Dict[str, '
              "Any]] = None, actor: str = '', session_id: str = '', valid_from: Optional[float] = "
              'None) -> Optional[str]',
 'tag_stats': '(self, limit: int = 20) -> Dict[str, Any]',
 'timeline_view': '(self, category: Optional[str] = None, layer: '
                  'Optional[mindforge.core.types.MemoryLayer] = None, limit: int = 500) -> '
                  'Dict[str, List[mindforge.core.storage.MemoryEntry]]',
 'top_rated_dramas': '(self, genre: Optional[str] = None, min_rating: float = 0.0, limit: int = '
                     '50) -> List[mindforge.core.types.DramaSeries]',
 'transfer_agent_memories': '(self, from_agent: str, to_agent: str, category: Optional[str] = '
                            "None, actor: str = 'system', session_id: str = 'transfer') -> "
                            'Dict[str, Any]',
 'unlink_memories': '(self, link_id: str) -> bool',
 'unpin_memory': '(self, memory_id: str) -> bool',
 'update_character': '(self, char_id: str, name: Optional[str] = None, role: Optional[str] = None, '
                     'actor: Optional[str] = None, description: Optional[str] = None, personality: '
                     'Optional[str] = None, avatar_url: Optional[str] = None, tags: '
                     'Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = None) -> '
                     'bool',
 'update_drama': '(self, drama_id: str, title: Optional[str] = None, genre: '
                 'Optional[mindforge.core.types.DramaGenre] = None, total_episodes: Optional[int] '
                 '= None, current_episode: Optional[int] = None, status: '
                 'Optional[mindforge.core.types.DramaStatus] = None, platform: Optional[str] = '
                 'None, rating: Optional[float] = None, description: Optional[str] = None, tags: '
                 'Optional[List[str]] = None, cover_url: Optional[str] = None, metadata: '
                 'Optional[Dict[str, Any]] = None, mark_watched: bool = False) -> bool',
 'update_line': '(self, line_id: str, line_text: Optional[str] = None, character_name: '
                'Optional[str] = None, context: Optional[str] = None, is_classic: Optional[bool] = '
                'None, tags: Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = '
                'None) -> bool',
 'update_memory': '(self, entry_id: str, content: Optional[str] = None, category: Optional[str] = '
                  'None, tags: Optional[List[str]] = None, privacy: '
                  'Optional[mindforge.core.types.PrivacyLevel] = None, importance: '
                  'Optional[mindforge.core.types.Importance] = None, layer: '
                  'Optional[mindforge.core.types.MemoryLayer] = None, starred: Optional[bool] = '
                  'None, pinned: Optional[bool] = None, metadata: Optional[Dict[str, Any]] = None, '
                  'valid_from: Optional[float] = None, valid_to: Optional[float] = None, actor: '
                  "str = '', session_id: str = '') -> bool",
 'update_scene': '(self, scene_id: str, title: Optional[str] = None, content: Optional[str] = '
                 'None, location: Optional[str] = None, time_of_day: Optional[str] = None, tags: '
                 'Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = None) -> bool',
 'use_template': '(self, template_id: str, variables: Optional[Dict[str, str]] = None, actor: str '
                 "= '', session_id: str = '') -> Dict[str, Any]",
 'valid_at': '(self, timestamp: Optional[float] = None, category: Optional[str] = None, limit: int '
             '= 50) -> List[mindforge.core.storage.MemoryEntry]',
 'vector_search': "(self, query: str = '', top_k: int = 20, categories=None, layers=None, "
                  'query_vector: Optional[List[float]] = None, max_scan: Optional[int] = None) -> '
                  'List[Dict[str, Any]]'}

_EXPECTED_MODULE_SYMBOLS = ['Any',
 'AuditRecord',
 'Dict',
 'DramaCharacter',
 'DramaGenre',
 'DramaLine',
 'DramaScene',
 'DramaSeries',
 'DramaStatus',
 'EncryptedBlob',
 'EncryptionEngine',
 'HardwareProfiler',
 'Importance',
 'List',
 'MAX_CONTENT_LEN',
 'MemoryCache',
 'MemoryEntry',
 'MemoryLayer',
 'MemoryType',
 'Optional',
 'OrderedDict',
 'Path',
 'PrivacyLevel',
 'SecurityError',
 'StorageEngine',
 'Tuple',
 '_ACCESS_PERSIST_INTERVAL',
 '_ACCESS_STATE_PRUNE_INTERVAL',
 '_ENTRY_CACHE_TTL',
 '_ENUM_DOWNGRADE_MEMO',
 '_HAS_PSUTIL',
 '_MAGIC_DERIVED_V2',
 '_MAGIC_TEXT_V1',
 '_RateLimiter',
 '_SENTINEL_UNSET',
 '_XSS_RE',
 '_escape_like',
 '_filter_unicode_ctrl',
 '_functools',
 '_is_dangerous_component',
 '_is_network_fs',
 '_is_suspicious_windows_path',
 '_limited_fetch',
 '_rate_limiter',
 '_safe_json_loads',
 '_safe_path',
 '_sanitize_html',
 '_validate_content_len',
 '_vector_dim_mismatch_warned',
 '_with_rollback',
 '_with_write_gate',
 'base64',
 'coerce_memory_id',
 'dataclass',
 'datetime',
 'field',
 'hashlib',
 'hmac',
 'json',
 'logger',
 'logging',
 'math',
 'os',
 'psutil',
 're',
 'sqlite3',
 'tempfile',
 'threading',
 'time',
 'timezone',
 'uuid']

_MIXIN_MODULES = [
    "core", "privacy_gdpr", "crypto_agent_drama_stats", "agent_analytics",
    "maintenance", "search_vector", "memory_tools", "drama_crud",
    "analytics_graph", "analytics_extra", "conflict_advanced",
]


def _current_method_sigs():
    out = {}
    # 遍历 StorageEngine 自身与各 mixin 的 __dict__（排除 object 基类内建方法）
    for klass in StorageEngine.__mro__:
        if klass is object:
            continue
        for name, val in vars(klass).items():
            if name in out:
                continue
            if isinstance(val, staticmethod):
                out[name] = "staticmethod: " + str(inspect.signature(val.__func__))
            elif isinstance(val, classmethod):
                out[name] = "classmethod: " + str(inspect.signature(val.__func__))
            elif isinstance(val, property):
                s = "property: fget=" + str(inspect.signature(val.fget))
                if val.fset is not None:
                    s += " fset=" + str(inspect.signature(val.fset))
                out[name] = s
            elif inspect.isfunction(val):
                out[name] = str(inspect.signature(getattr(StorageEngine, name)))
    # Python 3.13 on Windows 的 pathlib.Path 内部模块名为 pathlib._local，统一归一跨平台比较
    return {k: v.replace("pathlib._local.Path", "pathlib.Path") for k, v in out.items()}


class TestStoragePhysicalSplit(unittest.TestCase):
    def test_storage_py_line_count_and_mixin_size_budgets(self):
        st_path = Path(storage_mod.__file__)
        st_lines = st_path.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(st_lines), 2000, f"storage.py 行数超限: {len(st_lines)}")
        self.assertGreaterEqual(len(_MIXIN_MODULES), 8)
        self.assertLessEqual(len(_MIXIN_MODULES), 12)
        for mod_name in _MIXIN_MODULES:
            fpath = st_path.parent / "storage_engines" / f"{mod_name}.py"
            self.assertTrue(fpath.is_file(), f"缺 mixin 文件 {fpath}")
            n_lines = len(fpath.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(n_lines, 4000, f"{mod_name}.py 超 4000 行: {n_lines}")

    def test_pyproject_lists_storage_engines_package(self):
        text = (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"mindforge.core.storage_engines"', text)
        self.assertEqual(version_mod.__version__, "6.9.29")

    def test_method_set_and_signatures_match_snapshot_exactly(self):
        current = _current_method_sigs()
        missing = set(_EXPECTED_METHOD_SIGS) - set(current)
        extra = set(current) - set(_EXPECTED_METHOD_SIGS)
        changed = {k: (v, current[k]) for k, v in _EXPECTED_METHOD_SIGS.items()
                   if k in current and current[k] != v}
        self.assertEqual(missing, set(), f"缺失方法: {sorted(missing)}")
        self.assertEqual(extra, set(), f"新增未在快照中的方法: {sorted(extra)}")
        self.assertEqual(changed, {}, f"签名变化: {changed}")

    def test_no_duplicate_method_overrides_across_mixins_and_single_init(self):
        import ast
        import mindforge.core.storage_engines as pkg
        st_path = Path(storage_mod.__file__)
        seen_owners = {}
        for mod_name in _MIXIN_MODULES:
            fpath = st_path.parent / "storage_engines" / f"{mod_name}.py"
            tree = ast.parse(fpath.read_text(encoding="utf-8"))
            classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
            self.assertEqual(len(classes), 1)
            for node in classes[0].body:
                if isinstance(node, ast.FunctionDef):
                    if node.name in seen_owners:
                        # 仅允许同一 mixin 内的 property getter / setter 同名对
                        self.assertEqual(node.name, "encryption")
                        self.assertEqual(seen_owners[node.name], mod_name)
                    seen_owners[node.name] = mod_name
            self.assertNotIn("__init__", seen_owners)
        # __init__ 只在组合类本体定义一次（mixin 均不定义 __init__）
        self.assertEqual(StorageEngine.__init__.__module__, "mindforge.core.storage")
        mixin_init_owners = [
            c for c in StorageEngine.__mro__[1:]
            if c is not object and "__init__" in vars(c)
        ]
        self.assertEqual(mixin_init_owners, [])
        self.assertIsNotNone(pkg.CoreStorageMixin)

    def test_module_level_symbols_and_source_anchors_preserved(self):
        missing = [s for s in _EXPECTED_MODULE_SYMBOLS if not hasattr(storage_mod, s)]
        self.assertEqual(missing, [], f"模块级符号丢失: {missing}")
        # inspect.getsource 锚点直接可用且含关键语句
        src_get = inspect.getsource(StorageEngine._get_conn)
        self.assertIn("def _get_conn(self)", src_get)
        src_close = inspect.getsource(StorageEngine._close_conns)
        self.assertIn("def _close_conns(self)", src_close)
        src_hw = inspect.getsource(storage_mod.HardwareProfiler)
        self.assertIn("class HardwareProfiler", src_hw)
        # from mindforge.core.storage import X 路径全部不变
        from mindforge.core.storage import (  # noqa: F401
            HardwareProfiler, MAX_CONTENT_LEN, MemoryCache, MemoryEntry,
            StorageEngine as SE2, _safe_json_loads, _sanitize_html,
        )
        self.assertIs(SE2, StorageEngine)


if __name__ == "__main__":
    unittest.main()
