# -*- coding: utf-8 -*-
"""核心静态端口契约（v6.9.27 O10 渐进分层解耦）。

本模块只用 ``typing.Protocol`` 描述 ``core`` 门面依赖的最小能力面，
供静态类型检查（mypy / pyright）与新人阅读边界使用：

- **不加 ``@runtime_checkable``，不做 ``isinstance`` 强校验**——避免给
  ``StorageEngine`` 等既有类强加签名断言或在运行时改变其行为；
- **不反向 import 重模块**（仅依赖标准库 typing 类型），因此可被任何
  模块无循环风险地引用；运行时仍按鸭子类型传参。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple


class StoragePort(Protocol):
    """存储引擎最小能力契约（仅静态类型参考，非运行时约束）。"""

    db_path: str

    def add_memory(
        self,
        content: str,
        category: str = "general",
        tags: Optional[List[str]] = None,
        privacy: Any = None,
        importance: Any = None,
        memory_type: Any = None,
        layer: Any = None,
        source_session: str = "",
        source_agent: str = "",
        **kwargs: Any,
    ) -> Any:
        ...

    def get_memory(self, memory_id: str, actor: str = "",
                   session_id: str = "") -> Optional[Any]:
        ...

    def list_memories(self, category: Optional[str] = None,
                      layer: Any = None, limit: int = 100,
                      offset: int = 0) -> List[Any]:
        ...

    def count_memories(self, category: Optional[str] = None,
                       layer: Any = None) -> int:
        ...

    def close(self) -> None:
        ...


class IndexPort(Protocol):
    """内存/二级索引最小能力契约（静态参考）。"""

    def index_memory(self, doc_id: str, text: str,
                     metadata: Optional[Dict[str, Any]] = None) -> Any:
        ...

    def remove_memory(self, doc_id: str) -> Any:
        ...


class PluginRegistryPort(Protocol):
    """插件加载结果最小能力契约（词表合并 + 加载报告）。"""

    loaded: List[Any]
    errors: List[str]

    def expansion_vocab(self) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
        ...


class EventBusPort(Protocol):
    """事件总线最小能力契约（订阅 + 发布，静态参考）。"""

    def subscribe(self, event: str,
                  callback: Callable[[Dict[str, Any]], None]) -> Any:
        ...

    def publish(self, event: str, data: Optional[Dict[str, Any]] = None,
                sync: bool = False) -> Dict[str, Any]:
        ...
