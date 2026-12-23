# -*- coding: utf-8 -*-
"""v6.9.4 打包完整性回归：mindforge.dashboard 必须随 wheel 发布。

背景（F1）：pyproject.toml 的 [tool.setuptools].packages 自 v6.8.0 起就
漏掉 ``mindforge.dashboard`` —— /dashboard 控制台壳只在源码安装下可用，
pip 安装后访问 /dashboard 与 /dashboard/3d 均返回 404。本文件做两类对账：

1. 静态对账：源码树里所有 mindforge.* 常规子包都必须出现在 packages
   列表（防止以后新增子包再漏）；
2. 构建对账：实际构建一次 wheel，断言 mindforge/dashboard/*.py 与
   page3d.py 在 wheel 内（仅当 build 包可用时执行）。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import mindforge.core.version as core_version

# tomllib 仅 Python 3.11+；3.10 回退 tomli，两者皆无则跳过 TOML 对账。
try:
    import tomllib as _toml  # Python 3.11+
    _HAS_TOML = True
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as _toml  # Python 3.10 兜底
        _HAS_TOML = True
    except ModuleNotFoundError:
        _toml = None
        _HAS_TOML = False

_PKG_ROOT = Path(core_version.__file__).resolve().parent.parent  # .../mindforge
_PYPROJECT = _PKG_ROOT.parent / "pyproject.toml"

_EXPECTED_VERSION = "6.9.26"


def _discover_subpackages() -> set[str]:
    found = set()
    for child in _PKG_ROOT.iterdir():
        if child.is_dir() and (child / "__init__.py").is_file() \
                and not child.name.startswith("_"):
            found.add(f"mindforge.{child.name}")
    return found


@unittest.skipUnless(_HAS_TOML, "无 tomllib/tomli 可用（Python <3.11 且未装 tomli）")
class TestPyprojectPackageCoverage(unittest.TestCase):
    """pyproject packages 必须覆盖源码树全部 mindforge 子包。"""

    def test_pyproject_exists_and_parses(self):
        self.assertTrue(_PYPROJECT.is_file(),
                        "pyproject.toml 应位于仓库根目录")
        with _PYPROJECT.open("rb") as fh:
            data = _toml.load(fh)
        self.assertIn("tool", data)

    def test_all_mindforge_subpackages_listed(self):
        with _PYPROJECT.open("rb") as fh:
            packages = set(_toml.load(fh)["tool"]["setuptools"]["packages"])
        missing = _discover_subpackages() - packages
        self.assertEqual(
            missing, set(),
            f"pyproject.toml packages 漏掉的 mindforge 子包（F1 回归）：{sorted(missing)}")

    def test_dashboard_package_is_listed(self):
        # 明确锁定 F1 的直接受害者
        with _PYPROJECT.open("rb") as fh:
            packages = _toml.load(fh)["tool"]["setuptools"]["packages"]
        self.assertIn("mindforge.dashboard", packages)

    def test_dashboard_modules_exist_in_source(self):
        self.assertTrue((_PKG_ROOT / "dashboard" / "__init__.py").is_file())
        self.assertTrue((_PKG_ROOT / "dashboard" / "page.py").is_file())
        self.assertTrue((_PKG_ROOT / "dashboard" / "page3d.py").is_file())
        src = (_PKG_ROOT / "dashboard" / "page3d.py").read_text(encoding="utf-8")
        self.assertIn("def render_dashboard3d_page", src)


class TestVersionTruth(unittest.TestCase):
    """v6.9.4 版本真值收敛。"""

    def test_core_version(self):
        self.assertEqual(core_version.__version__, _EXPECTED_VERSION)
        self.assertEqual(core_version.VERSION_INFO, (6, 9, 26))


try:
    import build  # noqa: F401  # 构建对账可选依赖
    _HAS_BUILD = True
except ImportError:  # pragma: no cover
    _HAS_BUILD = False


@unittest.skipUnless(_HAS_BUILD, "python-build 未安装，跳过构建对账")
class TestWheelContents(unittest.TestCase):
    """实际构建 wheel，断言 dashboard 包进入产物。"""

    def test_wheel_contains_dashboard_and_plugins(self):
        import tempfile
        import zipfile
        from build import ProjectBuilder

        with tempfile.TemporaryDirectory() as td:
            builder = ProjectBuilder(str(_PKG_ROOT.parent))
            wheel = builder.build("wheel", td)
            names = set(zipfile.ZipFile(wheel).namelist())
        self.assertTrue(
            "mindforge/dashboard/__init__.py" in names
            or "mindforge/dashboard/page3d.py" in names,
            "wheel 内缺失 mindforge/dashboard（F1 回归）")
        self.assertTrue(
            any(n.endswith("dashboard/page3d.py") for n in names),
            "wheel 内缺失 dashboard/page3d.py")
        # v6.9.26 插件生态随包分发回归：manifest.json 与入口 plugin.py 都
        # 必须进 wheel（package-data 漏配 plugin.py 时，wheel 安装用户加载
        # 内置插件会「入口不存在」，词表注入钩子整体失效——源码安装看不出，
        # 只有真构建才能抓到）。
        self.assertIn("mindforge/plugins/registry.json", names,
                      "wheel 内缺失 plugins/registry.json")
        self.assertIn(
            "mindforge/plugins/builtin/zh-business-pack/manifest.json", names,
            "wheel 内缺失内置插件 manifest")
        self.assertIn(
            "mindforge/plugins/builtin/zh-business-pack/plugin.py", names,
            "wheel 内缺失内置插件入口 plugin.py（package-data 需含 "
            "builtin/*/plugin.py）")


if __name__ == "__main__":
    unittest.main()
