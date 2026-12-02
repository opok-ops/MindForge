#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""可复现案例：300 条带唯一合同编号的客户记录，50 次编号查询的召回实测。

场景：销售/法务 Agent 需要按合同编号精确找回客户记录。编号是低频唯一
token——正是词法检索（FTS5/TF-IDF）的主场，零依赖模式即可跑，无需向量模型。

运行（固定种子，结果可复现）：
    python examples/contract_lookup_demo.py            # 默认 300 条 / 50 查询
    python examples/contract_lookup_demo.py --json     # 机器可读摘要

输出：top-1 / top-10 命中数与查询延迟。临时库跑完即删，不留数据。
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import tempfile
import time
from pathlib import Path

from mindforge import MindForge

SEED = 20261202
N_RECORDS = 300
N_QUERIES = 50


def build_records(n: int) -> list[tuple[str, str]]:
    rng = random.Random(SEED)
    clients = [f"客户{i:03d}号（{rng.choice(['华东', '华南', '华北', '西南'])}区）" for i in range(n)]
    records = []
    for i in range(n):
        cid = f"HT-2026-{i + 1:04d}"
        amount = rng.randint(5, 500) * 1000
        month, day = rng.randint(1, 12), rng.randint(1, 28)
        content = (f"{clients[i]}的合同编号是 {cid}，合同金额 {amount} 元，"
                   f"签订日期 2026-{month:02d}-{day:02d}，负责人编号 EMP-{rng.randint(1, 40):03d}。")
        records.append((cid, content))
    return records


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    records = build_records(N_RECORDS)
    rng = random.Random(SEED + 1)
    query_ids = rng.sample([cid for cid, _ in records], N_QUERIES)

    with tempfile.TemporaryDirectory(prefix="mf_contract_demo_") as tmp:
        m = MindForge(db_path=str(Path(tmp) / "memory.db"), encrypted=False)
        t0 = time.perf_counter()
        for _cid, content in records:
            m.add(content, category="contracts")
        add_s = time.perf_counter() - t0

        top1 = top10 = 0
        lat_ms = []
        misses = []
        for cid in query_ids:
            t0 = time.perf_counter()
            r = m.search(cid, max_results=10)
            lat_ms.append((time.perf_counter() - t0) * 1000)
            hits = [c.content for c in r.chunks]
            target = next(content for i, content in records if i == cid)
            if hits and hits[0] == target:
                top1 += 1
            if target in hits:
                top10 += 1
            else:
                misses.append(cid)
        m.close()

    summary = {
        "seed": SEED,
        "records": N_RECORDS,
        "queries": N_QUERIES,
        "mode": "zero-dependency (TF-IDF + FTS5 + fuzzy)",
        "top1_hits": top1,
        "top10_hits": top10,
        "add_seconds": round(add_s, 2),
        "search_p50_ms": round(statistics.median(lat_ms), 2),
        "search_p95_ms": round(sorted(lat_ms)[int(len(lat_ms) * 0.95) - 1], 2),
        "misses": misses,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"记录 {N_RECORDS} 条（唯一合同编号），查询 {N_QUERIES} 次，固定种子 {SEED}")
        print(f"top-1 命中: {top1}/{N_QUERIES} · top-10 命中: {top10}/{N_QUERIES}")
        print(f"写入总耗时 {summary['add_seconds']}s · 查询 p50 {summary['search_p50_ms']}ms / p95 {summary['search_p95_ms']}ms")
        if misses:
            print(f"未命中: {misses}")


if __name__ == "__main__":
    main()