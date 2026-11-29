"""
MindForge v6.0.0 功能 6：记忆护照（跨模型迁移）

花半年教会一个 AI 的记忆，一次授权、记忆跟你走、随时可撤销。

- export_passport(): 导出结构化记忆护照（schema + 记忆 + 偏好 + 技能）
- import_passport(): 导入护照（merge/replace），标记来源 passport_id
- revoke_passport(): 撤销导入——删除来源标记的记忆，可逆
- passport_status(): 当前护照导入来源状态

安全约束：
- 护照含 schema 标识 mindforge-memory-passport/1.0 与 passport_id
- 导入时校验格式；单条失败不中断
- revoke 只删除带该 passport_id 来源标记的记忆（不动用户已有数据）
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List

PASSPORT_FORMAT = "mindforge-memory-passport"
FORMAT_VERSION = 1
MAX_MEMORIES = 10000
MAX_PREFERENCES = 500

# 写入 memories 时用于标记来源的 metadata key
_PASSPORT_KEY = "passport_id"


def _ensure_columns(conn) -> None:
    try:
        conn.execute("ALTER TABLE memories ADD COLUMN passport_id TEXT DEFAULT ''")
    except Exception:
        pass


def _collect_memories(mf, max_memories: int,
                      actor: str = "", session_id: str = "") -> List[Dict[str, Any]]:
    limit = max(1, min(MAX_MEMORIES, int(max_memories)))
    out = []
    offset = 0
    while len(out) < limit:
        entries = mf._storage.list_memories(
            limit=500, offset=offset, sort_order="asc")
        if not entries:
            break
        offset += len(entries)
        entries = mf._filter_by_privacy(entries, actor, session_id)
        for entry in entries:
            if getattr(entry.privacy, "value", entry.privacy) == "STRICT":
                continue
            out.append({
                "id": entry.id,
                "content": mf._storage._plaintext_for_index(entry),
                "category": entry.category or "general",
                "tags": list(entry.tags or []),
                "importance": getattr(entry.importance, "value", entry.importance),
                "layer": getattr(entry.layer, "value", entry.layer),
                "privacy": getattr(entry.privacy, "value", entry.privacy),
                "source_agent": entry.source_agent or "",
                "source_session": entry.source_session or "",
                "created_at": entry.created_at or 0.0,
                "valid_from": getattr(entry, "valid_from", 0.0) or 0.0,
                "valid_to": getattr(entry, "valid_to", 0.0) or 0.0,
            })
            if len(out) >= limit:
                break
    return out


def _collect_preferences(memories: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """收集偏好类记忆（category=preference 或带 user_preference 标签）"""
    prefs = []
    for m in memories:
        if (m["category"] == "preference"
                or any("user_preference" in (t or "") for t in m["tags"])):
            prefs.append({
                "content": m["content"], "tags": m["tags"][:10],
                "importance": m["importance"], "created_at": m["created_at"],
            })
        if len(prefs) >= MAX_PREFERENCES:
            break
    return prefs


def export_passport(mf, include_skills: bool = True,
                    include_preferences: bool = True,
                    max_memories: int = 5000, actor: str = "",
                    session_id: str = "") -> Dict[str, Any]:
    """导出记忆护照"""
    passport_id = f"passport_{uuid.uuid4().hex[:12]}"
    memories = _collect_memories(mf, max_memories, actor, session_id)
    passport = {
        "format": PASSPORT_FORMAT,
        "format_version": FORMAT_VERSION,
        "passport_id": passport_id,
        "exported_at": round(time.time(), 3),
        "counts": {"memories": len(memories)},
        "memories": memories,
    }
    if include_preferences:
        prefs = _collect_preferences(memories)
        passport["preferences"] = prefs
        passport["counts"]["preferences"] = len(prefs)
    if include_skills:
        try:
            skills = mf.skill_list(limit=200, actor=actor, session_id=session_id)
            passport["skills"] = skills
            passport["counts"]["skills"] = len(skills)
        except Exception:
            passport["skills"] = []
    return {"success": True, "passport_id": passport_id,
            "passport": passport, "counts": passport["counts"]}


def _validate(passport: Any) -> Dict[str, Any]:
    errors = []
    if not isinstance(passport, dict):
        return {"valid": False, "errors": ["护照必须是 JSON 对象"]}
    if passport.get("format") != PASSPORT_FORMAT:
        errors.append("格式标识错误")
    if passport.get("format_version") != FORMAT_VERSION:
        errors.append("版本不支持")
    if not passport.get("passport_id"):
        errors.append("缺少 passport_id")
    mems = passport.get("memories")
    if not isinstance(mems, list):
        errors.append("缺少 memories 列表")
    elif len(mems) > MAX_MEMORIES:
        errors.append(f"记忆数超过上限 {MAX_MEMORIES}")
    return {"valid": not errors, "errors": errors}


def import_passport(mf, passport: Any, mode: str = "merge",
                    actor: str = "", session_id: str = "") -> Dict[str, Any]:
    """导入记忆护照。mode: merge（合并）/ replace（先删旧来源再写）"""
    v = _validate(passport)
    if not v["valid"]:
        return {"success": False, "errors": v["errors"]}
    passport_id = passport["passport_id"]

    conn = mf._storage._get_conn()
    _ensure_columns(conn)

    owner = actor or f"passport:{passport_id}"
    owner_filter = " AND source_agent = ?" if actor else ""
    owner_params = (actor,) if actor else ()
    if mode == "replace":
        # v6.1.2 修复：此前裸 DELETE 不做级联清理，会在 memory_versions/
        # links/notes/embeddings/review_schedules/graph_relations 及 FTS 索引
        # 留下孤儿数据（FTS 孤儿词条在 rowid 复用后会导致搜索串台）。
        # 改走存储层 _delete_memory_cascade，保证子表与 FTS 同步清理。
        for (old_id,) in conn.execute(
            "SELECT id FROM memories WHERE passport_id = ?"
            + owner_filter, (passport_id,) + owner_params
        ).fetchall():
            if actor and mf._authorized_memory(old_id, actor, session_id) is None:
                continue
            mf._storage._delete_memory_cascade(conn, old_id)
        conn.commit()

    imported = 0
    skipped = 0
    for m in (passport.get("memories") or [])[:MAX_MEMORIES]:
        if not isinstance(m, dict):
            continue
        content = (m.get("content") or "").strip()
        if not content:
            skipped += 1
            continue
        try:
            meta = json.loads(m.get("metadata", "{}")) if isinstance(m.get("metadata"), str) else dict(m.get("metadata") or {})
        except Exception:
            meta = {}
        meta[_PASSPORT_KEY] = passport_id
        try:
            entry = mf.add(
                content=content,
                category=m.get("category") or "general",
                tags=list(m.get("tags", []) or [])[:20],
                importance=m.get("importance") or "MEDIUM",
                layer=m.get("layer") or "short_term",
                privacy=m.get("privacy") if m.get("privacy") in (
                    "PUBLIC", "INTERNAL", "PRIVATE") else "INTERNAL",
                source_agent=owner,
                source_session=session_id,
                metadata=meta,
            )
            try:
                conn.execute("UPDATE memories SET passport_id = ? WHERE id = ?",
                             (passport_id, entry.id))
                conn.commit()
            except Exception:
                pass
            imported += 1
        except Exception:
            skipped += 1
    # 偏好导入（合并为 preference 记忆）
    pref_imported = 0
    for p in (passport.get("preferences") or [])[:MAX_PREFERENCES]:
        if not isinstance(p, dict):
            continue
        try:
            entry = mf.add(
                content=(p.get("content") or "").strip() or "偏好",
                category="preference",
                tags=list(set((p.get("tags") or [])[:10]) | {"user_preference"}),
                importance=p.get("importance") or "HIGH",
                privacy="PRIVATE" if actor else "INTERNAL",
                source_agent=owner,
                source_session=session_id,
                metadata={_PASSPORT_KEY: passport_id},
            )
            try:
                conn.execute("UPDATE memories SET passport_id = ? WHERE id = ?",
                             (passport_id, entry.id))
                conn.commit()
            except Exception:
                pass
            pref_imported += 1
        except Exception:
            pass
    mf._storage._add_audit(
        "passport_import", "", actor or "", session_id or "", "",
        {"passport_id": passport_id, "memories": imported, "prefs": pref_imported})
    return {"success": True, "passport_id": passport_id,
            "memories_imported": imported, "preferences_imported": pref_imported,
            "skipped": skipped}


def revoke_passport(mf, passport_id: str, actor: str = "",
                    session_id: str = "") -> Dict[str, Any]:
    """撤销护照导入：删除该护照来源的记忆与偏好，恢复原状。"""
    if not passport_id or len(passport_id) > 128:
        return {"success": False, "error": "passport_id 无效"}
    conn = mf._storage._get_conn()
    _ensure_columns(conn)
    # v6.1.2 修复：裸 DELETE 无级联无 FTS 清理，改走存储层级联删除
    owner_filter = " AND source_agent = ?" if actor else ""
    owner_params = (actor,) if actor else ()
    old_ids = [r[0] for r in conn.execute(
        "SELECT id FROM memories WHERE passport_id = ?"
        + owner_filter, (passport_id,) + owner_params
    ).fetchall()]
    removed = 0
    for old_id in old_ids:
        if actor and mf._authorized_memory(old_id, actor, session_id) is None:
            continue
        mf._storage._delete_memory_cascade(conn, old_id)
        removed += 1
    conn.commit()
    mf._storage._add_audit(
        "passport_revoke", "", actor or "", session_id or "", "",
        {"passport_id": passport_id, "removed": removed})
    return {"success": True, "passport_id": passport_id, "memories_removed": removed}


def passport_status(mf, actor: str = "", session_id: str = "") -> Dict[str, Any]:
    """护照来源状态：列出当前调用者可访问的已导入护照。"""
    conn = mf._storage._get_conn()
    _ensure_columns(conn)
    owner_filter = " AND source_agent = ?" if actor else ""
    params = (actor,) if actor else ()
    try:
        rows = conn.execute(
            "SELECT passport_id, id FROM memories "
            "WHERE passport_id != ''" + owner_filter, params).fetchall()
    except Exception:
        rows = []
    counts: Dict[str, int] = {}
    for passport_id, memory_id in rows:
        if actor and mf._authorized_memory(memory_id, actor, session_id) is None:
            continue
        counts[passport_id] = counts.get(passport_id, 0) + 1
    sources = [{"passport_id": pid, "memories": count}
               for pid, count in counts.items()]
    return {"sources": sources, "total_sources": len(sources),
            "total_imported": sum(counts.values())}
