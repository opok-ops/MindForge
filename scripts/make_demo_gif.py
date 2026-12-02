#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成 README 顶部的 CLI 演示 GIF（docs/assets/demo.gif）。

真实性契约：GIF 里渲染的每一行命令输出都来自**真实 subprocess 运行**的
MindForge CLI stdout（零依赖模式，--json），不做任何手写/美化数据。
脚本只负责排版与逐字动画；stderr 的降级提示不进画面（零依赖模式的
三路检索边界在 README 与 docs/BENCHMARKS.md 中如实说明）。

用法：
    python scripts/make_demo_gif.py                     # 需要 PATH 里有 MindForge
    python scripts/make_demo_gif.py --bin /path/to/MindForge --out docs/assets/demo.gif

依赖：Pillow（仅生成脚本需要，不是运行时依赖）。
字体：DejaVu Sans Mono（Linux 常见路径自动探测，可用 --font 指定）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

W, H = 900, 760
BG = (13, 17, 23)
CHROME = (22, 27, 34)
FG = (201, 209, 217)
PROMPT = (126, 231, 135)
CMD = (230, 237, 243)
CAPTION = (255, 196, 87)
DIM = (110, 118, 129)
JSON_KEY = (121, 192, 255)
LINE_H = 20
PAD_X = 24
CHROME_H = 36
CAPTION_H = 34
FONT_SIZE = 15

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "C:/Windows/Fonts/consola.ttf",
]


def find_font(explicit: str | None) -> str:
    if explicit:
        return explicit
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    sys.exit("找不到等宽字体，请用 --font 指定 DejaVu Sans Mono / Menlo / Consolas")


