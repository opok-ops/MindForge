# -*- coding: utf-8 -*-
"""v5.7.5 发布治理回归测试

覆盖 v5.7.5 修复的发布治理问题（对应外部审查指出的「版本与发布真实性」缺口）：

  P0-01 README 重写丢失 HMAC_XOR 迁移提示（`EXPERIMENTAL_HMAC_XOR` 与
        「降级加密」），导致 tests/test_v557_webhook_sig_export.py 回归失败，
        v5.7.3 发布时测试套件实际未全绿；
  P0-02 版本号漂移：v5.7.3 已发版，官网仍停在 v5.7.2 / 751 测试，
        文档一致性守卫（scripts/check_docs_consistency.py）8 项不一致；
  P0-03 README 架构图重写后丢失版本标题行，守卫架构图断言失配；
  P0-04 版本号兜底（cli/main.py、mcp/server.py）与 pyproject.toml
        未随 core/version.py 真值同步。

本轮验证方式：不重启完整守卫（CI 已跑），而是直接断言版本真值
在各处的投影一致，并把 CHANGELOG 声明的全量测试数作为官网测试数
的唯一对照源（CI 的守卫再校验官网 == pytest 实际收集数，形成闭环）。
"""

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


import mindforge.core.version as core_version
from scripts import release

_REPO = Path(__file__).resolve().parent.parent
_VERSION = core_version.__version__


def _read(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# P0-04 版本号真值唯一源
# --------------------------------------------------------------------------
class TestVersionTruth(unittest.TestCase):
    """版本号真值必须收敛在 core/version.py，且各处投影一致。"""

    def test_core_version_matches_release(self):
        # 版本推进时必须一并更新此处的钉值（与 test_v568_fixes 的
        # _EXPECTED_VERSION 同一约定：让「忘记 bump 版本」在测试里显形）。
        self.assertEqual(core_version.__version__, "6.9.29")
        self.assertEqual(core_version.VERSION_INFO, (6, 9, 29))

    def test_pyproject_matches_core_version(self):
        # v5.8.13 起 pyproject 不再写死静态版本：
        # dynamic = ["version"] + [tool.setuptools.dynamic] attr 指向唯一真值
        pyproject = _read("pyproject.toml")
        m = re.search(r'^dynamic\s*=\s*\["version"\]\s*$', pyproject, re.M)
        self.assertIsNotNone(m, "pyproject.toml 未声明 dynamic version")
        m = re.search(r'version\s*=\s*\{attr\s*=\s*"([^"]+)"\}', pyproject)
        self.assertIsNotNone(m, "pyproject.toml 缺少 dynamic attr")
        self.assertEqual(
            m.group(1), "mindforge.core.version.__version__",
            "pyproject dynamic attr 未指向版本唯一真值")

    def test_cli_and_mcp_import_single_version_source(self):
        # v5.8.13 起已移除 cli/mcp 的硬编码版本兜底（P0-04 根治）：
        # 统一从 mindforge.core.version 导入，且不得再出现兜底字面量。
        for rel in ("mindforge/cli/main.py", "mindforge/mcp/server.py"):
            src = _read(rel)
            self.assertIn(
                "from mindforge.core.version import __version__", src,
                f"{rel} 未从唯一真值导入 __version__")
            literals = re.findall(
                r'__version__\s*=\s*["\']([^"\']+)["\']', src)
            self.assertFalse(
                literals, f"{rel} 不应再含硬编码版本兜底字面量：{literals}")

    def test_test_expectation_matches_truth(self):
        src = _read("tests/test_v568_fixes.py")
        m = re.search(r'_EXPECTED_VERSION\s*=\s*"([^"]+)"', src)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), _VERSION)


# --------------------------------------------------------------------------
# P0-03 / P0-01 README 文档
# --------------------------------------------------------------------------
class TestReadmeDocs(unittest.TestCase):
    """README 徽章、架构图版本标题与 HMAC_XOR 迁移提示。"""

    def test_readme_badge_matches_truth(self):
        self.assertIn(f"version-{_VERSION}-green.svg", _read("README.md"))
        self.assertIn(f"version-{_VERSION}-green.svg", _read("README.zh-CN.md"))

    def test_readme_architecture_title_has_version(self):
        readme = _read("README.md")
        # 与 scripts/check_docs_consistency.py 的架构图断言同一正则
        arch = re.findall(r"MindForge v([\d.]+)\s*[│|]", readme)
        self.assertEqual(sorted(set(arch)), [_VERSION],
                         "README 架构图缺少版本标题行（P0-03）")

    def test_readme_hmac_xor_notice_present(self):
        # 回归：README 重写丢失精确标志名与中文说明，导致
        # tests/test_v557_webhook_sig_export.py 失败（P0-01）
        content = _read("README.md")
        self.assertIn("EXPERIMENTAL_HMAC_XOR", content)
        self.assertIn("降级加密", content)


