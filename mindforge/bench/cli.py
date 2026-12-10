# -*- coding: utf-8 -*-
"""mindforge-bench CLI。

用法（零成本链路，无 API key）::

    MindForge-bench run                                  # smoke 全链
    MindForge-bench run --backend context_window         # 基线对照
    MindForge-bench run --backend mindforge-assembly     # v6.9.0 装配层
    MindForge-bench report out1.json out2.json           # 对比表
    MindForge-bench export out.json --format locomo-refined \
        --questions questions.jsonl --out predictions.jsonl

完整链路（LLM 生成 + LLM 判官，与 58.4% 全量口径同源）::

    MindForge-bench run --dataset locomo --data locomo10.json \
        --judge llm --answerer llm --judge-api-key sk-xxx

判官/生成 API key 读取顺序：命令行 > DEEPSEEK_API_KEY > OPENAI_API_KEY。
"""
import argparse
import json
import os
import sys
from typing import List, Optional

from mindforge.bench.backends import BACKEND_REGISTRY
from mindforge.bench.datasets import load_dataset
from mindforge.bench.judges import build_judge
from mindforge.bench.answerers import build_answerer
from mindforge.bench.runner import run_benchmark
from mindforge.bench.report import aggregate_markdown


def _pick_key(cli_val: Optional[str]) -> Optional[str]:
    return (cli_val or os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("OPENAI_API_KEY"))


def _int_arg(minimum: Optional[int] = None):
    """argparse type：整数，且不小于 ``minimum``（None 表示不限）。"""
    def _parse(value: str) -> int:
        try:
            ivalue = int(value)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(
                f"需要整数，收到 {value!r}") from None
        if minimum is not None and ivalue < minimum:
            raise argparse.ArgumentTypeError(f"需要 >= {minimum} 的整数，收到 {ivalue}")
        return ivalue
    return _parse


def _fail(msg: str) -> int:
    """统一的输入错误出口：可读信息 + 退出码 2，不抛栈。"""
    print(f"MindForge-bench: {msg}", file=sys.stderr, flush=True)
    return 2


def _print_progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def cmd_run(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="MindForge-bench run")
    p.add_argument("--dataset", default="smoke",
                   choices=["smoke", "locomo"])
    p.add_argument("--data", default=None,
                   help="locomo10.json 路径（--dataset locomo 时必填）")
    p.add_argument("--convs", type=_int_arg(1), default=None,
                   help="LoCoMo 取前 N 个会话（默认全部 10 个）")
    p.add_argument("--backend", default="mindforge",
                   choices=sorted(BACKEND_REGISTRY))
    p.add_argument("--judge", default="deterministic",
                   choices=["deterministic", "llm"])
    p.add_argument("--judge-api-key", default=None)
    p.add_argument("--judge-base-url", default=None)
    p.add_argument("--judge-model", default=None)
    p.add_argument("--answerer", default="extractive",
                   choices=["extractive", "llm"])
    p.add_argument("--answerer-api-key", default=None)
    p.add_argument("--answerer-base-url", default=None)
    p.add_argument("--answerer-model", default=None)
    p.add_argument("--k", type=_int_arg(1), default=5)
    p.add_argument("--expand-context", type=_int_arg(0), default=0,
                   dest="expand_context",
                   help="上下文窗口扩展半径（LoCoMo 全量口径用 2）")
    p.add_argument("--seed", type=_int_arg(), default=42)
    p.add_argument("--encrypted", action="store_true",
                   help="MindForge 后端启用端侧加密")
    p.add_argument("--assembly-budget-multiplier", type=_int_arg(1), default=2,
                   dest="assembly_budget_multiplier",
                   help="装配层弱桶（多跳/时序/开放域）检索预算倍数（默认 2）")
    p.add_argument("--assembly-max-budget", type=_int_arg(1), default=60,
                   dest="assembly_max_budget",
                   help="装配层单问检索预算上限（默认 60）")
    p.add_argument("--embedding", default=None,
                   help="v6.9.6：dense 路后端（fastembed=本地 ONNX 轻量 /"
                        " fake=确定性伪向量）；缺省 = 纯词法三路 58.4% 口径")
    p.add_argument("--chain-feedback", type=_int_arg(0), default=0,
                   dest="chain_feedback",
                   help="v6.9.7：多跳检索反馈式追加跳数（默认 0 = 关闭）")
    p.add_argument("--no-resolve-time", action="store_false",
                   dest="resolve_time",
                   help="v6.9.9：关闭抽取式答案的确定性相对时间换算")
    p.add_argument("--existence-gate", action="store_true",
                   dest="existence_gate",
                   help="v6.9.9：对抗桶零重叠时答 not mentioned（默认关）")
    p.add_argument("--json", default=None, help="报告输出路径")
    args = p.parse_args(argv)

    if args.dataset == "locomo" and not args.data:
        return _fail("--dataset locomo 需要 --data 指向 locomo10.json")

    try:
        items = load_dataset(args.dataset, data_path=args.data,
                             convs=args.convs)
    except (OSError, ValueError) as e:
        return _fail(f"数据集加载失败：{e}")
    _print_progress(f"数据集 {args.dataset}: {len(items)} 问")

    try:
        judge = build_judge(
            args.judge,
            api_key=_pick_key(args.judge_api_key),
            judge_base_url=args.judge_base_url,
            judge_model=args.judge_model)
        answerer = build_answerer(
            args.answerer,
            api_key=_pick_key(args.answerer_api_key),
            base_url=args.answerer_base_url,
            model=args.answerer_model,
            resolve_time=args.resolve_time,
            existence_gate=args.existence_gate)
    except ValueError as e:
        return _fail(str(e))

    backend_cls = BACKEND_REGISTRY[args.backend]
    backend_kwargs = {"encrypted": args.encrypted}
    if args.backend.startswith("mindforge"):
        if args.embedding:
            backend_kwargs["embedding"] = args.embedding
    if args.backend == "mindforge-assembly":
        backend_kwargs.update(
            budget_multiplier=args.assembly_budget_multiplier,
            max_budget=args.assembly_max_budget,
            chain_feedback=args.chain_feedback)
    try:
        backend = backend_cls(**backend_kwargs)
    except (OSError, ValueError) as e:
        judge.close()
        answerer.close()
        return _fail(f"后端初始化失败：{e}")

    try:
        report = run_benchmark(
            items, backend, answerer, judge,
            k=args.k, seed=args.seed, progress=_print_progress,
            dataset_id=args.dataset,
            expand_context=args.expand_context,
            args_decl={"backend": args.backend, "answerer": args.answerer,
                       "judge": args.judge, "k": args.k, "seed": args.seed,
                       "encrypted": args.encrypted,
                       "expand_context": args.expand_context})
    finally:
        backend.close()
        judge.close()
        answerer.close()

    if args.json:
        try:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
        except OSError as e:
            return _fail(f"报告写入失败：{e}")
        _print_progress(f"报告已写入 {args.json}")
    else:
        print(json.dumps(report["aggregate"], ensure_ascii=False, indent=1))
    return 0


