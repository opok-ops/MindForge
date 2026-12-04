# -*- coding: utf-8 -*-
"""MindForge Dashboard（v6.8.0 新增）

本地只读 Web 控制台：自包含单页 HTML，经 REST API 服务，
浏览器访问 ``/dashboard`` 查看 / 检索本机记忆库。

- 壳与数据分离：HTML 壳不含记忆数据，数据经已认证的
  ``/api/dashboard`` 与 ``/api/search`` 拉取；
- XSS 双保险：页面 JS 全 ``textContent`` 渲染 + 严格 CSP；
- 只读：仅实现 GET，不影响 REST 写端点与 MINDFORGE_READONLY 语义。
"""
from mindforge.dashboard.page import render_dashboard_page, DASHBOARD_CSP

__all__ = ["render_dashboard_page", "DASHBOARD_CSP"]
