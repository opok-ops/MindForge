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
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m = _DMY_RE.search(s)
    if m:
        d, mon, y = m.group(1), m.group(2).lower(), m.group(3)
        if mon in _MONTHS:
            return f"{int(y):04d}-{_MONTHS[mon]:02d}-{int(d):02d}"
    m = _MDY_RE.search(s)
    if m:
        mon, d, y = m.group(1).lower(), m.group(2), m.group(3)
        if mon in _MONTHS:
            return f"{int(y):04d}-{_MONTHS[mon]:02d}-{int(d):02d}"
    return None
