"""记忆就是文件（v6.9.15）
========================

把记忆库镜像成工作区里的普通 Markdown 文件：想看就看、想改就改，
备份 / 迁移 / diff / grep 全部沿用文件世界的工具链。

三条设计约定：

1. **文件是事实源**：每条记忆是一个带 YAML frontmatter 的 .md，
   frontmatter 存结构化字段（id / category / tags / importance /
   layer / privacy / 双时态窗口等），正文就是记忆内容本体。
2. **检索返回坐标**：search 命中后返回片段 + 文件路径 + 行号；
   证据不够时沿路径展开（expand）接着读，像打开 man 页一样。
3. **索引只是派生状态**：DB / FTS / 向量索引坏了没关系，
   rebuild 从文件全量重建；外部编辑（vim/VS Code）由 sync 收编。

零第三方依赖：frontmatter 用自写的 YAML 子集序列化 / 解析
（标量 / 布尔 / 数字 / 字符串列表），不引入 PyYAML。
"""

import json
import logging
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 内部状态目录名（不参与记忆文件扫描）
_STATE_DIR = ".mindforge"
_MAP_FILE = "workspace-map.json"
# frontmatter 键集合（写入顺序即输出顺序）
_FM_KEYS = ("id", "title", "category", "tags", "importance", "layer",
            "privacy", "memory_type", "created_at", "updated_at",
            "valid_from", "valid_to", "expires_at", "pinned", "starred")
_MAX_CONTENT = 1_000_000


@dataclass
class SnippetRef:
    """检索片段：文件路径 + 行号坐标（1-based，含端点）。"""
    memory_id: str
    path: str          # 相对 workspace 根的 POSIX 风格路径
    start_line: int
    end_line: int
    snippet: str
    score: float = 0.0
    category: str = "general"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "memory_id": self.memory_id, "path": self.path,
            "start_line": self.start_line, "end_line": self.end_line,
            "snippet": self.snippet, "score": self.score,
            "category": self.category,
        }


@dataclass
class FileSearchResult:
    """文件工作区检索结果。"""
    refs: List[SnippetRef] = field(default_factory=list)
    total_found: int = 0
    query_time_ms: float = 0.0


# --------------------------------------------------------------------------
# frontmatter：YAML 子集（标量 / bool / 数字 / 字符串列表），零依赖
# --------------------------------------------------------------------------

def _fm_quote(v: str) -> str:
    """字符串值一律单引号包裹，内部单引号翻倍（YAML 转义约定）。"""
    return "'" + str(v).replace("'", "''") + "'"


