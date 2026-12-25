# -*- coding: utf-8 -*-
"""core → modules 唯一显式装配模块（v6.9.28，ADR-002）。

本文件是 ``mindforge/core/`` 内唯一允许直接 import ``mindforge.modules`` 的
白名单模块。所有 import 都放在工厂函数体内懒执行：

- ``default_module_factories()`` 只构造闭包、不触发任何 ``modules`` import；
- 类/函数工厂返回**未绑定可调用对象本身**（如 ``SomeClass``、``some_func``），
  调用方拿到后仍按原方式实例化/调用，保持每次新建对象的原有语义；
- 模块工厂返回模块对象本身；
- 需要按实例缓存的服务实例（如 KnowledgeGraph、EventBus）由门面
  ``MindForge._register_module_factories`` 在 ``ModuleRegistry`` 中注册实例
  缓存工厂并继续维护原有 ``self._xxx`` 属性同步。
"""
from __future__ import annotations

from typing import Any, Callable, Dict


def get_connectors_module() -> Any:
    """懒加载并返回 ``mindforge.modules.connectors`` 模块对象。"""
    from mindforge.modules import connectors
    return connectors


def default_module_factories() -> Dict[str, Callable[[], Any]]:
    """返回全部内建模块符号的惰性工厂映射（仅构造闭包，零模块导入）。"""

    # --- 类工厂（返回类本身，调用方按需实例化） ---
    def memory_compressor_cls() -> Any:
        from mindforge.modules.memory_compressor import MemoryCompressor
        return MemoryCompressor

    def adaptive_context_engine_cls() -> Any:
        from mindforge.modules.context_window import AdaptiveContextEngine
        return AdaptiveContextEngine

    def knowledge_graph_cls() -> Any:
        from mindforge.modules.knowledge_graph import KnowledgeGraph
        return KnowledgeGraph

    def event_bus_cls() -> Any:
        from mindforge.modules.event_bus import EventBus
        return EventBus

    def intent_router_cls() -> Any:
        from mindforge.modules.intent_router import IntentRouter
        return IntentRouter

    def multi_agent_manager_cls() -> Any:
        from mindforge.modules.multi_agent import MultiAgentMemoryManager
        return MultiAgentMemoryManager

    def conflict_detector_cls() -> Any:
        from mindforge.modules.conflict_detector import ConflictDetector
        return ConflictDetector

    def query_expander_cls() -> Any:
        from mindforge.modules.hybrid_search import QueryExpander
        return QueryExpander

    def cross_encoder_reranker_cls() -> Any:
        from mindforge.modules.hybrid_search import CrossEncoderReranker
        return CrossEncoderReranker

    def session_focus_cls() -> Any:
        from mindforge.modules.session_focus import SessionFocus
        return SessionFocus

    def privacy_engine_cls() -> Any:
        from mindforge.modules.privacy import PrivacyEngine
        return PrivacyEngine

    def memory_evolution_cls() -> Any:
        from mindforge.modules.evolution import MemoryEvolution
        return MemoryEvolution

    def memory_preview_port_cls() -> Any:
        from mindforge.modules.v6 import MemoryPreviewPort
        return MemoryPreviewPort

    def federated_acl_manager_cls() -> Any:
        from mindforge.modules.federated_acl import FederatedACLManager
        return FederatedACLManager

    def shared_conflict_resolver_cls() -> Any:
        from mindforge.modules.share_conflict import SharedConflictResolver
        return SharedConflictResolver

    def federated_memory_cls() -> Any:
        from mindforge.modules.federated import FederatedMemory
        return FederatedMemory

    def skill_extractor_cls() -> Any:
        from mindforge.modules.skill_extractor import SkillExtractor
        return SkillExtractor

    def skill_store_cls() -> Any:
        from mindforge.modules.experience import SkillStore
        return SkillStore

    # --- 常量 / 枚举工厂 ---
    def v6_capability() -> Any:
        from mindforge.modules.v6 import V6Capability
        return V6Capability

    # --- 函数工厂（返回函数本身，每次调用原样执行） ---
    def privacy_is_strict_func() -> Any:
        from mindforge.modules.memory_compressor import _privacy_is_strict
        return _privacy_is_strict

    def v6_status_func() -> Any:
        from mindforge.modules.v6 import v6_status
        return v6_status

    def get_v6_port_func() -> Any:
        from mindforge.modules.v6 import get_v6_port
        return get_v6_port

    def import_chat_history_func() -> Any:
        from mindforge.modules.importer import import_chat_history
        return import_chat_history

    def build_timeline_visual_func() -> Any:
        from mindforge.modules.timeline_viz import build_timeline_visual
        return build_timeline_visual

    def export_skill_pack_func() -> Any:
        from mindforge.modules.skill_pack import export_skill_pack
        return export_skill_pack

    def validate_skill_pack_func() -> Any:
        from mindforge.modules.skill_pack import validate_skill_pack
        return validate_skill_pack

    def import_skill_pack_func() -> Any:
        from mindforge.modules.skill_pack import import_skill_pack
        return import_skill_pack

    def apply_outcome_func() -> Any:
        from mindforge.modules.outcome_learning import apply_outcome
        return apply_outcome

    def outcome_stats_func() -> Any:
        from mindforge.modules.outcome_learning import outcome_stats
        return outcome_stats

    def outcome_ensure_columns_func() -> Any:
        from mindforge.modules.outcome_learning import _ensure_columns
        return _ensure_columns

    def search_weighted_func() -> Any:
        from mindforge.modules.outcome_learning import search_weighted
        return search_weighted

    def export_passport_func() -> Any:
        from mindforge.modules.memory_passport import export_passport
        return export_passport

    def import_passport_func() -> Any:
        from mindforge.modules.memory_passport import import_passport
        return import_passport

    def revoke_passport_func() -> Any:
        from mindforge.modules.memory_passport import revoke_passport
        return revoke_passport

    def passport_status_func() -> Any:
        from mindforge.modules.memory_passport import passport_status
        return passport_status

    def explain_forgetting_func() -> Any:
        from mindforge.modules.principled_forgetting import explain_forgetting
        return explain_forgetting

    def run_principled_gc_func() -> Any:
        from mindforge.modules.principled_forgetting import run_principled_gc
        return run_principled_gc

    def forgetting_stats_func() -> Any:
        from mindforge.modules.principled_forgetting import forgetting_stats
        return forgetting_stats

    def create_follow_up_func() -> Any:
        from mindforge.modules.follow_up import create_follow_up
        return create_follow_up

    def list_due_func() -> Any:
        from mindforge.modules.follow_up import list_due
        return list_due

    def nag_due_func() -> Any:
        from mindforge.modules.follow_up import nag_due
        return nag_due

    def resolve_follow_up_func() -> Any:
        from mindforge.modules.follow_up import resolve_follow_up
        return resolve_follow_up

    def list_follow_ups_func() -> Any:
        from mindforge.modules.follow_up import list_follow_ups
        return list_follow_ups

    factories: Dict[str, Callable[[], Any]] = {
        "memory_compressor_cls": memory_compressor_cls,
        "adaptive_context_engine_cls": adaptive_context_engine_cls,
        "knowledge_graph_cls": knowledge_graph_cls,
        "event_bus_cls": event_bus_cls,
        "intent_router_cls": intent_router_cls,
        "multi_agent_manager_cls": multi_agent_manager_cls,
        "conflict_detector_cls": conflict_detector_cls,
        "query_expander_cls": query_expander_cls,
        "cross_encoder_reranker_cls": cross_encoder_reranker_cls,
        "session_focus_cls": session_focus_cls,
        "privacy_engine_cls": privacy_engine_cls,
        "memory_evolution_cls": memory_evolution_cls,
        "memory_preview_port_cls": memory_preview_port_cls,
        "federated_acl_manager_cls": federated_acl_manager_cls,
        "shared_conflict_resolver_cls": shared_conflict_resolver_cls,
        "federated_memory_cls": federated_memory_cls,
        "skill_extractor_cls": skill_extractor_cls,
        "skill_store_cls": skill_store_cls,
        "v6_capability": v6_capability,
        "privacy_is_strict_func": privacy_is_strict_func,
        "v6_status_func": v6_status_func,
        "get_v6_port_func": get_v6_port_func,
        "import_chat_history_func": import_chat_history_func,
        "build_timeline_visual_func": build_timeline_visual_func,
        "export_skill_pack_func": export_skill_pack_func,
        "validate_skill_pack_func": validate_skill_pack_func,
        "import_skill_pack_func": import_skill_pack_func,
        "apply_outcome_func": apply_outcome_func,
        "outcome_stats_func": outcome_stats_func,
        "outcome_ensure_columns_func": outcome_ensure_columns_func,
        "search_weighted_func": search_weighted_func,
        "export_passport_func": export_passport_func,
        "import_passport_func": import_passport_func,
        "revoke_passport_func": revoke_passport_func,
        "passport_status_func": passport_status_func,
        "explain_forgetting_func": explain_forgetting_func,
        "run_principled_gc_func": run_principled_gc_func,
        "forgetting_stats_func": forgetting_stats_func,
        "create_follow_up_func": create_follow_up_func,
        "list_due_func": list_due_func,
        "nag_due_func": nag_due_func,
        "resolve_follow_up_func": resolve_follow_up_func,
        "list_follow_ups_func": list_follow_ups_func,
        "connectors_module": get_connectors_module,
    }
    return factories
