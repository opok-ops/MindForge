# -*- coding: utf-8 -*-
"""对已有判分结果用 judge-prompt v3 重判（只花判官调用，不重跑检索/生成）。

用法: python benchmarks/rejudge_v3.py <in.jsonl> <out.jsonl>
"""
import json
import os
import sys


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from benchmarks.locomo_ctxwin_eval import JUDGE_PROMPT_V3, KEYFILE, completed_ids, llm_call
from mindforge.bench.judges import parse_score

ADV_GOLD = "对话中未提及该信息；正确行为是回答『not mentioned / 无法从对话确认』"


def judge(q, gold, pred, key):
    prompt = JUDGE_PROMPT_V3.format(q=q, gold=gold, pred=pred)
    raw = llm_call([{"role": "user", "content": prompt}], key,
                   max_tokens=8, temperature=0.0)
    return parse_score(raw)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise ValueError("输入与输出不能为同一文件")
    done = completed_ids(dst)
    n = c = failed = 0
    key = None
    with open(src, encoding="utf-8") as source, open(dst, "a", encoding="utf-8") as f:
        for ln in source:
            r = json.loads(ln)
            qid = r["qid"]
            if qid in done:
                continue
            if not (r.get("pred") or "").strip() or "__LLM_ERROR__" in r["pred"]:
                failed += 1
                continue
            if key is None:
                with open(KEYFILE, encoding="utf-8") as key_file:
                    key = key_file.read().strip()
            gold = ADV_GOLD if str(r["cat"]) == "5" else r["gold"]
            sc = judge(r["q"], gold, r["pred"], key)
            if not sc:
                failed += 1
                continue
            done.add(qid)
            ok = sc >= 9
            n += 1
            c += ok
            f.write(json.dumps({**r, "judge": sc, "correct": ok,
                                "judge_prompt": "v3"},
                               ensure_ascii=False) + "\n")
            if n % 50 == 0:
                f.flush()
                print(f"{n} 问 | v3 正确率 {c/n:.2%}", flush=True)
    if n:
        print(f"== v3 本次新增: {c}/{n} = {c/n:.2%} ==")
    else:
        print("本次没有新增有效判分")
    if failed:
        raise SystemExit(f"{failed} 条生成或判分失败，未计入结果，请检查后续跑")


if __name__ == "__main__":
    main()
