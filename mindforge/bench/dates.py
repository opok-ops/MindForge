# -*- coding: utf-8 -*-
"""评测日期归一化（v6.9.0 装配层）。

LoCoMo 的 session 日期是自然语言形式（``1:56 pm on 8 May, 2023``），
而 MindForge 的 ``time_anchor`` 与 ``ctxdate`` 坐标要求 ISO
（``2023-05-08``）——否则 ``_parse_query_window`` 无法换算相对时间、
``_normalize_temporal`` 不会把邻居轮里的 ``last night`` 归一化成绝对
日期。v6.8.x 的 harness 直接取 ``date[:10]``，得到 ``"1:56 pm on"``，
时间锚与上下文时间归一化在 LoCoMo 评测里实际未生效。本模块把
解析收敛到一处，不引入第三方依赖。
"""
import re
from datetime import date as _date
from typing import Optional

_MONTHS = {
    name: i for i, name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"], 1)
}

# 8 May, 2023 / 8 May 2023
_DMY_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})")
# May 8, 2023
_MDY_RE = re.compile(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})")
_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _month_num(name: str) -> Optional[int]:
    """v6.9.5 F2：月份名归一化——接受全名与 ≥3 字符的缩写（sep/sept）。"""
    n = name.lower()
    if len(n) < 3:
        return None
    for full, num in _MONTHS.items():
        if full.startswith(n[:len(n)]) and len(n) <= len(full):
            if full[:len(n)] == n[:len(n)]:
                return num
    return None


def _safe_iso(y: int, mo: int, d: int) -> Optional[str]:
    """v6.9.5 F2：真实日历校验——旧实现只查 1-31，Feb 30 会产出假 ISO。"""
    try:
        return _date(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


def to_iso_date(value: Optional[str]) -> Optional[str]:
    """把 LoCoMo 日期字符串归一化为 ``YYYY-MM-DD``；无法解析返回 None。

    已是 ISO 的输入原样通过（只接受严格 ``YYYY-MM-DD``，避免把
    ``1:56 pm on`` 这类截断串误当日期）。
    """
    if not value:
        return None
    s = str(value).strip()
    m = _ISO_RE.match(s[:10])
    if m:
        y, mo, d = (int(x) for x in m.groups())
        return _safe_iso(y, mo, d)
    m = _DMY_RE.search(s)
    if m:
        d, mon, y = m.group(1), m.group(2).lower(), m.group(3)
        mo = _month_num(mon)
        if mo is not None:
            return _safe_iso(int(y), mo, int(d))
    m = _MDY_RE.search(s)
    if m:
        mon, d, y = m.group(1).lower(), m.group(2), m.group(3)
        mo = _month_num(mon)
        if mo is not None:
            return _safe_iso(int(y), mo, int(d))
    return None
