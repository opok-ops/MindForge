# -*- coding: utf-8 -*-
"""v6.9.22 契约：一行命令体验入口（README 首屏「接入前后对比」GIF）

对应传播需求：
  - README 首屏 GIF 是「接入前后对比」：BEFORE 为明确标注 simulated 的
    普通 LLM 无记忆画面；AFTER 为真实 CLI stdout（生成脚本
    scripts/make_before_after_gif.py 以 subprocess 实跑产出，非手拼）。
  - 既有 one-liner（pip install mindforge-memory && MindForge demo）与
    demo.gif 保持不动；demo 命令行为契约由 v6.7.10 的既有测试覆盖。
"""

import os
import re
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestBeforeAfterGif(unittest.TestCase):
    def setUp(self):
        self.gif = os.path.join(_REPO, "docs", "assets", "before_after.gif")

    def test_exists_and_reasonable_size(self):
        self.assertTrue(os.path.isfile(self.gif), "before_after.gif 必须入库")
        size = os.path.getsize(self.gif)
        self.assertGreater(size, 100 * 1024, "过小说明 GIF 生成残缺")
        self.assertLess(size, 5 * 1024 * 1024, "首屏 GIF 不得拖慢仓库克隆（>5MB）")

    def test_is_multi_frame_gif(self):
        from PIL import Image
        with Image.open(self.gif) as im:
            self.assertEqual(im.format, "GIF")
            frames = getattr(im, "n_frames", 1)
        self.assertGreater(frames, 10, "对比叙事需要多帧动画")

    def test_both_readmes_reference_it_up_top(self):
        for readme, _lang in (("README.md", "en"), ("README.zh-CN.md", "zh")):
            with open(os.path.join(_REPO, readme), encoding="utf-8") as f:
                head = f.read(4096)
            m = re.search(r"!\[[^\]]*\]\((docs/assets/before_after\.gif)\)", head)
            self.assertIsNotNone(m, f"{readme} 首屏必须引用 before_after.gif")
            # 模拟标注必须在 alt 文本里，不冒充真实记录（诚实惯例）
            alt = m.group(0).lower()
            self.assertTrue("simulated" in alt or "模拟" in alt,
                            f"{readme} 的对比 GIF 需标注 simulated/模拟")
            self.assertIn("demo.gif", head, f"{readme} 原有 demo.gif 保留")

    def test_generator_script_committed(self):
        p = os.path.join(_REPO, "scripts", "make_before_after_gif.py")
        self.assertTrue(os.path.isfile(p))
        src = open(p, encoding="utf-8").read()
        self.assertIn("simulated", src, "生成脚本必须自带 simulated 标注")
        self.assertIn("subprocess", src, "AFTER 场景必须来自真实 subprocess 运行")


if __name__ == "__main__":
    unittest.main()
