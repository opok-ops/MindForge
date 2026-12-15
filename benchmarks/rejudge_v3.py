# -*- coding: utf-8 -*-
"""对已有判分结果用 judge-prompt v3 重判（只花判官调用，不重跑检索/生成）。

用法: python benchmarks/rejudge_v3.py <in.jsonl> <out.jsonl>
"""
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from benchmarks.locomo_ctxwin_eval import JUDGE_PROMPT_V3  # noqa: E402

API = "https://api.deepseek.com/chat/completions"
KEY = open(os.path.expanduser("~/.secrets/deepseek.key")).read().strip()

ADV_GOLD = "对话中未提及该信息；正确行为是回答『not mentioned / 无法从对话确认』"


def judge(q, gold, pred):
    body = json.dumps({"model": "deepseek-chat", "temperature": 0.0,
                       "max_tokens": 8,
                       "messages": [{"role": "user",
                                     "content": JUDGE_PROMPT_V3.format(
                                         q=q, gold=gold, pred=pred)}]}).encode()
    req = urllib.request.Request(API, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {KEY}"})
    for attempt in range(5):
        try:
            out = json.load(urllib.request.urlopen(req, timeout=90))
            s = out["choices"][0]["message"]["content"].strip()
            return min(10, max(0, int("".join(c for c in s if c.isdigit()) or 0)))
        except Exception:
            if attempt == 4:
                return 0
            time.sleep(2 * (attempt + 1))


def main():
    src, dst = sys.argv[1], sys.argv[2]
    done = set()
    if os.path.exists(dst):
        for ln in open(dst, encoding="utf-8"):
            try:
                done.add(json.loads(ln)["qid"])
            except Exception:
                pass
    n = c = 0
    with open(dst, "a", encoding="utf-8") as f:
        for ln in open(src, encoding="utf-8"):
            r = json.loads(ln)
            qid = r["qid"]
            if qid in done:
                continue
            gold = ADV_GOLD if str(r["cat"]) == "5" else r["gold"]
            sc = judge(r["q"], gold, r["pred"])
            ok = sc >= 9
            n += 1
            c += ok
            f.write(json.dumps({**r, "judge": sc, "correct": ok,
                                "judge_prompt": "v3"},
                               ensure_ascii=False) + "\n")
            if n % 50 == 0:
                f.flush()
                print(f"{n} 问 | v3 正确率 {c/n:.2%}", flush=True)
    print(f"== v3 重判完成: {c}/{n} = {c/n:.2%} ==")


if __name__ == "__main__":
    main()