def cmd_export(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="MindForge-bench export")
    p.add_argument("report", help="run --json 生成的报告 JSON")
    p.add_argument("--format", default="locomo-refined",
                   choices=["locomo-refined"],
                   help="导出格式（v6.9.0：locomo-refined）")
    p.add_argument("--out", default=None,
                   help="输出路径（默认 predictions.jsonl）")
    p.add_argument("--questions", default=None,
                   help="可选：官方 questions.jsonl，仅导出其中的 qa_id")
    p.add_argument("--allow-preview", action="store_true",
                   dest="allow_preview",
                   help="旧报告缺完整 pred 时允许用 120 字 preview 代替")
    args = p.parse_args(argv)

    from mindforge.bench.export import export_locomo_refined
    out = args.out or "predictions.jsonl"
    try:
        stats = export_locomo_refined(
            args.report, out, questions_path=args.questions,
            allow_preview=args.allow_preview)
    except (OSError, ValueError) as e:
        return _fail(f"导出失败：{e}")
    _print_progress(f"导出 {out}: {json.dumps(stats, ensure_ascii=False)}")
    if not stats.get("written"):
        return _fail("导出 0 条预测（检查报告 records / pred 与 --questions 过滤）")
    return 0


def cmd_report(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="MindForge-bench report")
    p.add_argument("runs", nargs="+", help="评测 JSON 路径（>=1）")
    p.add_argument("--out", default=None, help="Markdown 输出路径")
    args = p.parse_args(argv)

    try:
        md = aggregate_markdown(args.runs)
    except (OSError, ValueError) as e:
        return _fail(f"评测报告读取失败：{e}")
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(md)
        except OSError as e:
            return _fail(f"对比表写入失败：{e}")
        _print_progress(f"对比表已写入 {args.out}")
    else:
        print(md)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["run"]
    if argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "run":
        return cmd_run(argv[1:])
    if argv[0] == "export":
        return cmd_export(argv[1:])
    if argv[0] == "report":
        return cmd_report(argv[1:])
    print(f"未知子命令: {argv[0]}（可选 run | export | report）",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
