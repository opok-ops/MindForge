# -*- coding: utf-8 -*-
"""结果导出：MindForge-bench 报告 → 外部排行格式（v6.9.0）。

LoCoMo-Refined 提交格式（官方 ``data/public/submission_template.jsonl``）::

    {"qa_id": "conv-26#q0000", "predicted_answer": "7 May 2023"}

MindForge bench 报告的 qid 是 ``<sample_id>:<qa_index>``（runner 口径），
历史差分文件则是 ``<sample_id>-q<qa_index>``。两种都接受，统一映射为
``<sample_id>#q<四位数序号>``。Refined 题集是原 1,986 问的子集
（1,382 问），提交前可用 ``--questions`` 指向官方 ``questions.jsonl``
过滤，保证 qa_id 一一对应。
"""
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

_QID_COLON_RE = re.compile(r"^(?P<sid>.+):(?P<qi>\d+)$")
_QID_Q_RE = re.compile(r"^(?P<sid>.+)-q(?P<qi>\d+)$")


def qid_to_qa_id(qid: str) -> Optional[str]:
    """``conv-26:0`` / ``conv-26-q0`` → ``conv-26#q0000``。"""
    if not qid:
        return None
    qid = str(qid).strip()
    m = _QID_COLON_RE.match(qid) or _QID_Q_RE.match(qid)
    if not m:
        return None
    return f"{m.group('sid')}#q{int(m.group('qi')):04d}"


def _load_json_report(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        report = json.load(f)
    if not isinstance(report, dict):
        raise ValueError(f"报告不是 JSON 对象：{path}")
    return report


def _iter_records(report: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    recs = report.get("records")
    if recs is None:
        if "aggregate" in report:
            raise ValueError("报告缺少 records（仅聚合结果无法导出逐题预测）")
        raise ValueError("报告缺少 records 字段，无法导出逐题预测")
    if not isinstance(recs, list):
        raise ValueError("报告的 records 不是数组，无法导出逐题预测")
    return recs


def export_locomo_refined(report_path: str, out_path: str,
                          questions_path: Optional[str] = None,
                          allow_preview: bool = False) -> Dict[str, Any]:
    """导出 LoCoMo-Refined 提交 JSONL，返回统计信息。

    Args:
        report_path: ``MindForge-bench run --json`` 生成的报告。
        out_path: 输出 JSONL 路径。
        questions_path: 可选，官方 ``questions.jsonl``；给定后只导出
            该文件内出现的 qa_id（并校验覆盖率）。
        allow_preview: 旧报告没有完整 ``pred`` 字段时，允许用
            ``pred_preview``（120 字符截断）代替，并在统计里标记。

    Returns:
        {"written", "skipped_invalid_qid", "skipped_not_in_questions",
         "missing_pred", "preview_used", "duplicates"}
    """
    report = _load_json_report(report_path)

    valid_qa_ids = None
    if questions_path:
        valid_qa_ids = set()
        with open(questions_path, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as e:
                    raise ValueError(
                        f"{questions_path} 第 {lineno} 行不是合法 JSON：{e}"
                    ) from e
                if not isinstance(row, dict):
                    raise ValueError(
                        f"{questions_path} 第 {lineno} 行不是 JSON 对象")
                qa_id = row.get("qa_id")
                if qa_id:
                    valid_qa_ids.add(str(qa_id))
        if not valid_qa_ids:
            raise ValueError(f"{questions_path} 未解析出任何 qa_id")

    rows: List[Tuple[str, int, str]] = []
    stats = {"written": 0, "skipped_invalid_qid": 0,
             "skipped_not_in_questions": 0, "missing_pred": 0,
             "preview_used": 0, "duplicates": 0}
    seen = set()
    for rec in _iter_records(report):
        qa_id = qid_to_qa_id(rec.get("qid", ""))
        if not qa_id:
            stats["skipped_invalid_qid"] += 1
            continue
        if valid_qa_ids is not None and qa_id not in valid_qa_ids:
            stats["skipped_not_in_questions"] += 1
            continue
        pred = rec.get("pred")
        if pred is None or pred == "":
            if rec.get("pred_preview"):
                if not allow_preview:
                    stats["missing_pred"] += 1
                    continue
                pred = rec.get("pred_preview", "")
                stats["preview_used"] += 1
            else:
                stats["missing_pred"] += 1
                continue
        if qa_id in seen:
            stats["duplicates"] += 1
            continue
        seen.add(qa_id)
        m = _QID_COLON_RE.match(str(rec.get("qid", "")).strip()) \
            or _QID_Q_RE.match(str(rec.get("qid", "")).strip())
        sid, qi = m.group("sid"), int(m.group("qi"))
        rows.append((sid, qi, str(pred)))

    rows.sort(key=lambda x: (x[0], x[1]))
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for _sid, _qi, pred in rows:
            f.write(json.dumps({"qa_id": qid_to_qa_id(
                f"{_sid}:{_qi}"), "predicted_answer": pred},
                ensure_ascii=False) + "\n")
    stats["written"] = len(rows)
    return stats
