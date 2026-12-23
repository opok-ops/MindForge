# -*- coding: utf-8 -*-
"""Memrizon 插件生态（v1）。

公开面：
- loader.parse_manifest / discover_plugins / load_plugins / install_plugin /
  uninstall_plugin / create_plugin_scaffold
- 内置官方插件随包分发在 builtin/ 下（首个：zh-business-pack 中文业务词包）

用法（插件作者）：见 docs/PLUGIN_SDK.md；`MindForge plugin create` 可生成
脚手架。
"""

from mindforge.plugins.loader import (  # noqa: F401
    PLUGIN_API_VERSION,
    PluginManifest,
    PluginRegistry,
    create_plugin_scaffold,
    discover_plugins,
    install_plugin,
    load_plugins,
    parse_manifest,
    uninstall_plugin,
    user_plugins_dir,
)