# --------------------------------------------------------------------------
# P0-02 官网数字一致性
# --------------------------------------------------------------------------
class TestWebsiteConsistency(unittest.TestCase):
    """官网 index.html 的版本与测试数必须与真值 / CHANGELOG 一致。"""

    def test_website_version_spots_match_truth(self):
        index = _read("website/index.html")
        self.assertIn(f'"softwareVersion": "{_VERSION}"', index)
        self.assertIn(f'class="brand-ver">v{_VERSION}<', index)
        self.assertIn(f"Successfully installed mindforge-memory-{_VERSION}", index)
        self.assertIn(f"敲到 v{_VERSION}</h2>", index)
        # hero 徽标：排除 v6 路线图 chip-badge 块后必须命中当前版本
        hero = []
        for chunk in index.split('class="hero-badge"')[1:]:
            chunk = chunk[:400]
            if "chip-badge" in chunk:
                continue
            m = re.search(r"<b>v([\d.]+)</b>", chunk)
            if m:
                hero.append(m.group(1))
        self.assertEqual(sorted(set(hero)), [_VERSION])
        # 更新日志导语「从 vX 到 vY」
        intro = re.findall(r"从 v[\d.]+ 到 v([\d.]+)，", index)
        self.assertEqual(sorted(set(intro)), [_VERSION])

    def _changelog_declared_test_count(self) -> str:
        changelog = _read("CHANGELOG.md")
        # 取当前版本条目内的「全量 NNN 项通过」
        sec = changelog.split(f"## [{_VERSION}] - ", 1)[1]
        sec = sec.split("\n## [", 1)[0]
        m = re.search(r"全量\s*\**(\d+)\**\s*项.*?通过", sec)
        self.assertIsNotNone(
            m, "CHANGELOG v%s 条目缺少「全量 NNN 项通过」" % _VERSION)
        return m.group(1)

    def test_website_test_count_spots_consistent(self):
        want = self._changelog_declared_test_count()
        index = _read("website/index.html")
        spots = {
            "JSON-LD": re.findall(r'"testCount"\s*:\s*(\d+)', index),
            "统计卡": re.findall(
                r'class="stat-num">(\d+)</div><div class="stat-lbl">测试用例<',
                index),
            "开发者统计": re.findall(
                r'class="about-stat"><b>(\d+)</b><span>测试用例全绿<', index),
            "开发者正文": re.findall(r'(\d+) 个测试用例全部通过', index),
            "架构说明": re.findall(
                r'项目维护\s*<b class="hl">(\d+)</b>\s*个测试用例', index),
        }
        for k, v in spots.items():
            self.assertEqual(len(v), 1, f"官网「{k}」测试用例数不唯一：{v}")
            self.assertEqual(v[0], want,
                             f"官网「{k}」={v[0]}，CHANGELOG 声明 {want}")
        self.assertEqual(len({v[0] for v in spots.values()}), 1)

    def test_website_changelog_latest_is_575(self):
        index = _read("website/index.html")
        entries = []
        for am in re.finditer(
                r'<article class="cl-item[^"]*reveal">(.*?)</article>',
                index, re.S):
            blk = am.group(1)
            vm = re.search(r'class="cl-ver">v([\d.]+)<', blk)
            dm = re.search(r'class="cl-date">([\d-]+)<', blk)
            if vm and dm:
                entries.append((vm.group(1), dm.group(1), "cl-kind-latest" in blk))
        self.assertTrue(entries, "官网更新日志解析不到条目")
        # 首条必须是 v5.7.5 且带「最新」标记，且全页仅一条
        self.assertEqual(entries[0][0], _VERSION,
                         f"官网更新日志首条应为 v{_VERSION}")
        self.assertTrue(entries[0][2], "首条更新日志缺少 cl-kind-latest 标记")
        self.assertEqual(len([1 for _, _, latest in entries if latest]), 1)

    def test_website_changelog_dates_match_changelog(self):
        changelog = _read("CHANGELOG.md")
        sections = dict(
            re.findall(r"^## \[(\d+\.\d+\.\d+)\] - (\d{4}-\d{2}-\d{2})\s*$",
                       changelog, re.M))
        index = _read("website/index.html")
        for am in re.finditer(
                r'<article class="cl-item[^"]*reveal">(.*?)</article>',
                index, re.S):
            vm = re.search(r'class="cl-ver">v([\d.]+)<', am.group(1))
            dm = re.search(r'class="cl-date">([\d-]+)<', am.group(1))
            if vm and dm:
                self.assertEqual(
                    sections.get(vm.group(1)), dm.group(1),
                    f"官网 v{vm.group(1)} 日期 {dm.group(1)} 与 CHANGELOG 不一致")


