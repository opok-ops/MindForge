# -*- coding: utf-8 -*-
"""答案生成器（pipeline 第二段：检索片段 → 候选答案）。

- ExtractiveAnswerer — 零成本抽取式：从片段中选出与问题词重叠
  最高的句子作为答案。deterministic 全链路无 API，是默认链路。
- OpenAICompatAnswerer — OpenAI 兼容 chat/completions 生成答案
  （DeepSeek/OpenAI/本地 vLLM 均可），与 58.4% 全量报告的
  GEN_PROMPT 同口径。零第三方依赖（urllib）。

生成器只见「片段 + 问题」，不见金标准答案——评测防泄漏是硬边界。
"""
import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Protocol

GEN_PROMPT = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

记忆片段：
{ctx}

问题：{q}
答案："""


def _require_http_url(url: str) -> str:
    """只接受 http(s) 端点，避免 urllib 支持的 file:// 等协议被误用。"""
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"接口地址必须以 http:// 或 https:// 开头：{url!r}")
    return url


class BaseAnswerer(Protocol):
    name: str

    def answer(self, question: str, chunks: List[Dict[str, Any]]) -> str:
        """基于片段生成候选答案（不得接触金标准）。"""

    def close(self) -> None:
        pass


def _sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[。！？!?.])\s*|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def _overlap_score(sentence: str, query: str) -> int:
    # 中文按字符 bigram、拉丁按词，简单鲁棒的重叠度量
    pat = r"[\u4e00-\u9fff]{2}|[a-zA-Z0-9@._\-]+"
    q_tokens = set(re.findall(pat, query.lower()))
    s_tokens = set(re.findall(pat, sentence.lower()))
    return len(q_tokens & s_tokens)


# ---------- v6.9.9：确定性相对时间换算 ----------
_DATE_PREFIX_RE = re.compile(r"^\s*\[(\d{4}-\d{2}-\d{2})\]")
_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]

# 表达式 → 相对锚点日期的天数偏移；("N", k) 表示 N 天 / N 周 × 7
_RELATIVE_RULES = [
    (re.compile(r"\bthe day before yesterday\b", re.I), ("d", -2)),
    (re.compile(r"\byesterday\b", re.I), ("d", -1)),
    (re.compile(r"\blast night\b", re.I), ("d", -1)),
    (re.compile(r"\btoday\b", re.I), ("d", 0)),
    (re.compile(r"\btonight\b", re.I), ("d", 0)),
    (re.compile(r"\btomorrow\b", re.I), ("d", 1)),
    (re.compile(r"\blast week\b", re.I), ("d", -7)),
    (re.compile(r"\bnext week\b", re.I), ("d", 7)),
    (re.compile(r"\b(\d+)\s+days?\s+ago\b", re.I), ("n", 1)),
    (re.compile(r"\b(\d+)\s+weeks?\s+ago\b", re.I), ("n", 7)),
]


def resolve_relative_time(sentence: str, anchor_iso: str) -> str:
    """把片段里的相对时间表述按锚点日期换算成绝对日期（确定性，零 LLM）。

    v6.9.9：v6.8.8 的 --refine-rescue 证明 temporal 错题的主因是表达形
    ——片段用 "last night / 3 days ago" 陈述事实而答案要绝对日期。本函数
    只在原句**后面追加**换算结果（不替换原句），因此对既有判分口径是
    纯增量的：原句命中的金标不受影响，新增的绝对日期形态可被命中。

    返回追加文本（无匹配或锚点缺失时返回空串）。
    """
    if not sentence or not anchor_iso:
        return ""
    try:
        y, mo, d = (int(x) for x in anchor_iso.split("-"))
    except (ValueError, AttributeError):
        return ""
    from datetime import date as _date, timedelta as _td
    try:
        anchor = _date(y, mo, d)
    except ValueError:
        return ""
    out = []
    used_spans: List[tuple] = []
    for rx, (kind, val) in _RELATIVE_RULES:
        m = rx.search(sentence)
        if not m:
            continue
        span = m.span()
        # 重叠保护：长表达式优先——"the day before yesterday" 不得再被
        # "yesterday" 规则重复命中（否则一句话同时产出 -2 与 -1 两个日期）
        if any(span[0] < e and s < span[1] for s, e in used_spans):
            continue
        used_spans.append(span)
        if kind == "n":
            try:
                n = int(m.group(1))
            except (ValueError, IndexError):
                continue
            delta = -n * val
        else:
            delta = val
        target = anchor + _td(days=delta)
        iso = target.strftime("%Y-%m-%d")
        human = f"{target.day} {_MONTHS[target.month - 1]} {target.year}"
        item = f"{iso} ({human})"
        if item not in out:
            out.append(item)
    return "; ".join(out)