def run_cli(bin_path: str, cwd: str, args: list[str]) -> str:
    """真实运行 CLI，返回 stdout 原文（stderr 丢弃，见模块 docstring）。"""
    proc = subprocess.run(
        [bin_path, "--db-path", "./memory.db", *args],
        cwd=cwd, capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        sys.exit(f"CLI 运行失败（{args}）：\n{proc.stderr}")
    return proc.stdout.rstrip("\n")


def wrap(text: str, width: int) -> list[str]:
    out = []
    while len(text) > width:
        out.append(text[:width])
        text = text[width:]
    out.append(text)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=None, help="MindForge 可执行文件（默认取 PATH）")
    ap.add_argument("--out", default="docs/assets/demo.gif")
    ap.add_argument("--font", default=None)
    args = ap.parse_args()

    bin_path = args.bin or shutil.which("MindForge")
    if not bin_path:
        sys.exit("PATH 中找不到 MindForge，请先 pip install -e . 或用 --bin 指定")
    font_path = find_font(args.font)
    font = ImageFont.truetype(font_path, FONT_SIZE)
    font_b = ImageFont.truetype(font_path, FONT_SIZE + 1)
    char_w = font.getlength("M")
    cols = int((W - 2 * PAD_X) / char_w)

    # ---- 真实运行：Day1 写入 → Day2 新进程检索 ----
    with tempfile.TemporaryDirectory(prefix="mf_demo_") as tmp:
        add_out = run_cli(bin_path, tmp, [
            "add", "User's name is Alex. Prefers concise, type-hinted Python.",
            "--category", "preferences", "--importance", "HIGH", "--json",
        ])
        # CLI 每次调用都是全新进程：第二条命令天然就是「关掉重开」
        search_out = run_cli(bin_path, tmp, [
            "search", "what code style does the user like?", "--json",
        ])
    json.loads(add_out)      # 契约：必须是合法 JSON（真实输出，非手拼）
    json.loads(search_out)

    scenes = [
        {
            "caption": "Day 1 · teach your agent something",
            "cmd": 'MindForge --db-path memory.db add "User\'s name is Alex. '
                   'Prefers concise, type-hinted Python." '
                   "--category preferences --importance HIGH --json",
            "out": add_out.splitlines(),
        },
        {
            "caption": "Close the process. Come back the next day.",
            "cmd": "exit",
            "out": ["", "──────────────  new process, same file  ──────────────"],
        },
        {
            "caption": "Day 2 · brand-new process — does it still remember?",
            "cmd": 'MindForge --db-path memory.db search '
                   '"what code style does the user like?" --json',
            "out": search_out.splitlines(),
        },
    ]
    footer = "Still remembered. One local file · no cloud · real CLI output (zero-dependency mode)"

    # ---- 逐帧渲染 ----
    frames: list[Image.Image] = []
    durations: list[int] = []

    def render(caption: str, body: list[tuple[str, tuple]], typing: str | None,
               show_footer: bool) -> Image.Image:
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, CHROME_H], fill=CHROME)
        for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            d.ellipse([16 + i * 22, 12, 28 + i * 22, 24], fill=c)
        d.text((W / 2, CHROME_H / 2), "mindforge — local memory", font=font,
               fill=DIM, anchor="mm")
        d.text((PAD_X, CHROME_H + 10), caption, font=font_b, fill=CAPTION)
        y = CHROME_H + CAPTION_H + 8
        for text, color in body:
            d.text((PAD_X, y), text, font=font, fill=color)
            y += LINE_H
        if typing is not None:
            d.text((PAD_X, y), "$ ", font=font, fill=PROMPT)
            d.text((PAD_X + 2 * char_w, y), typing, font=font, fill=CMD)
            # 光标
            cx = PAD_X + 2 * char_w + font.getlength(typing)
            d.rectangle([cx + 2, y + 2, cx + 2 + char_w - 2, y + LINE_H - 3], fill=FG)
        if show_footer:
            d.rectangle([0, H - 40, W, H], fill=CHROME)
            d.text((W / 2, H - 20), footer, font=font, fill=PROMPT, anchor="mm")
        return img

    def emit(img: Image.Image, ms: int) -> None:
        frames.append(img)
        durations.append(ms)

    body: list[tuple[str, tuple]] = []
    for si, sc in enumerate(scenes):
        body = []  # 每个场景独立一屏（终端清屏），避免长输出溢出画布
        cap = sc["caption"]
        cmd_lines = wrap(sc["cmd"], cols - 2)
        # 打字动画：每帧 4 字符
        typed = ""
        full = sc["cmd"]
        for i in range(0, len(full), 4):
            typed = full[: i + 4]
            tl = wrap(typed, cols - 2)
            # 打字中：最后一行带光标
            img = render(cap, body, None, False)
            d = ImageDraw.Draw(img)
            y = CHROME_H + CAPTION_H + 8 + len(body) * LINE_H
            for j, t in enumerate(tl):
                prefix = "$ " if j == 0 else ""
                color = PROMPT if j == 0 else CMD
                d.text((PAD_X, y + j * LINE_H), prefix + t, font=font, fill=color)
            cx = PAD_X + font.getlength(("$ " if len(tl) == 1 else "") + tl[-1])
            cy = y + (len(tl) - 1) * LINE_H
            d.rectangle([cx + 2, cy + 2, cx + 2 + char_w - 2, cy + LINE_H - 3], fill=FG)
            emit(img, 45)
        # 命令定格
        body = body + [("$ " + cmd_lines[0], PROMPT)] + [(t, CMD) for t in cmd_lines[1:]]
        emit(render(cap, body, None, False), 350)
        # 输出逐行浮现（每帧 3 行）
        out = sc["out"]
        for i in range(0, len(out), 3):
            shown = body + [(t, FG) for t in out[: i + 3]]
            emit(render(cap, shown, None, False), 90)
        body = body + [(t, FG) for t in out]
        emit(render(cap, body, None, False), 1400 if si < len(scenes) - 1 else 900)

    # 终帧：底部结论条
    final = render(scenes[-1]["caption"], body, None, True)
    emit(final, 3200)

    out_path = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    pal_frames = [f.convert("P", palette=Image.ADAPTIVE, colors=64) for f in frames]
    pal_frames[0].save(
        out_path, save_all=True, append_images=pal_frames[1:],
        duration=durations, loop=0, optimize=True,
    )
    size_kb = os.path.getsize(out_path) / 1024
    print(f"OK {out_path} · {len(frames)} frames · {size_kb:.0f} KB")


if __name__ == "__main__":
    main()