"""MindForge 备份保留与轮转策略（纯标准库实现，v6.9.28 Y5）。

本模块不 import ``mindforge.py`` 或任何 facade 层对象，避免循环依赖，
可直接被 CLI、storage 或外部运维脚本调用。

安全铁律：
1. 只处理 ``directory`` **直属的普通文件**（用 ``os.lstat`` + ``stat.S_ISREG``
   判断）：符号链接（包括指向普通文件的 symlink）与子目录一律跳过，绝不跟随；
2. ``keep < 1``（或非整数 / bool）抛 ``ValueError``——绝不提供一把删光所有备份的能力；
3. 默认 ``include_cold=False`` 时跳过一切冷备份产物（名称含 ``pre-restore-cold``
   或点开头的隐藏文件/目录）；即便 ``include_cold=True`` 也只处理普通文件，
   冷备份目录本身永远不会被删除；
4. 默认只匹配 MindForge 自身备份文件命名白名单：
   - ``memory_backup_*.db``（``StorageEngine.create_backup`` / ``db-backup``）
   - ``mindforge_backup_*.zip``（``MindForge.backup`` 默认输出名）
   绝不使用裸 ``*`` 匹配；自定义 ``pattern`` 也不得包含路径分隔符或纯 ``*``。

返回契约（dict）：
    {
        "deleted": [str, ...],     # 已删除路径；dry_run=True 时为「拟删除」路径
        "kept_count": int,         # 处理后仍保留（dry_run 下为预计将保留）的匹配备份数
        "dry_run": bool,
        "success": bool,           # errors 为空即 True（删除失败不会假报全成功）
        "errors": [{"path": str, "error": str}, ...],
    }
"""
from __future__ import annotations

import fnmatch
import stat
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

__all__ = ["rotate_backups", "DEFAULT_BACKUP_PATTERNS"]

# MindForge 自身备份文件命名白名单（按 mtime 最新优先保留 keep 份）
DEFAULT_BACKUP_PATTERNS: Tuple[str, ...] = (
    "memory_backup_*.db",
    "mindforge_backup_*.zip",
)


def _normalize_patterns(pattern: Optional[str]) -> Tuple[str, ...]:
    if pattern is None:
        return DEFAULT_BACKUP_PATTERNS
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("pattern 必须是非空 glob 字符串")
    pat = pattern.strip()
    if pat in ("*", "*.*") or "/" in pat or "\\" in pat:
        raise ValueError(f"pattern 过于宽泛或含路径分隔符，已拒绝: {pat!r}")
    return (pat,)


def _is_cold_name(name: str) -> bool:
    return "pre-restore-cold" in name or name.startswith(".")


def rotate_backups(
    directory: Union[str, Path],
    pattern: Optional[str] = None,
    keep: int = 10,
    older_than_days: Optional[float] = None,
    include_cold: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """轮转 ``directory`` 直属的 MindForge 备份文件，保留最新 ``keep`` 份。

    参数：
        directory: 备份目录（必须为普通目录；不存在时视为 0 份备份正常返回）。
        pattern: 可选单文件名 glob 白名单（如 ``"memory_backup_*.db"``）；None 用默认白名单。
        keep: 至少保留的最新备份份数，必须 >= 1，否则抛 ``ValueError``。
        older_than_days: 可选年龄门槛（天）。None 表示超出 keep 即清理；设定数值时，
            仅同时满足「排在最新 keep 份之后」且 ``mtime`` 早于阈值的文件才会被清理。
        include_cold: 默认 False，不碰冷备份文件；True 时仍只处理普通文件。
        dry_run: True 时只计算拟删除列表，不实际删除磁盘文件。

    排序依据：优先按文件 ``mtime`` 降序（新→旧），mtime 相同时按文件名降序保证确定性。
    删除失败（OSError 等）记入返回值的 ``errors`` 并置 ``success=False``，继续处理其余项，
    不抛异常中断；此时 ``kept_count`` 按实际仍在磁盘的匹配文件数计算。
    """
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise ValueError(f"keep 必须是 >= 1 的整数（禁止删光所有备份），收到: {keep!r}")
    if older_than_days is not None:
        if isinstance(older_than_days, bool) or not isinstance(older_than_days, (int, float)):
            raise ValueError("older_than_days 必须是 >= 0 的数值或 None")
        if not (older_than_days >= 0):
            raise ValueError("older_than_days 必须 >= 0")

    patterns = _normalize_patterns(pattern)
    dir_path = Path(directory).expanduser()
    dry = bool(dry_run)

    if not dir_path.exists():
        return {"deleted": [], "kept_count": 0, "dry_run": dry, "success": True, "errors": []}
    if not dir_path.is_dir():
        raise ValueError(f"备份路径不是目录: {dir_path}")

    # 用 lstat 收集普通非符号链接文件的 (mtime, name, Path)，不跟随任何 symlink
    candidates: List[Tuple[float, str, Path]] = []
    for entry in dir_path.iterdir():
        name = entry.name
        if not any(fnmatch.fnmatchcase(name, pat) for pat in patterns):
            continue
        if not include_cold and _is_cold_name(name):
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            # 目录、符号链接、设备文件、FIFO 等一律跳过
            continue
        candidates.append((st.st_mtime, name, entry))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    # 前 keep 份天然不在 tail 中，永不会被清理
    tail = candidates[keep:]

    now = time.time()
    age_cutoff = None if older_than_days is None else now - float(older_than_days) * 86400.0

    deleted: List[str] = []
    errors: List[Dict[str, str]] = []
    deleted_count = 0

    for _mtime, _name, fpath in tail:
        if age_cutoff is not None and _mtime > age_cutoff:
            continue
        if dry:
            deleted.append(str(fpath))
            deleted_count += 1
            continue
        try:
            fpath.unlink()
            deleted.append(str(fpath))
            deleted_count += 1
        except OSError as exc:
            errors.append({"path": str(fpath), "error": str(exc)})

    # dry_run 时 deleted_count 为拟删数，kept_count 为预计留存数；实际模式为真实留存数
    kept_count = len(candidates) - deleted_count

    return {
        "deleted": deleted,
        "kept_count": kept_count,
        "dry_run": dry,
        "success": len(errors) == 0,
        "errors": errors,
    }