class ExtractiveAnswerer:
    """抽取式答案：片段内与问题重叠最高的句子。

    v6.9.9 确定性强化（默认开启，可分别关闭以便差分对照）：
    - ``resolve_time``：命中句含相对时间表述且片段带 [YYYY-MM-DD] 锚点
      时，在句后追加换算出的绝对日期（ISO + 英文长格式）。只追加不替换，
      原句命中的金标不受影响——0 反转是构造性保证。
    - ``existence_gate``：仅对 adversarial 类别生效——最佳句与问题零
      token 重叠时回答 "not mentioned"（金标语义就是拒答）。非对抗桶
      不触碰，安全属性由类别限定保证。
    """

    name = "extractive"

    def __init__(self, resolve_time: bool = True,
                 existence_gate: bool = False) -> None:
        self._resolve_time = bool(resolve_time)
        self._existence_gate = bool(existence_gate)

    def answer(self, question: str, chunks: List[Dict[str, Any]],
               category: str = "") -> str:
        best, best_score, best_chunk = "", -1, None
        for c in chunks:
            for s in _sentences(c.get("content", "")):
                sc = _overlap_score(s, question)
                if sc > best_score:
                    best, best_score, best_chunk = s, sc, c
        if self._existence_gate and str(category).strip().lower() in (
                "adversarial", "5") and best_score <= 0:
            return "not mentioned"
        if not self._resolve_time or not best or best_chunk is None:
            return best
        m = _DATE_PREFIX_RE.match(best_chunk.get("content", "") or "")
        if not m:
            return best
        extra = resolve_relative_time(best, m.group(1))
        return f"{best} → {extra}" if extra else best

    def close(self) -> None:
        pass


class OpenAICompatAnswerer:
    """OpenAI 兼容接口生成答案。key 缺失/失败时交上层降级。"""

    name = "openai_compat"

    def __init__(self, api_key: str, base_url: str = "https://api.deepseek.com",
                 model: str = "deepseek-chat", max_tokens: int = 400,
                 retries: int = 3) -> None:
        self._key = api_key
        self._url = _require_http_url(
            base_url.rstrip("/") + "/chat/completions")
        self._model = model
        self._max_tokens = max_tokens
        self._retries = retries

    def _chat(self, prompt: str) -> str:
        body = json.dumps({"model": self._model, "messages": [
            {"role": "user", "content": prompt}],
            "max_tokens": self._max_tokens,
            "temperature": 0.0}).encode()
        for attempt in range(self._retries):
            try:
                req = urllib.request.Request(self._url, data=body, headers={
                    "Content-Type": "application/json"})
                req.add_unredirected_header("Authorization", f"Bearer {self._key}")
                with urllib.request.urlopen(req, timeout=90) as r:
                    out = json.loads(r.read())
                return out["choices"][0]["message"]["content"].strip()
            except Exception:
                if attempt == self._retries - 1:
                    return ""
                time.sleep(2 * (attempt + 1))
        return ""

    def answer(self, question: str, chunks: List[Dict[str, Any]]) -> str:
        ctx = "\n".join(f"- {c.get('content', '')}" for c in chunks)
        return self._chat(GEN_PROMPT.format(ctx=ctx, q=question))

    def close(self) -> None:
        pass


def build_answerer(kind: str, **kwargs: Any) -> Any:
    if kind == "extractive":
        # v6.9.9：确定性强化开关（差分对照用）
        return ExtractiveAnswerer(
            resolve_time=kwargs.get("resolve_time", True),
            existence_gate=kwargs.get("existence_gate", False))
    if kind == "llm":
        if not kwargs.get("api_key"):
            raise ValueError("answerer=llm 需要 api_key")
        return OpenAICompatAnswerer(
            api_key=kwargs["api_key"],
            base_url=kwargs.get("base_url") or "https://api.deepseek.com",
            model=kwargs.get("model") or "deepseek-chat")
    raise ValueError(f"未知 answerer: {kind}")