# --------------------------------------------------------------------------
# CHANGELOG 顶部条目
# --------------------------------------------------------------------------
class TestChangelog(unittest.TestCase):
    def test_changelog_top_entry_is_575(self):
        changelog = _read("CHANGELOG.md")
        head = changelog.split("## [", 1)[1]
        self.assertTrue(head.startswith(f"{_VERSION}] - "),
                        f"CHANGELOG 首条应为 v{_VERSION}")
        # 版本必须按严格降序排列（v5.7.3 应紧跟其后）
        versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
        nums = [tuple(int(x) for x in v.split(".")) for v in versions]
        self.assertEqual(nums, sorted(nums, reverse=True),
                         "CHANGELOG 版本条目未按降序排列")


class TestReleaseTooling(unittest.TestCase):
    def _write_bump_fixture(self, root: Path) -> None:
        files = {
            release.VERSION_FILE: '__version__: str = "6.7.6"\nVERSION_INFO: Tuple[int, int, int] = (6, 7, 6)\n',
            release.WEBSITE: '"softwareVersion": "6.7.6"\n"testCount": 1547\n',
            "README.md": "v6.7.6 1,547 tests in the suite\n",
            "README.zh-CN.md": "v6.7.6 1547 项测试的完整套件\n",
            "CITATION.cff": "version: 6.7.6\n",
        }
        for rel in release.PIN_TEST_FILES:
            files[rel] = '"6.7.6" (6, 7, 6)\n'
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def test_bump_without_count_preserves_test_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_bump_fixture(root)
            with mock.patch.object(release, "ROOT", root):
                release.apply_bump("6.7.6", "6.7.6", 0)
            self.assertIn('"testCount": 1547', (root / release.WEBSITE).read_text(encoding="utf-8"))
            self.assertIn("1,547 tests in the suite", (root / "README.md").read_text(encoding="utf-8"))
            self.assertIn("1547 项测试的完整套件", (root / "README.zh-CN.md").read_text(encoding="utf-8"))
            version_src = (root / release.VERSION_FILE).read_text(encoding="utf-8")
            self.assertIn('"6.7.6"', version_src)
            self.assertIn("(6, 7, 6)", version_src)

    def test_bump_with_count_updates_all_current_spots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_bump_fixture(root)
            with mock.patch.object(release, "ROOT", root):
                release.apply_bump("6.7.6", "6.7.6", 1600)
            self.assertIn('"testCount": 1600', (root / release.WEBSITE).read_text(encoding="utf-8"))
            self.assertIn("1,600 tests in the suite", (root / "README.md").read_text(encoding="utf-8"))
            self.assertIn("1600 项测试的完整套件", (root / "README.zh-CN.md").read_text(encoding="utf-8"))

    def test_reportlab_pin_respects_python_310_compatibility(self):
        # v6.9.26 契约改写（原「reportlab 双 pin 3.10/3.11 兼容」）：
        # matplotlib / reportlab 移出 requirements-dev.txt——两者仅
        # benchmarks/generate_report.py 使用（运行时/测试不导入），其
        # 传递依赖 pillow 13.0.0 触发 GHSA-rr9w-vmjp-9cg9 且上游无修复
        # 版发布，会把 pip-audit --strict 打红且无法升级解决。改为钉
        # 「报告生成依赖不在审计面」+ 手动安装口径在 requirements-dev
        # 注释中（pillow 修复版发布后可重新评估收回）。
        requirements_text = _read("requirements-dev.txt")
        reportlab_lines = [
            line for line in requirements_text.splitlines()
            if line.startswith("reportlab==")
        ]
        matplotlib_lines = [
            line for line in requirements_text.splitlines()
            if line.startswith("matplotlib==")
        ]
        self.assertEqual(reportlab_lines, [],
                         "reportlab 必须移出 CI 依赖锁定文件（pillow 无修复版漏洞）")
        self.assertEqual(matplotlib_lines, [],
                         "matplotlib 必须移出 CI 依赖锁定文件（传递依赖 pillow）")
        self.assertIn("manual install", requirements_text.lower())
        self.assertIn("GHSA-rr9w-vmjp-9cg9", requirements_text)

    def test_preflight_requires_zero_exit_code(self):
        cases = [
            (SimpleNamespace(returncode=1, stdout="PASS\n1 failed", stderr=""), False),
            (SimpleNamespace(returncode=0, stdout="PASS", stderr=""), True),
        ]
        for result, expected in cases:
            with self.subTest(returncode=result.returncode):
                with mock.patch.object(release.subprocess, "run", return_value=result):
                    self.assertEqual(release.run_guard(), expected)
                    self.assertEqual(release.run_pin_tests(), expected)


if __name__ == "__main__":
    unittest.main()