def _dump_frontmatter(meta: Dict[str, Any]) -> str:
    lines = ["---"]
    for k in _FM_KEYS:
        if k not in meta:
            continue
        v = meta[k]
        if isinstance(v, list):
            if not v:
                lines.append(f"{k}: []")
            else:
                lines.append(f"{k}:")
                for item in v:
                    lines.append(f"  - {_fm_quote(str(item))}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                lines.append(f"{k}: 0.0")
            else:
                lines.append(f"{k}: {v}")
        elif v is None:
            lines.append(f"{k}: null")
        else:
            lines.append(f"{k}: {_fm_quote(str(v))}")
    lines.append("---")
    return "\n".join(lines)


_NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
_BOOL_RE = re.compile(r"^(true|false)$", re.I)


def _fm_scalar(v: str) -> Any:
    v = v.strip()
    if not v or v.lower() == "null":
        return None
    if v.startswith("'") and v.endswith("'") and len(v) >= 2:
        return v[1:-1].replace("''", "'")
    if v.startswith('"') and v.endswith('"') and len(v) >= 2:
        return v[1:-1]
    if _BOOL_RE.match(v):
        return v.lower() == "true"
    if _NUM_RE.match(v):
        try:
            return float(v) if "." in v else int(v)
        except ValueError:
            return v
    return v


def _normalize_lf(text: str) -> str:
    """显式 LF 归一（Windows 编辑器写 CRLF 是常态）。

    v6.9.18-CI-fix：保真读取后 \r 会进入正文参与比较/回写——
    解析与比较按编辑器现实归一，镜像字节比较仍走保真读取。
    """
    return text.replace("\r\n", "\n")


def _enum_changed(fm_val: Any, cur: Any) -> bool:
    """frontmatter 枚举字符串 vs DB 枚举（.value）是否不同（大小写不敏感）。"""
    return str(fm_val or "").strip().lower() != \
        str(getattr(cur, "value", cur) or "").strip().lower()


def _as_bool(v: Any) -> bool:
    """YAML 子集布尔宽容解析（true/1/yes/on；其余为假）。"""
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on")
    return bool(v)


def _as_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], int, List[str]]:
    """解析 frontmatter。返回 (meta, body_start_line_1based, body_lines)。

    兼容三种形态：`---\\n...\\n---\\n`（标准）、无 frontmatter（纯正文，
    meta 为空 dict，正文从第 1 行开始）、`---` 未闭合（视为纯正文）。
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 1, lines
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, 1, lines
    meta: Dict[str, Any] = {}
    cur_key = None
    for ln in lines[1:end]:
        if not ln.strip() or ln.strip().startswith("#"):
            continue
        m = re.match(r"^(\s*-\s*)(.*)$", ln)
        if m and cur_key is not None:
            meta.setdefault(cur_key, [])
            if not isinstance(meta[cur_key], list):
                meta[cur_key] = [meta[cur_key]]
            item = m.group(2).strip()
            if item:
                meta[cur_key].append(_fm_scalar(item))
            continue
        kv = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$", ln)
        if not kv:
            continue
        key, val = kv.group(1), kv.group(2).strip()
        if val == "":
            meta[key] = []
            cur_key = key
        elif val == "[]":
            meta[key] = []
            cur_key = None
        else:
            meta[key] = _fm_scalar(val)
            cur_key = None
    body_start = end + 1  # 0-based 索引；正文紧随闭合线
    if body_start < len(lines) and lines[body_start] == "":
        body_start += 1  # 跳过正文前空行（写入约定）
    body = lines[body_start:]
    if body and body[-1] == "":
        body.pop()  # 文件以换行结尾产生的幻影空行（不是真实正文行）
    return meta, body_start + 1, body


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------

def _slug(text: str, fallback: str = "memory") -> str:
    """文件名 slug：中英通用，非法字符折叠为 -，限长 48。"""
    s = unicodedata.normalize("NFKC", str(text or "")).strip()
    s = re.sub(r"[\s/\\:*?\"<>|]+", "-", s)
    s = re.sub(r"[\x00-\x1f]", "", s)
    s = s.strip(".-") or fallback
    return s[:48] or fallback


def _render_memory(entry, meta_extra: Optional[Dict[str, Any]] = None) -> str:
    """MemoryEntry → Markdown（frontmatter + 正文）。"""
    meta = {
        "id": entry.id,
        "title": (entry.content or "").split("\n", 1)[0][:120] or entry.id,
        "category": entry.category,
        "tags": [t for t in (entry.tags or [])],
        "importance": getattr(entry.importance, "value", entry.importance),
        "layer": getattr(entry.layer, "value", entry.layer),
        "privacy": getattr(entry.privacy, "value", entry.privacy),
        "memory_type": getattr(entry.memory_type, "value", entry.memory_type),
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
        "valid_from": float(getattr(entry, "valid_from", 0.0) or 0.0),
        "valid_to": float(getattr(entry, "valid_to", 0.0) or 0.0),
        "expires_at": float(getattr(entry, "expires_at", 0.0) or 0.0),
        "pinned": bool(getattr(entry, "pinned", False)),
        "starred": bool(getattr(entry, "starred", False)),
    }
    if meta_extra:
        meta.update(meta_extra)
    fm = _dump_frontmatter(meta)
    body = (entry.content or "").rstrip("\r\n")
    return fm + "\n\n" + body + "\n"


def _line_window(lines: List[str], best: int, max_lines: int) -> Tuple[int, int]:
    """以 best（0-based）为中心取最多 max_lines 行的窗口，偏向下方。"""
    if max_lines <= 0:
        max_lines = 1
    half = max_lines // 2
    start = max(0, best - half)
    end = start + max_lines
    if end > len(lines):
        end = len(lines)
        start = max(0, end - max_lines)
    return start, end


_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


def _best_lines(query: str, body: List[str], max_lines: int) -> Tuple[int, int]:
    """按查询词重叠度挑最佳连续窗口。全 0 分退回窗口 [0, max_lines)。"""
    q_tokens = {t.lower() for t in _TOKEN_RE.findall(query or "")}
    best_idx, best_score = 0, -1.0
    step = max(1, max_lines // 2)
    for i in range(0, max(1, len(body) - 1), step):
        window = body[i:i + max_lines]
        w_tokens = set()
        for ln in window:
            w_tokens.update(t.lower() for t in _TOKEN_RE.findall(ln))
        score = len(q_tokens & w_tokens) if q_tokens else 0.0
        if score > best_score:
            best_score, best_idx = score, i
    if best_score <= 0 and body:
        best_idx = 0
    return _line_window(body, best_idx, max_lines)


# --------------------------------------------------------------------------
# FileWorkspace
# --------------------------------------------------------------------------

class FileWorkspace:
    """文件工作区：DB ↔ Markdown 双向同步 + 带坐标检索 + 派生重建。

    用法::

        ws = mf.open_file_workspace("~/mem-workspace")
        ws.mirror()                       # DB → 文件（全量镜像）
        # ... 用户在编辑器里随便改 ...
        ws.sync()                         # 外部编辑 → DB + 索引
        r = ws.search("部署方案", k=5)     # 片段 + path + 行号
        ws.expand(r.refs[0].path, r.refs[0].start_line)
        ws.rebuild(force=True)            # 索引坏了从文件重建
    """

    def __init__(self, root: str, mf):
        self._mf = mf
        self.root = Path(root).expanduser().resolve()
        if self.root.exists() and not self.root.is_dir():
            raise ValueError(f"workspace 根不是目录: {self.root}")
        self.root.mkdir(parents=True, exist_ok=True)
        self._state_dir = self.root / _STATE_DIR
        self._state_dir.mkdir(exist_ok=True)
        self._map_path = self._state_dir / _MAP_FILE
        # id -> 相对路径
        self._id_map: Dict[str, str] = {}
        if self._map_path.exists():
            try:
                self._id_map = dict(json.loads(
                    self._map_path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                self._id_map = {}

    # ---- 内部 ----

    def _save_map(self) -> None:
        # v6.9.16-hardening：原子写（临时文件 + replace）——崩溃窗口不再
        # 留下半截 JSON；损坏 map 的加载侧本就有 {} 回退兜底
        tmp = self._map_path.with_suffix(self._map_path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self._id_map, ensure_ascii=False, indent=1),
            encoding="utf-8")
        tmp.replace(self._map_path)

    def _entry_by_id(self, entry_id: str):
        return self._mf._storage.get_memory(str(entry_id)[:64])

    def _all_entries(self) -> List[Any]:
        return self._mf._storage.list_memories(limit=100000)

    def _path_for(self, entry) -> Path:
        rel = self._id_map.get(entry.id)
        if rel:
            # v6.9.20：map 值经 _safe_path 校验（防越界 rel / 逃逸 symlink
            # 导致 mirror 写文件写到工作区外）；不合法则走下方默认计算
            sp = self._safe_path(rel)
            if sp is not None:
                return sp
        cat = _slug(getattr(entry, "category", "") or "general", "general")
        title = (entry.content or "").split("\n", 1)[0] or entry.id
        name = f"{_slug(title)}-{entry.id[:8]}.md"
        d = self.root / cat
        d.mkdir(exist_ok=True)
        candidate = d / name
        n = 1
        while (candidate.exists() and candidate.name not in
               {v.rsplit('/', 1)[-1] for v in self._id_map.values()}):
            stem = candidate.stem.rsplit("-", 1)[0]
            candidate = d / f"{stem}-{n}.md"
            n += 1
        return candidate

    def _read_file(self, path: Path) -> str:
        """保真读取：newline="" 禁用 universal-newlines 翻译。

        v6.9.18-bugfix：此前默认 read_text 会把 \r\n 翻译成 \n，
        mirror → sync 一轮就把库里的 CRLF 内容静默改写。
        """
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as f:
            return f.read()

    def _write_file(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(path)

    def _iter_md_files(self) -> List[Path]:
        out = []
        for p in sorted(self.root.rglob("*.md")):
            if _STATE_DIR in p.parts:
                continue
            if p.is_file():
                out.append(p)
        return out

    def _read_body(self, path: Path) -> Tuple[int, List[str]]:
        """返回 (正文首行的绝对行号 1-based, 正文行列表)。"""
        meta, body_start, body = parse_frontmatter(
            self._read_file(path))
        return body_start, body

    def _safe_path(self, rel: str) -> Optional[Path]:
        """rel 路径 → root 内绝对路径；越界（../、绝对路径、逃逸 symlink
        解析后越界）返回 None。

        v6.9.20：与 expand() 的 is_relative_to 校验统一——此前
        search()/mirror()/_path_for() 直接 ``root / rel``，rel 来自
        workspace-map（用户可编辑的 JSON）+ symlink 场景与 expand 同构。
        """
        if not rel:
            return None
        try:
            p = self.root / rel
            if not p.is_relative_to(self.root):
                return None
            # symlink 解析后仍须在 root 内（workspace 内的符号链接
            # 指向工作区外文件此前可被 map rel 引用）
            if not p.resolve().is_relative_to(self.root.resolve()):
                return None
        except (ValueError, OSError):
            return None
        return p

    # ---- 公开操作 ----

    def mirror(self) -> Dict[str, int]:
        """DB → 文件全量镜像（幂等：内容未变不重写）。

        库里已删除的记忆，其文件会被移除（DB 为镜像权威侧）。
        """
        entries = self._all_entries()
        live_ids = {e.id for e in entries}
        written = unchanged = removed = 0
        conflicts = 0  # v6.9.20：内容不一致被保留的陈旧副本数
        for e in entries:
            p = self._path_for(e)
            rel = str(p.relative_to(self.root)).replace("\\", "/")
            text = _render_memory(e)
            if p.exists() and self._read_file(p) == text:
                unchanged += 1
            else:
                self._write_file(p, text)
                written += 1
            if self._id_map.get(e.id) != rel:
                self._id_map[e.id] = rel
        # 清理库中已不存在记忆的文件
        for mid, rel in list(self._id_map.items()):
            if mid in live_ids:
                continue
            # v6.9.20：unlink 同样走 _safe_path——越界 rel 不再删除
            # 工作区外文件，仅从 map 摘除
            p = self._safe_path(rel)
            if p is not None and p.exists():
                p.unlink()
                removed += 1
            del self._id_map[mid]
        # 目录里可能残留的孤儿文件（map 丢失场景 / 同 id 陈旧副本）
        known_names = {Path(v).name for v in self._id_map.values()}
        for p in self._iter_md_files():
            rel = str(p.relative_to(self.root)).replace("\\", "/")
            meta, _s, _b = parse_frontmatter(
                self._read_file(p))
            fid = str(meta.get("id", "") or "")
            if fid and fid in live_ids and fid in self._id_map \
                    and rel != self._id_map[fid]:
                # v6.9.15-bugfix：同 id 的陈旧副本（用户改名/移动文件经
                # sync 收编后，旧路径文件此前会永久残留）→ 移除
                # v6.9.20：unlink 前先与库内正文对比（与 sync 同口径的
                # 尾随宽容）——内容不同说明该副本带未收编的本地编辑
                # （改名+改内容后直接 mirror）。此时不能直接删（丢数据），
                # 也不能原样保留（同 id 双副本会让 sync 出现排序翻转）：
                # 先把编辑正文抢救收编进库，再重写规范文件并清理副本。
                # conflicts 计数 = 检测到未收编编辑并已抢救收编的数量。
                live = next((e for e in entries if e.id == fid), None)
                if live is not None:
                    meta2, _s2, body2 = parse_frontmatter(
                        _normalize_lf(self._read_file(p)))
                    file_body = "\n".join(body2).rstrip("\r\n")
                    db_body = (live.content or "").replace(
                        "\r\n", "\n").rstrip("\r\n")
                    if file_body.rstrip("\r\n") != db_body.rstrip("\r\n"):
                        rescued = file_body[:_MAX_CONTENT]
                        self._mf._storage.update_memory(
                            fid, content=rescued)
                        self._mf._index.index_memory(
                            fid, rescued,
                            metadata={"category": live.category})
                        conflicts += 1
                        logger.warning(
                            "mirror: 工作区文件 %s 与库内记忆 %s 正文不一致"
                            "（疑似未收编的本地编辑），已抢救收编进库后清理"
                            "陈旧副本", rel, fid)
                        live = self._entry_by_id(fid) or live
                        self._write_file(self._path_for(live),
                                         _render_memory(live))
                        p.unlink()
                        removed += 1
                        continue
                p.unlink()
                removed += 1
                continue
            if fid and fid not in live_ids and p.name not in known_names:
                p.unlink()
                removed += 1
        self._save_map()
        return {"written": written, "unchanged": unchanged,
                "removed": removed, "conflicts": conflicts,
                "total": len(entries)}

    def sync(self) -> Dict[str, int]:
        """外部编辑 → DB（文件是事实源）。

        - 文件改了正文/tags/category/importance/layer/privacy/
          pinned/starred/valid_from/valid_to → update_memory 收编并按需
          刷新索引（expires_at 不在 update_memory 支持范围内，改动会被
          下一次 mirror 回滚）
        - 新文件（frontmatter id 不在库中）→ 作为新记忆导入
        - frontmatter id 被误删的已绑定文件 → 断绑恢复，不重复导入
        - 文件与库一致 → 不动
        """
        updated = imported = unchanged = 0
        seen_ids = set()
        for p in self._iter_md_files():
            rel = str(p.relative_to(self.root)).replace("\\", "/")
            meta, _s, body_lines = parse_frontmatter(
                _normalize_lf(self._read_file(p)))
            fid = str(meta.get("id", "") or "")[:64]
            body = "\n".join(body_lines).rstrip("\n")
            if not body.strip():
                continue
            seen_ids.add(fid or f"<new:{rel}>")
            existing = self._entry_by_id(fid) if fid else None
            if existing is None and not fid:
                # v6.9.15-bugfix：断绑恢复——该路径此前已绑定某个库内 id
                # （用户误删/改坏 frontmatter id）→ 按既有绑定收编，
                # 而不是重复导入一条新记忆
                rev = {v: k for k, v in self._id_map.items()}
                old_id = rev.get(rel)
                if old_id and self._entry_by_id(old_id) is not None:
                    fid = old_id
                    existing = self._entry_by_id(fid)
                    self._rewrite_id(p, fid, meta_defaults={
                        "category": str(meta.get("category")
                                         or existing.category),
                        "tags": [str(t) for t in (meta.get("tags") or [])]
                                or [str(t) for t in (existing.tags or [])],
                    })
            if existing is None:
                # 无 id / id 不在库中 → 用户手写的新文件 → 导入
                # （普通 Markdown，没有 frontmatter 也能进来）
                extra = dict(meta.get("metadata") or {}) \
                    if isinstance(meta.get("metadata"), dict) else {}
                extra["_file"] = rel
                entry = self._mf.add(
                    body[:_MAX_CONTENT],
                    category=str(meta.get("category") or "general")[:256],
                    tags=[str(t) for t in (meta.get("tags") or [])][:64],
                    layer=str(meta.get("layer") or "") or None,
                    metadata=extra,
                )
                imported += 1
                # 同一 rel 只允许绑定一个 id（防旧绑定残留导致 rev 歧义）
                for k2, v2 in list(self._id_map.items()):
                    if v2 == rel and k2 != entry.id:
                        del self._id_map[k2]
                self._id_map[entry.id] = rel
                # 回写 frontmatter id，保持文件 ↔ 库一致；
                # 纯 Markdown 文件生成最小 frontmatter（category/tags 保留）
                self._rewrite_id(p, entry.id, meta_defaults={
                    "category": str(meta.get("category") or "general"),
                    "tags": [str(t) for t in (meta.get("tags") or [])],
                })
                seen_ids.add(entry.id)
                continue
            db_body = (existing.content or "")
            tags_fm = [str(t) for t in (meta.get("tags") or [])]
            cat_fm = str(meta.get("category") or existing.category)[:256]
            # v6.9.15-bugfix：收编 frontmatter 其余可更新字段
            # （此前只认正文/tags/category，其余字段改动被无视且会被
            # mirror 回滚）
            diff: Dict[str, Any] = {}
            if "importance" in meta and _enum_changed(
                    meta["importance"], existing.importance):
                diff["importance"] = str(meta["importance"])
            if "layer" in meta and _enum_changed(
                    meta["layer"], existing.layer):
                diff["layer"] = str(meta["layer"])
            if "privacy" in meta and _enum_changed(
                    meta["privacy"], existing.privacy):
                diff["privacy"] = str(meta["privacy"])
            if "pinned" in meta and \
                    _as_bool(meta["pinned"]) != bool(existing.pinned):
                diff["pinned"] = _as_bool(meta["pinned"])
            if "starred" in meta and \
                    _as_bool(meta["starred"]) != bool(existing.starred):
                diff["starred"] = _as_bool(meta["starred"])
            fv = _as_float(meta.get("valid_from"))
            if fv is not None and abs(
                    fv - (getattr(existing, "valid_from", 0.0) or 0.0)) > 1e-9:
                diff["valid_from"] = fv
            fv = _as_float(meta.get("valid_to"))
            if fv is not None and abs(
                    fv - (getattr(existing, "valid_to", 0.0) or 0.0)) > 1e-9:
                diff["valid_to"] = fv
            # v6.9.18-bugfix：尾随换行是文件层的排版规范化，不回写 DB
            # （此前 mirror 剥尾随 \n → sync 视为外部编辑 → 库内容被静默改写）
            db_norm = db_body.replace("\r\n", "\n").rstrip("\r\n")
            content_changed = db_norm != body.rstrip("\r\n") or \
                sorted(existing.tags or []) != sorted(tags_fm) or \
                cat_fm != (existing.category or "general")
            if not content_changed and not diff:
                unchanged += 1
                if self._id_map.get(fid) != rel:
                    self._id_map[fid] = rel
                continue
            upd: Dict[str, Any] = {
                "content": body[:_MAX_CONTENT],
                "tags": [str(t)[:128] for t in tags_fm],
                "category": cat_fm,
            }
            upd.update(diff)
            self._mf._storage.update_memory(fid, **upd)
            if content_changed:
                self._mf._index.index_memory(
                    fid, body[:_MAX_CONTENT],
                    metadata={"category": cat_fm})
            updated += 1
            if self._id_map.get(fid) != rel:
                self._id_map[fid] = rel
        self._save_map()
        return {"updated": updated, "imported": imported,
                "unchanged": unchanged, "total": len(seen_ids)}

    def _rewrite_id(self, path: Path, new_id: str,
                    meta_defaults: Optional[Dict[str, Any]] = None) -> None:
        meta, _s, body = parse_frontmatter(
            _normalize_lf(self._read_file(path)))
        if not meta:
            # 纯 Markdown（无 frontmatter）：生成一个最小 frontmatter，
            # 让文件 ↔ 库从此有 id 绑定，sync 不再重复导入
            meta = dict(meta_defaults or {})
        meta["id"] = new_id
        self._write_file(path, _dump_frontmatter(meta) + "\n\n"
                         + "\n".join(body).rstrip("\r\n") + "\n")

    def rebuild(self, force: bool = False) -> Dict[str, int]:
        """索引/库坏了从文件全量重建（文件是事实源）。

        force=False（默认）：只重建「文件有、库里没有」的记忆；
        force=True：先清空库再从文件重建（破坏性，文件不受影响）。
        """
        deleted = 0
        if force:
            for e in self._all_entries():
                if self._mf._storage.delete_memory(e.id, hard_delete=True):
                    deleted += 1
        self._id_map = {}
        imported = 0
        for p in self._iter_md_files():
            rel = str(p.relative_to(self.root)).replace("\\", "/")
            meta, _s, body_lines = parse_frontmatter(
                _normalize_lf(self._read_file(p)))
            body = "\n".join(body_lines).rstrip("\n")
            fid = str(meta.get("id", "") or "")[:64]
            if fid and self._entry_by_id(fid) is not None:
                self._id_map[fid] = rel
                continue
            if not body.strip():
                continue
            extra = dict(meta.get("metadata") or {}) \
                if isinstance(meta.get("metadata"), dict) else {}
            extra["_file"] = rel
            entry = self._mf._storage.add_memory(
                content=body[:_MAX_CONTENT],
                category=str(meta.get("category") or "general")[:256],
                tags=[str(t)[:128] for t in (meta.get("tags") or [])][:64],
                layer=str(meta.get("layer") or "") or None,
                metadata=extra,
            )
            self._mf._index.index_memory(
                entry.id, body[:_MAX_CONTENT],
                metadata={"category": str(meta.get("category")
                                          or "general")[:256]})
            imported += 1
            self._id_map[entry.id] = rel
            if not fid or fid != entry.id:
                # v6.9.15-bugfix：回写补 category/tags（此前纯 Markdown
                # 经 rebuild 后 frontmatter 只剩 id，字段信息丢失）
                self._rewrite_id(p, entry.id, meta_defaults={
                    "category": str(meta.get("category") or "general"),
                    "tags": [str(t) for t in (meta.get("tags") or [])],
                })
        self._save_map()
        return {"imported": imported, "deleted": deleted,
                "files": len(self._id_map)}

    # ---- 带坐标检索 ----

    def search(self, query: str, k: int = 10,
               snippet_lines: int = 5,
               use_embedding: bool = True) -> FileSearchResult:
        """检索：底座召回 + 文件坐标（path / start_line / end_line）。"""
        t0 = time.perf_counter()
        k = max(1, min(int(k) if isinstance(k, int) and k > 0 else 10, 100))
        recall = self._mf.search(query, max_results=k,
                                 use_embedding=use_embedding)
        refs: List[SnippetRef] = []
        for ch in recall.chunks:
            rel = self._id_map.get(ch.memory_id) \
                or (ch.metadata or {}).get("_file")
            if not rel:
                # 镜像外的记忆（未 mirror），跳过坐标但不丢弃命中
                refs.append(SnippetRef(
                    memory_id=ch.memory_id, path="", start_line=0,
                    end_line=0, snippet=ch.content, score=ch.relevance_score,
                    category=ch.category))
                continue
            # v6.9.20：rel 经 _safe_path 校验——越界 rel / 逃逸 symlink
            # 不再读工作区外文件，与 expand() 的校验口径统一
            p = self._safe_path(rel)
            if p is None or not p.exists():
                refs.append(SnippetRef(
                    memory_id=ch.memory_id, path=rel, start_line=0,
                    end_line=0, snippet=ch.content, score=ch.relevance_score,
                    category=ch.category))
                continue
            body_start, body = self._read_body(p)
            s, e = _best_lines(query, body, max(1, snippet_lines))
            refs.append(SnippetRef(
                memory_id=ch.memory_id, path=rel,
                start_line=body_start + s, end_line=body_start + e - 1,
                snippet="\n".join(body[s:e]),
                score=ch.relevance_score, category=ch.category))
        ms = (time.perf_counter() - t0) * 1000
        return FileSearchResult(refs=refs,
                                total_found=len(refs),
                                query_time_ms=round(ms, 2))

    def expand(self, path: str, line: int,
               before: int = 5, after: int = 25) -> Dict[str, Any]:
        """沿路径展开：以 line（绝对文件行号，与 search 坐标一致）为锚
        向前取 before 行、向后取 after 行。

        返回带绝对行号的窗口；行号越界时夹取到文件边界。
        """
        p = (self.root / path).resolve()
        # v6.9.15-bugfix：is_relative_to 按路径组件比较；此前 startswith
        # 字符串前缀匹配会被同级目录名（root="ws" 时 "ws-evil"）绕过
        if not p.is_relative_to(self.root) or not p.is_file():
            return {"error": f"路径不在工作区内或不存在: {path}"}
        text = self._read_file(p)
        _meta, body_start, body = parse_frontmatter(text)
        # line 传入的是绝对文件行号（与 search 返回一致）
        try:
            anchor_abs = int(line)
        except (TypeError, ValueError):
            return {"error": "行号必须是整数"}
        if not body:
            return {"error": "文件正文为空", "path": path,
                    "body_start_line": body_start}
        anchor = max(0, min(anchor_abs - body_start, len(body) - 1))
        s = max(0, anchor - max(0, int(before)))
        e = min(len(body), anchor + 1 + max(0, int(after)))
        window = [{"n": body_start + i, "text": body[i]}
                  for i in range(s, e)]
        return {
            "path": path, "window": window,
            "body_start_line": body_start,
            "body_total_lines": len(body),
            "has_more_before": s > 0,
            "has_more_after": e < len(body),
        }

    def close(self) -> None:
        self._save_map()


def open_file_workspace(mf, root: str) -> FileWorkspace:
    """便捷入口（MindForge.open_file_workspace 亦直接可用）。"""
    return FileWorkspace(root, mf)
