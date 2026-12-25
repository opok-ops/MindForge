# -*- coding: utf-8 -*-
"""MindForge 插件生态 v1（v6.9.25 初步版本，v6.9.27 安全加固）。

设计口径（诚实边界）：
- 插件 = 一个目录：manifest.json（声明）+ plugin.py（入口）。
  plugin.py 定义 ``setup(ctx)``，加载器 import 后调用一次。
- v1 钩子面（刻意收窄，先立契约再扩）：
  1. 词表注入：``ctx.add_synonym(term, [syns])`` / ``ctx.add_abbr(abbr, full)``
     ——注入后进入 QueryExpander，参与检索查询扩展（官方内置插件
     zh-business-pack 即第一个用例）。
  2. 事件订阅：``ctx.subscribe(event, callback)`` ——挂在 EventBus 上，
     目前可用事件以 EventBus.publish 实际发布的为准（memory_updated /
     memory_deleted 等）。
- 安全面（如实告知，不做过度承诺）：插件是**可信代码**，与一切
  Python 插件体系相同——加载即执行，没有沙箱。v1 提供的防线是：
  manifest 契约校验（缺字段 / api_version 不符拒绝加载）、目录白名单
  （仅内置 builtin/ 与用户插件目录，复用 CLI 路径校验体系）、单个插件
  加载失败有界隔离（记录原因继续加载其余，不拖垮主进程）。
  远程安装（拉取执行远程代码）v1 明确不做，registry 只做目录检索。
- 用户插件目录可用环境变量 ``MINDFORGE_PLUGINS_DIR`` 覆盖（测试/多实例）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PLUGIN_API_VERSION = 1

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")

MANIFEST_NAME = "manifest.json"
ENTRY_NAME = "plugin.py"

BUILTIN_PLUGINS_DIR = Path(__file__).resolve().parent / "builtin"

_REQUIRED_FIELDS = ("name", "version", "api_version", "description", "entry")


def user_plugins_dir() -> Path:
    """用户插件目录；MINDFORGE_PLUGINS_DIR 可覆盖（测试/多实例隔离）。"""
    override = os.environ.get("MINDFORGE_PLUGINS_DIR", "")
    if override:
        return Path(override)
    return Path.home() / ".mindforge" / "plugins"


@dataclass
class PluginManifest:
    name: str
    version: str
    api_version: int
    description: str
    entry: str
    author: str = ""


@dataclass
class DiscoveredPlugin:
    """一个被发现的插件目录（未必加载成功）。"""

    source: str                     # "builtin" | "user"
    dir: Path
    manifest: Optional[PluginManifest] = None
    error: Optional[str] = None     # 发现/校验失败原因（有界，不抛出）


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    source: str
    synonyms: Dict[str, List[str]] = field(default_factory=dict)
    abbr: Dict[str, str] = field(default_factory=dict)
    event_hooks: List[Tuple[str, Callable[[Dict[str, Any]], None]]] = (
        field(default_factory=list))
    logs: List[str] = field(default_factory=list)


@dataclass
class PluginRegistry:
    loaded: List[LoadedPlugin] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def expansion_vocab(self) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
        """把所有插件注入的词表合并（供 QueryExpander extra 参数）。"""
        syn: Dict[str, List[str]] = {}
        ab: Dict[str, str] = {}
        for p in self.loaded:
            for k, vs in p.synonyms.items():
                bucket = syn.setdefault(k, [])
                for v in vs:
                    if v not in bucket:
                        bucket.append(v)
            ab.update(p.abbr)
        return syn, ab


def parse_manifest(data: Any) -> PluginManifest:
    """manifest 契约校验。任何不符合立即 ValueError（有界拒绝加载）。"""
    if not isinstance(data, dict):
        raise ValueError("manifest 必须是 JSON 对象")
    missing = [f for f in _REQUIRED_FIELDS if f not in data]
    if missing:
        raise ValueError(f"manifest 缺少字段: {', '.join(missing)}")
    name = data["name"]
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            "插件 name 必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$（小写字母/数字开头）")
    for f in ("version", "description", "entry"):
        if not isinstance(data[f], str) or not data[f].strip():
            raise ValueError(f"manifest 字段 {f} 必须是非空字符串")
    if data["api_version"] != PLUGIN_API_VERSION:
        raise ValueError(
            f"api_version 不兼容：插件声明 {data['api_version']}，"
            f"宿主支持 {PLUGIN_API_VERSION}")
    entry = data["entry"]
    if entry != ENTRY_NAME:
        raise ValueError(f"v1 入口固定为 {ENTRY_NAME}，插件声明了 {entry}")
    return PluginManifest(
        name=name,
        version=data["version"],
        api_version=int(data["api_version"]),
        description=data["description"],
        entry=entry,
        author=str(data.get("author", "")),
    )


def _read_manifest(plugin_dir: Path) -> PluginManifest:
    mf_path = plugin_dir / MANIFEST_NAME
    if not mf_path.is_file():
        raise ValueError(f"缺少 {MANIFEST_NAME}")
    try:
        raw = json.loads(mf_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"manifest 读取/解析失败: {e}") from e
    return parse_manifest(raw)


def discover_plugins(extra_dirs: Optional[List[Path]] = None) -> List[DiscoveredPlugin]:
    """发现插件：内置 builtin/ + 用户目录 + 显式 extra_dirs（安装前预检用）。

    单个目录的问题只记录在 DiscoveredPlugin.error，不抛出——发现过程
    有界，坏插件不拖垮列表。
    """
    found: List[Dict[str, Any]] = [
        {"source": "builtin", "dir": BUILTIN_PLUGINS_DIR},
        {"source": "user", "dir": user_plugins_dir()},
    ]
    for d in (extra_dirs or []):
        found.append({"source": "extra", "dir": Path(d)})

    out: List[DiscoveredPlugin] = []
    for spec in found:
        root: Path = spec["dir"]
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            dp = DiscoveredPlugin(source=spec["source"], dir=child)
            try:
                dp.manifest = _read_manifest(child)
            except ValueError as e:
                dp.error = str(e)
            out.append(dp)
    return out


class _PluginContext:
    """传给插件 setup(ctx) 的能力句柄。v1 只暴露词表注入 + 事件订阅。"""

    def __init__(self, loaded: LoadedPlugin, bus: Any):
        self._loaded = loaded
        self._bus = bus
        self._loaded_logs: List[str] = []

    def add_synonym(self, term: str, synonyms: List[str]) -> None:
        if not isinstance(term, str) or not term.strip():
            raise ValueError("add_synonym: term 必须是非空字符串")
        if (not isinstance(synonyms, list) or not synonyms
                or not all(isinstance(s, str) and s.strip() for s in synonyms)):
            raise ValueError("add_synonym: synonyms 必须是非空字符串列表")
        bucket = self._loaded.synonyms.setdefault(term.strip(), [])
        for s in synonyms:
            if s not in bucket:
                bucket.append(s)

    def add_abbr(self, abbr: str, full: str) -> None:
        if (not isinstance(abbr, str) or not abbr.strip()
                or not isinstance(full, str) or not full.strip()):
            raise ValueError("add_abbr: 参数必须是非空字符串")
        self._loaded.abbr[abbr.strip().lower()] = full.strip()

    def subscribe(self, event: str, callback: Callable[[Dict[str, Any]], None]) -> None:
        if not isinstance(event, str) or not event.strip():
            raise ValueError("subscribe: event 必须是非空字符串")
        if not callable(callback):
            raise ValueError("subscribe: callback 必须可调用")
        self._loaded.event_hooks.append((event, callback))
        if self._bus is not None:
            self._bus.subscribe(event, callback)

    def log(self, message: str) -> None:
        # v1 的 log 不落地审计（避免插件刷日志污染 audit_log），只进
        # 加载报告（registry 展示）；后续版本如需审计再开。
        self._loaded.logs.append(str(message))


def load_plugins(bus: Any = None,
                 extra_dirs: Optional[List[Path]] = None) -> PluginRegistry:
    """加载全部发现的插件。失败插件记录进 registry.errors，不抛出。"""
    registry = PluginRegistry()
    for dp in discover_plugins(extra_dirs):
        if dp.error or dp.manifest is None:
            if dp.error:
                registry.errors.append(f"{dp.dir.name}: {dp.error}")
            continue
        loaded = LoadedPlugin(manifest=dp.manifest, source=dp.source)
        entry_path = dp.dir / dp.manifest.entry
        if not entry_path.is_file():
            registry.errors.append(f"{dp.manifest.name}: 入口 {ENTRY_NAME} 不存在")
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"mf_plugin_{dp.manifest.name}", entry_path)
            if spec is None or spec.loader is None:
                raise ValueError("无法构造 import spec")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            setup = getattr(module, "setup", None)
            if not callable(setup):
                raise ValueError("入口缺少 setup(ctx) 函数")
            setup(_PluginContext(loaded, bus))
            registry.loaded.append(loaded)
        except Exception as e:  # noqa: BLE001 —— 插件边界：任何异常都隔离
            registry.errors.append(f"{dp.manifest.name}: 加载失败 {type(e).__name__}: {e}")
    return registry


def _check_plugin_source_safety(src: Path, max_bytes: int,
                                max_files: int) -> Tuple[int, int]:
    """v6.9.27 (O7)：安装前遍历源目录，拒绝符号链接并限制体积/文件数。

    注意：``shutil.copytree(..., symlinks=False)`` 的语义是「跟随并复制链接
    指向的内容」，并不是拒绝符号链接——恶意包可通过指向外部敏感文件的
    symlink 把宿主机文件带进插件目录。因此必须在这里显式遍历逐项拒绝。
    """
    if src.is_symlink():
        raise ValueError(f"插件源目录本身是符号链接，已拒绝安装: {src}")
    file_count = 0
    total_bytes = 0
    for root, dirnames, filenames in os.walk(src, followlinks=False):
        # 先检查目录项（含 symlink 目录，防止目录 symlink 逃逸到外部）
        for name in list(dirnames) + list(filenames):
            entry = Path(root) / name
            if entry.is_symlink():
                raise ValueError(f"插件包内不允许符号链接（已拒绝）: {entry}")
        for name in filenames:
            fpath = Path(root) / name
            if not fpath.is_file():
                raise ValueError(f"插件包含非普通文件（已拒绝）: {fpath}")
            file_count += 1
            if file_count > max_files:
                raise ValueError(
                    f"插件文件数超过上限（{file_count} > {max_files}）")
            try:
                total_bytes += fpath.stat().st_size
            except OSError as e:
                raise ValueError(f"无法读取插件文件大小: {fpath} ({e})") from e
            if total_bytes > max_bytes:
                raise ValueError(
                    f"插件包体积超过上限（{total_bytes} > {max_bytes} 字节）")
    return file_count, total_bytes


def install_plugin(src_dir: Path, dest_root: Optional[Path] = None,
                   *, max_bytes: int = 20 * 1024 * 1024,
                   max_files: int = 200) -> Path:
    """把插件目录安装进用户插件目录（校验 manifest 与包安全后才复制）。

    v6.9.27 (O7)：安装前显式遍历拒绝一切符号链接，并限制包体积（默认
    ≤20MB）与文件数（默认 ≤200），均可由 ``max_bytes`` / ``max_files``
    关键字参数覆盖。保留原有 manifest 契约校验。
    """
    src = Path(src_dir)
    if not src.is_dir():
        raise ValueError(f"插件源目录不存在: {src}")
    manifest = _read_manifest(src)
    if not (src / manifest.entry).is_file():
        raise ValueError(f"插件缺少入口 {ENTRY_NAME}")
    _check_plugin_source_safety(src, int(max_bytes), int(max_files))
    root = dest_root or user_plugins_dir()
    root.mkdir(parents=True, exist_ok=True)
    dest = root / manifest.name
    if dest.exists():
        raise ValueError(f"插件已存在（先 uninstall 再安装）: {dest}")
    # manifest 与安全预检均已通过后才复制（源中已确认无任何符号链接，
    # 这里的 symlinks=False 只是防御复制瞬间新增链接的兜底）。
    shutil.copytree(src, dest, symlinks=False)
    return dest


def uninstall_plugin(name: str, dest_root: Optional[Path] = None) -> Path:
    """卸载用户插件。内置插件不可卸载（builtin 是随包分发的官方件）。"""
    if not isinstance(name, str) or not _NAME_RE.match(name or ""):
        raise ValueError("插件名不合法")
    root = dest_root or user_plugins_dir()
    target = root / name
    if not target.is_dir():
        raise ValueError(f"未安装该插件: {name}")
    if target.resolve().is_relative_to(BUILTIN_PLUGINS_DIR.resolve()):
        raise ValueError("内置插件不可卸载")
    shutil.rmtree(target)
    return target


def create_plugin_scaffold(name: str, out_root: Path) -> Path:
    """生成插件脚手架（manifest + setup 模板），返回目录。"""
    if not _NAME_RE.match(name or ""):
        raise ValueError(
            "插件名必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$（如 zh-finance-pack）")
    dest = Path(out_root) / name
    if dest.exists():
        raise ValueError(f"目录已存在: {dest}")
    dest.mkdir(parents=True)
    (dest / MANIFEST_NAME).write_text(json.dumps({
        "name": name,
        "version": "0.1.0",
        "api_version": PLUGIN_API_VERSION,
        "description": f"{name} 插件（脚手架，改我）",
        "entry": ENTRY_NAME,
        "author": "",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (dest / ENTRY_NAME).write_text(
        '# -*- coding: utf-8 -*-\n'
        '"""' + name + ' 插件入口（脚手架）。\n\n'
        '可用能力（v1）：ctx.add_synonym(term, [同义词]) / ctx.add_abbr(缩写, 全称)\n'
        '/ ctx.subscribe(event, callback) / ctx.log(msg)\n'
        '"""\n\n\n'
        'def setup(ctx):\n'
        '    ctx.add_synonym("示例词", ["同义甲", "同义乙"])\n'
        '    ctx.log("脚手架插件加载成功")\n',
        encoding="utf-8")
    return dest
