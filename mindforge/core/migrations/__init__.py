"""
MindForge v6.7.6 版本化迁移脚本包（F2）。

脚本命名：000N_<desc>.up.sql / 000N_<desc>.down.sql
加载方式：StorageEngine 通过 importlib.resources.files(
    "mindforge.core.migrations") 读取，源码树与 wheel 内行为一致。
"""

__all__ = []
