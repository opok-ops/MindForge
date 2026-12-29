"""
MindForge 默认文件系统路径（v5.6.5 P2 #18）

统一 CLI 与 MCP 两个入口的默认数据库位置，消除此前 CLI 用 cwd 相对的
``./data/memory.db``、MCP 用 ``~/.MindForge/data/store/memory.db`` 导致的
“同一份数据在不同入口看不到”的问题。

解析优先级：
1. 环境变量 ``MINDFORGE_DB_PATH``（显式指定，最高优先级）；
2. 跨 cwd 稳定的用户级目录 ``~/.MindForge/data/store/memory.db``。

注意：``core.storage.StorageEngine`` / ``core.types.MemoryConfig`` 的库级默认
仍是 ``./data/memory.db``（文档化的库用法，不在本次入口统一范围内改动）；
本模块只统一**应用入口**（CLI / MCP）的默认值。
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import BinaryIO, Iterator, Optional, TextIO, Union
from urllib.parse import quote

#: 当入口未显式指定数据库、也未设置环境变量时使用的用户级默认目录（相对 home）。
_DEFAULT_DB_REL = (".MindForge", "data", "store")
_DEFAULT_DB_NAME = "memory.db"


def _open_private_fd(path: Union[str, os.PathLike]) -> int:
    """以 0600 权限创建/打开文件，并在写入任何内容前收紧权限（POSIX）。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    try:
        if os.name != "nt" and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def open_private_binary_file(path: Union[str, os.PathLike]) -> Iterator[BinaryIO]:
    """打开二进制可写文件对象：内容落盘前权限已是 0600（覆盖旧文件同样先收紧）。"""
    fd = _open_private_fd(path)
    with os.fdopen(fd, "wb") as f:
        yield f


@contextlib.contextmanager
def open_private_text_file(
    path: Union[str, os.PathLike], encoding: str = "utf-8", newline: Optional[str] = None
) -> Iterator[TextIO]:
    """打开文本可写文件对象：内容落盘前权限已是 0600，支持 newline 透传（CSV 用）。"""
    fd = _open_private_fd(path)
    with os.fdopen(fd, "w", encoding=encoding, newline=newline) as f:
        yield f


def write_private_text(
    path: Union[str, os.PathLike], text: str, encoding: str = "utf-8"
) -> None:
    with open_private_text_file(path, encoding=encoding) as f:
        f.write(text)


def default_data_dir() -> Path:
    """返回用户级默认数据目录（必要时创建）。"""
    root = Path(os.path.expanduser("~")).joinpath(*_DEFAULT_DB_REL)
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_default_db_path() -> str:
    """返回入口层默认数据库路径。

    优先采用 ``MINDFORGE_DB_PATH`` 环境变量；否则返回
    ``~/.MindForge/data/store/memory.db``（绝对路径，与当前工作目录无关）。
    """
    env = os.environ.get("MINDFORGE_DB_PATH", "").strip()
    if env:
        return env
    return str(default_data_dir() / _DEFAULT_DB_NAME)


def env_encrypt_derived() -> bool:
    """v6.7.6 F5：读取派生数据加密开关环境变量（默认关闭）。

    接受 1/true/yes/on（大小写与首尾空白不敏感）；其他值一律视为 False。
    门面构造参数显式指定时优先于本环境变量。
    """
    return os.environ.get("MINDFORGE_ENCRYPT_DERIVED", "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def resolve_key_file(db_path: str, key_file: Optional[str] = None) -> str:
    if key_file:
        return str(Path(key_file).expanduser())
    default = Path(db_path).expanduser().parent / ".key"
    if default.exists():
        return str(default)
    legacy = Path.cwd() / "data" / ".key"
    if legacy.exists():
        return str(legacy)
    return str(default)


def database_is_encrypted(db_path: str) -> bool:
    path = Path(db_path).expanduser()
    if not path.is_file():
        return False
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute(
                "SELECT encrypted, ciphertext FROM memories "
                "WHERE encrypted = 1 OR ciphertext IS NOT NULL LIMIT 1"
            ).fetchone()
    except sqlite3.Error as exc:
        raise ValueError(f"无法安全检查数据库加密状态: {db_path}: {exc}") from exc
    return row is not None


def encryption_config(db_path: str, key_file: Optional[str] = None) -> tuple:
    resolved = resolve_key_file(db_path, key_file)
    encrypted = Path(resolved).is_file() or database_is_encrypted(db_path)
    return resolved, encrypted
