# -*- coding: utf-8 -*-
"""LoCoMo 证据召回评测（无 LLM、纯确定性，v6.8.1 新增）。

用途：把「判官分 75% 可达性」拆成可本地度量的检索指标——
对每问检查金标证据轮（dia_id）的原文是否出现在检索组装出的
上下文里（与 locomo_ctxwin_eval.py 的 ctx 构造逐行同源）。
判官分上限由证据召回决定：证据不在上下文里的题必然拒答或编造。

用法：
  python benchmarks/locomo_evidence_recall.py \
      --data /path/locomo10.json --k 5 8 10 --ctxwin 2
输出：NDJSON 逐问 + 终端按类别汇总（evidence 全命中 / 任一命中 /
覆盖率均值）。ingest 一次，多组 k 复用同一库。
"""
import argparse
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

WS = re.compile(r"\s+")


def norm(s: str) -> str:
    return WS.sub(" ", s.lower()).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="locomo10.json 路径")
    ap.add_argument("--k", type=int, nargs="+", default=[5, 8, 10])
    ap.add_argument("--ctxwin", type=int, default=2)
    ap.add_argument("--convs", type=int, default=0, help="0=全部 10 会话")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    os.environ.setdefault("MINDFORGE_EMBEDDING_BACKEND", "fastembed")
    data = json.load(open(args.data, encoding="utf-8"))
    ks = sorted(set(args.k))
    out_path = args.out or (
        "benchmarks/results/evrecall_k{}_w{}.jsonl".format(
            "_".join(map(str, ks)), args.ctxwin))
    out_f = open(out_path, "w", encoding="utf-8")

    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    n_done = 0
    for ci in range(min(args.convs or len(data), len(data))):
        conv = data[ci]
        cid = str(conv.get("sample_id", f"conv{ci}"))
        seg = conv.get("conversation", {})
        sess_dates, dia_text = {}, {}
        for day in sorted(k for k in seg
                          if k.startswith("session_")
                          and not k.endswith("_date_time")):
            sess_dates[day] = seg.get(f"{day}_date_time", "")
            for t in seg[day]:
                sp, tx = t.get("speaker", "?"), t.get("text", "")
                dia = t.get("dia_id", "")
                dia_text[dia] = f"{sp}: {tx}"
        turns = [(t.get("speaker", "?"), t.get("text", ""), day, i,
                  t.get("dia_id", ""))
                 for day in sorted(sess_dates)
                 for i, t in enumerate(seg[day])]

        tmp = tempfile.mkdtemp(prefix="mf_ev_")
        mf = MindForge(config=MemoryConfig(
            db_path=f"{tmp}/mf.db", key_file=None, encrypted=False))
        for (sp, tx, day, i, dia) in turns:
            d = sess_dates.get(day, "")
            mf.add(f"{sp}: {tx}", category="locomo_session",
                   tags=[f"day:{day}", f"conv:{cid}", f"ti:{i}",
                         f"dia:{dia}", f"ctxgrp:{cid}-{day}",
                         f"ctxseq:{i}"] + ([f"ctxdate:{d}"] if d else []))

        anchor = ""
        if sess_dates:
            _v = sorted(v for v in sess_dates.values() if v)
            if _v:
                anchor = _v[-1][:10]

        for qi, qa in enumerate(conv.get("qa", [])):
            qid = f"{cid}-q{qi}"
            ev = qa.get("evidence", [])
            ev_texts = [norm(dia_text[d]) for d in ev if d in dia_text]
            if not ev_texts:
                continue
            rec = {"qid": qid, "cat": qa.get("category"), "k_hit": {}}
            for k in ks:
                hits = mf.search(qa["question"], max_results=k,
                                 expand_context=args.ctxwin,
                                 time_anchor=anchor or None)
                # ctx 组装与 locomo_ctxwin_eval.py 逐行同源
                ctx_parts = []
                for h in hits.chunks[:k]:
                    tags = {t.split(":", 1)[0]: t.split(":", 1)[1]
                            for t in (h.tags or []) if ":" in t}
                    if h.context_expansion:
                        block = [f"[{sess_dates.get(tags.get('day', ''), '')}]"]
                        block += [text for _, text in h.context_expansion]
                        ctx_parts.append("\n".join(block))
                    else:
                        _d = sess_dates.get(tags.get("day", ""), "")
                        ctx_parts.append(
                            f"- [{_d}] {h.content}" if _d else f"- {h.content}")
                ctx = norm("\n".join(ctx_parts))
                hit = [1 if t in ctx else 0 for t in ev_texts]
                rec["k_hit"][k] = {
                    "all": sum(hit) == len(hit),
                    "any": any(hit),
                    "frac": round(sum(hit) / len(hit), 3),
                }
            out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_done += 1
            if n_done % 200 == 0:
                print(f"  {n_done} 问", flush=True)
        mf.close()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    out_f.close()

    # 汇总
    recs = [json.loads(l) for l in open(out_path, encoding="utf-8") if l.strip()]
    from collections import defaultdict
    agg = defaultdict(lambda: defaultdict(list))
    for r in recs:
        for k, m in r["k_hit"].items():  # JSON round-trip 后 k 变字符串
            agg[int(k)][r["cat"]].append(m)
    print(f"\n== 证据召回汇总（ctxwin={args.ctxwin}, 共 {len(recs)} 问）==")
    print(f"{'cat':<12}", "".join(f"k={k:<16}" for k in ks))
    for cat in sorted(agg[ks[0]], key=str):
        row = f"{cat:<12}"
        for k in ks:
            m = agg[k][cat]
            allr = sum(x["all"] for x in m) / len(m)
            anyr = sum(x["any"] for x in m) / len(m)
            fr = sum(x["frac"] for x in m) / len(m)
            row += f"{allr:.0%}/{anyr:.0%}/{fr:.2f}   "
        print(row)
    print("列含义: 全证据命中/任一命中/平均覆盖率")


if __name__ == "__main__":
    main()
