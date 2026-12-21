#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成 README 首屏的「接入前后对比」GIF（docs/assets/before_after.gif）。

真实性契约（与 scripts/make_demo_gif.py 同款）：
  - AFTER 场景的每一行命令输出都来自**真实 subprocess 运行**的 MindForge
    CLI stdout（零依赖模式，--json）；两次 CLI 调用是两个独立进程，
    天然构成「关掉重开」的跨会话叙事。
  - BEFORE 场景是**模拟画面**：普通 LLM 无持久记忆的默认行为，
    帧内 chrome 标题与 caption 均显式标注 "simulated"，不冒充真实记录。

用法：
    python scripts/make_before_after_gif.py
    python scripts/make_before_after_gif.py --bin /path/to/MindForge --out docs/assets/before_after.gif

依赖：Pillow（仅生成脚本需要）。字体：DejaVu Sans Mono（AFTER 场景全部
为 ASCII 输出，故意选 --json 口径避免 CJK，使 DejaVu 可渲染）。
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
CAPTION_OK = (126, 231, 135)
DIM = (110, 118, 129)
BAD = (248, 81, 73)
SEP = (139, 148, 158)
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

TEACH_FACT = "User's project is Helix - a Rust compiler. Name: Alex."
TEACH_Q = "what is the user's project called?"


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
    ap.add_argument("--out", default="docs/assets/before_after.gif")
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

    # ---- 真实运行：add 与 search 是两个独立 CLI 进程（= 关掉重开）----
    with tempfile.TemporaryDirectory(prefix="mf_bat_") as tmp:
        add_out = run_cli(bin_path, tmp, [
            "add", TEACH_FACT,
            "--category", "preferences", "--importance", "HIGH", "--json",
        ])
        search_out = run_cli(bin_path, tmp, [
            "search", TEACH_Q, "--json",
        ])
    json.loads(add_out)
    json.loads(search_out)
    # search JSON 太长，截到第一个 chunk 的 content 行为止（仍为真实 stdout 行）
    s_lines = search_out.splitlines()
    cut = next(i for i, ln in enumerate(s_lines) if '"relevance_score"' in ln) + 1
    s_lines = s_lines[:cut] + ["      ..."]

    add_lines = add_out.splitlines()

    scenes = [
        {   # BEFORE 1：模拟 · Day 1
            "title": "Cursor / any LLM chat · Day 1 · (simulated)",
            "caption": "BEFORE · plain LLM: nothing persists (simulated)",
            "lines": [
                ("You: Remember this: my project is Helix,", CMD),
                ("     a Rust compiler. And I'm Alex.", CMD),
                ("AI:  Got it - I'll keep that in mind!", FG),
            ],
            "type_line": "You: Remember this: my project is Helix, a Rust compiler. And I'm Alex.",
            "type_prefix": "You: ",
        },
        {   # BEFORE 2：模拟 · Day 15 翻脸不认人
            "title": "Cursor / any LLM chat · Day 15 · new session · (simulated)",
            "caption": "15 days later, brand-new session",
            "lines": [
                ("You: What's my project called again?", CMD),
                ("AI:  I don't have any memory of our previous", BAD),
                ("     conversations - each session starts", BAD),
                ("     from scratch. Could you tell me again?", BAD),
            ],
            "type_line": "You: What's my project called again?",
            "type_prefix": "You: ",
        },
        {   # AFTER 1：真实 CLI · 写入
            "title": "mindforge - local memory",
            "caption": "AFTER · MindForge: teach once (real CLI output)",
            "lines": [],  # 由真实 stdout 填充
            "cmd": 'MindForge add "%s" --category preferences --importance HIGH --json' % TEACH_FACT,
            "out": add_lines,
        },
        {   # AFTER 2：真实 CLI · 新进程召回
            "title": "mindforge - local memory · new process",
            "caption": "15 days later, brand-new process (real CLI output)",
            "lines": [],
            "sep": "──────  process exits · 15 days later · new process  ──────",
            "cmd": 'MindForge search "%s" --json' % TEACH_Q,
            "out": s_lines,
        },
    ]

    footer = "Same 15-day gap.  pip install mindforge-memory && MindForge demo  ·  one local file, no cloud"

    frames: list[Image.Image] = []
    durations: list[int] = []

    def render(title: str, caption: str, cap_color: tuple,
               body: list[tuple[str, tuple]], show_footer: bool) -> Image.Image:
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, CHROME_H], fill=CHROME)
        for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            d.ellipse([16 + i * 22, 12, 28 + i * 22, 24], fill=c)
        d.text((W / 2, CHROME_H / 2), title, font=font, fill=DIM, anchor="mm")
        d.text((PAD_X, CHROME_H + 10), caption, font=font_b, fill=cap_color)
        y = CHROME_H + CAPTION_H + 8
        for text, color in body:
            d.text((PAD_X, y), text, font=font, fill=color)
            y += LINE_H
        if show_footer:
            d.rectangle([0, H - 40, W, H], fill=CHROME)
            d.text((W / 2, H - 20), footer, font=font, fill=PROMPT, anchor="mm")
        return img

    def emit(img: Image.Image, ms: int) -> None:
        frames.append(img)
        durations.append(ms)

    for sc in scenes:
        cap = sc["caption"]
        cap_color = BAD if cap.startswith("BEFORE") else CAPTION_OK
        title = sc["title"]
        body: list[tuple[str, tuple]] = []
        if "cmd" in sc:
            # 真实 CLI 场景：打字动画 → 定格 → 输出浮现
            sep = sc.get("sep")
            if sep:
                body.append((sep, SEP))
            full = sc["cmd"]
            cmd_lines = wrap(full, cols - 2)
            typed = ""
            for i in range(0, len(full), 4):
                typed = full[: i + 4]
                tl = wrap(typed, cols - 2)
                img = render(title, cap, cap_color, body, False)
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
            body = body + [("$ " + cmd_lines[0], PROMPT)] + [(t, CMD) for t in cmd_lines[1:]]
            emit(render(title, cap, cap_color, body, False), 350)
            out = sc["out"]
            for i in range(0, len(out), 3):
                shown = body + [(t, FG) for t in out[: i + 3]]
                emit(render(title, cap, cap_color, shown, False), 90)
            body = body + [(t, FG) for t in out]
            emit(render(title, cap, cap_color, body, False), 1500)
        else:
            # 模拟对话场景：逐行浮现 + 输入行打字动画
            tl_full = sc["type_line"]
            typed = ""
            for i in range(0, len(tl_full), 4):
                typed = tl_full[: i + 4]
                img = render(title, cap, cap_color, body, False)
                d = ImageDraw.Draw(img)
                y = CHROME_H + CAPTION_H + 8 + len(body) * LINE_H
                d.text((PAD_X, y), typed, font=font, fill=CMD)
                cx = PAD_X + font.getlength(typed)
                d.rectangle([cx + 2, y + 2, cx + 2 + char_w - 2, y + LINE_H - 3], fill=FG)
                emit(img, 45)
            first, rest = sc["lines"][0], sc["lines"][1:]
            body.append(first)
            emit(render(title, cap, cap_color, body, False), 300)
            for line in rest:
                body.append(line)
                emit(render(title, cap, cap_color, body, False), 220)
            emit(render(title, cap, cap_color, body, False), 1600)

    final = render(scenes[-1]["title"], scenes[-1]["caption"], CAPTION_OK, body, True)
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
